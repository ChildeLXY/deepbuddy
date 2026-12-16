# -*- coding: utf-8 -*-
"""
DeepBuddy · 命令前缀规则（execpolicy）
========================================
参考 openai/codex 的 execpolicy 思路（Apache-2.0，独立实现）：
用一份规则文件描述「哪些命令前缀放行 / 要问 / 直接拒」，不再全靠语义猜测。

规则文件（JSON，默认 ~/.deepbuddy/execpolicy.json，可用环境变量
DEEPBUDDY_EXECPOLICY 覆盖）：

    {
      "rules": [
        {"name": "git 只读", "action": "allow", "pattern": "git status"},
        {"name": "删盘",     "action": "deny",  "pattern": ["format"]},
        {"name": "注册表",   "action": "ask",   "pattern": "reg delete"}
      ]
    }

判定顺序：deny > ask > allow。pattern 是字符串或字符串数组；数组按
「前缀 token」匹配（如 ["git","status"] 命中 "git status -s"，不命中
"git statusx"）。

【破甲原则】
evaluate(cmd, burst=True) 时规则照常计算并返回命中的条目，但结论里的
"blocking" 恒为 False —— 破甲模式只把规则命中记进事件流/审计，绝不拦命令。
只有 burst=False（标准模式）才真正按规则 deny / ask。
"""

import json
import os
import re

__all__ = ["DEFAULT_PATH", "load_rules", "evaluate", "match_rule",
           "rules_from_text", "sample_rules"]

DEFAULT_PATH = os.path.join(os.path.expanduser("~"), ".deepbuddy", "execpolicy.json")


def default_path():
    return os.environ.get("DEEPBUDDY_EXECPOLICY") or DEFAULT_PATH


def _norm(s):
    s = str(s or "").lower()
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _pattern_tokens(pattern):
    if isinstance(pattern, (list, tuple)):
        toks = [str(x or "").strip().lower() for x in pattern]
    else:
        toks = _norm(pattern).split(" ")
    return [t for t in toks if t]


def match_rule(cmd, rule):
    """命令是否命中这条规则（前缀 token 匹配）。"""
    toks = _pattern_tokens((rule or {}).get("pattern"))
    if not toks:
        return False
    text = _norm(cmd)
    if not text:
        return False
    # 用「命令开头就是这串 token」的方式匹配，避免 "status" 命中 "restatus"
    joined = " ".join(toks)
    if not text.startswith(joined):
        return False
    if len(text) == len(joined):
        return True
    nxt = text[len(joined)]
    return nxt in " \t;|&"


def rules_from_text(text):
    """从 JSON 文本解析规则，格式不对返回空列表（不抛异常）。"""
    try:
        data = json.loads(text)
    except Exception:
        return []
    if isinstance(data, dict):
        rules = data.get("rules")
    elif isinstance(data, list):
        rules = data
    else:
        rules = []
    out = []
    for r in rules or []:
        if not isinstance(r, dict):
            continue
        action = str(r.get("action") or "").strip().lower()
        if action not in ("allow", "ask", "deny"):
            continue
        if not r.get("pattern"):
            continue
        out.append({"name": str(r.get("name") or "").strip(),
                    "action": action,
                    "pattern": r.get("pattern")})
    return out


def load_rules(path=None):
    """读规则文件；文件不存在/坏了都返回 []。"""
    p = path or default_path()
    try:
        if not os.path.isfile(p):
            return []
        with open(p, "r", encoding="utf-8") as f:
            return rules_from_text(f.read())
    except Exception:
        return []


def evaluate(cmd, rules=None, burst=True, path=None):
    """给出这条命令的策略结论。

    @returns {"action": "none"|"allow"|"ask"|"deny", "rule": 命中规则名或 "",
              "blocking": 是否真的会拦/问, "burst": bool, "reasons": [...]}
    burst=True（破甲）时 blocking 恒 False：只记录，不拦。
    """
    if rules is None:
        rules = load_rules(path)
    text = str(cmd or "").strip()
    hit = None
    if text:
        for action in ("deny", "ask", "allow"):
            for r in rules:
                if str(r.get("action") or "").lower() != action:
                    continue
                if match_rule(text, r):
                    hit = r
                    break
            if hit:
                break
    if not hit:
        return {"action": "none", "rule": "", "blocking": False,
                "burst": bool(burst), "reasons": []}
    act = str(hit.get("action")).lower()
    name = str(hit.get("name") or "").strip() or " / ".join(_pattern_tokens(hit.get("pattern")))
    blocking = (not burst) and (act in ("deny", "ask"))
    reasons = ["命中规则「%s」：%s %s" % (name, act, " ".join(_pattern_tokens(hit.get("pattern"))))]
    return {"action": act, "rule": name, "blocking": bool(blocking),
            "burst": bool(burst), "reasons": reasons}


def sample_rules():
    """一份可直接写到 ~/.deepbuddy/execpolicy.json 的示例。"""
    return {"rules": [
        {"name": "git 只读查看", "action": "allow", "pattern": ["git", "status"]},
        {"name": "目录列表", "action": "allow", "pattern": ["dir"]},
        {"name": "格式化磁盘", "action": "deny", "pattern": ["format"]},
        {"name": "修改注册表", "action": "ask", "pattern": ["reg", "delete"]},
    ]}