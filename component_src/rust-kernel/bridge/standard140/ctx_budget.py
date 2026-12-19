# -*- coding: utf-8 -*-
"""
ctx_budget —— 上下文预算层（项目自研）
====================================================
1. tool-pairing  : 裁剪只在「工具调用 / 工具结果」成对边界处下刀
2. pruner        : 工具结果确定性头/中/尾剪枝，零模型、可复现
3. token-meter   : 按 token 而不是按条数做预算
4. aging / ledger / compact_history / ContextManager：V1.3.2 新增的上下文管理架构

纯函数模块：不读文件、不依赖 GUI、不调用模型，方便单测与复用。
"""

import json
import re

# 剪枝参数：阈值必须 ≥ head + len(MARKER) + tail。
PRUNE_THRESHOLD = 8192
PRUNE_HEAD = 4096
PRUNE_TAIL = 1024
PRUNE_MARKER = "\n\n[... tool result middle pruned / 中间已省略 ...]\n\n"

# 永远保留的消息条数：system + 首条用户任务
HEAD_KEEP = 2
# 每条消息的结构开销（role / 模板标记），实测 21 条消息约 6 token/条
MSG_OVERHEAD = 6
# 估算系数：用 llama-server 返回的真实 prompt_tokens 校准过（2026-11-24 实测
# 42,674 字符 / 31,606 token）。CJK 约 1.05 字符/token，ASCII 约 3.2。
# 系数故意偏保守（高估约 6%），宁可早裁一点，也不要撞窗口。
CJK_PER_TOKEN = 1.05
ASCII_PER_TOKEN = 3.2

# ── V1.3.2 上下文架构：旧结果老化 + 结构化工作记忆 + 多轮历史压缩 ──
# 只压缩「较早」的工具结果，最近 keep_tail 条保持原文，保证模型仍能读到最新证据。
AGE_KEEP_TAIL = 6
AGE_THRESHOLD = 1400
AGE_HEAD = 760
AGE_TAIL = 300
AGE_TRIGGER_RATIO = 0.72
OLD_AGE_MARKER = ("…［旧工具结果已压缩：省略 %d 字符；完整输出仍在 spill 文件/"
                  "可按原路径重读，不要凭记忆猜］…")

# 各后端可用的上下文窗口（token）
_WINDOW = {
    "cpp": 32768,      # llama-server -c 32768
    "ollama": 8192,    # chat() 默认 num_ctx=8192
    "cloud": 131072,   # 云端代理，按各家最小公倍数保守取
}
# 留给输出与安全余量的比例
BUDGET_RATIO = 0.78

# 用户按模型设置的真实窗口（config.json 的 model_contexts）。
# 键是下拉框里的完整模型名（含 #cpp / #cloud 后缀）。
_WINDOWS_OVERRIDE = {}


def set_model_window(model, tokens):
    """登记某个模型的真实上下文窗口（UI 里「模型与上下文」保存时调用）。"""
    key = str(model or "")
    try:
        n = int(tokens or 0)
    except Exception:
        return False
    if not key or n < 512 or n > 1010000:
        return False
    _WINDOWS_OVERRIDE[key] = n
    return True


def clear_model_windows():
    _WINDOWS_OVERRIDE.clear()


def window_of(model=None):
    """某模型的可分配窗口（token）；没登记就按后端默认。"""
    key = str(model or "")
    if key in _WINDOWS_OVERRIDE:
        return _WINDOWS_OVERRIDE[key]
    name = key.lower()
    if name.endswith("#cpp"):
        return _WINDOW["cpp"]
    if name.endswith("#cloud"):
        return _WINDOW["cloud"]
    return _WINDOW["ollama"]

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


# ---------------------------------------------------------------- token 估算
def estimate_text(text):
    """粗略 token 估算：CJK 约 1.05 字符/token，其余约 3.2 字符/token。

    系数用真机 prompt_tokens 校准过，结果偏高约 6%——估算只用来决定
    「要不要裁剪」，宁可早裁，也不能低估后撞窗口。精确值以 usage 为准。
    """
    s = str(text or "")
    if not s:
        return 0
    cjk = len(_CJK.findall(s))
    rest = len(s) - cjk
    return int(cjk / CJK_PER_TOKEN + rest / ASCII_PER_TOKEN) + 1


def count_tokens(messages):
    """整段对话的估算 token 数（含每条消息的结构开销）。

    P0-2 之后对话有两种形状：JSON 协议的（工具结果塞在 user 消息文本里）
    和原生工具调用的（assistant.tool_calls + role:tool）。后者参数在结构字段里
    而不是 content 里，不计就会低估 → 裁晚了直接撞窗口。
    """
    total = 0
    for m in messages or []:
        total += MSG_OVERHEAD + estimate_text(m.get("content"))
        calls = m.get("tool_calls")
        if calls:
            total += estimate_text(json.dumps(calls, ensure_ascii=False))
        if m.get("reasoning_content"):
            total += estimate_text(m.get("reasoning_content"))
    return total


def ctx_budget(model=None):
    """按模型/后端给出可用的消息 token 预算（已扣除输出余量）。"""
    window = window_of(model)
    return max(2000, int(window * BUDGET_RATIO))


# ---------------------------------------------------------------- 工具对平衡
def _content(m):
    return str((m or {}).get("content") or "")


def is_tool_result(m):
    """工具结果：JSON 协议是 user 角色 + 「【工具 」开头；
    原生工具调用（P0-2）是标准 role:tool。两种都要认，否则配对会算错。"""
    m = m or {}
    if m.get("role") == "tool":
        return True
    return m.get("role") == "user" and _content(m).startswith("【工具 ")


def is_system_notice(m):
    """紧跟在 assistant 后面的系统提示，同样不能与它的上一条拆开。"""
    return (m or {}).get("role") == "user" and _content(m).startswith("【系统")


def is_tool_call(m):
    """assistant 消息是不是一次工具调用。

    原生协议看 tool_calls 结构字段；JSON 协议看 content 里有没有 "tool" 键。
    """
    m = m or {}
    if m.get("role") != "assistant":
        return False
    if m.get("tool_calls"):
        return True
    return '"tool"' in _content(m)


def is_dependent(m):
    """依赖前一条 assistant 消息、不能单独存活的尾部消息。"""
    return is_tool_result(m) or is_system_notice(m)


def _action_digest(msgs, max_items=8):
    """把被裁掉的中间步骤压成一行「已做过什么」。

    对应工作记忆账本：裁剪不能只丢一句「省略了 N 条」——那样模型会忘了
    自己改过哪些文件、跑过什么命令，于是重复劳动或直接编造结果。这里用确定性
    摘要（不调模型）保留动作序列：工具名 + 关键参数 + 最后一条结果摘要。
    """
    items = []
    for m in msgs or []:
        role = m.get("role")
        if role == "assistant":
            for c in (m.get("tool_calls") or []):
                fn = (c or {}).get("function") or {}
                name = str(fn.get("name") or "").strip()
                if not name:
                    continue
                arg = str(fn.get("arguments") or "").replace("\n", " ").strip()
                items.append("%s(%s)" % (name, arg[:50]) if arg else name)
        elif role == "tool":
            name = str(m.get("name") or "tool").strip()
            txt = str(m.get("content") or "").replace("\n", " ").strip()
            if txt:
                items.append("%s→%s" % (name, txt[:40]))
    # 连续重复的动作只留一次（模型最常犯的错就是原地打转）
    out = []
    for it in items:
        if not out or out[-1] != it:
            out.append(it)
    if len(out) > max_items:
        out = out[-max_items:]
    return "；".join(out)


def _brief(text, n=100):
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s[:n] + ("…" if len(s) > n else "")


_WRITE_NAMES = {"write_file", "edit_file", "apply_patch", "double_edit", "write_docx",
                "append_docx", "write_docx_doc", "write_pptx", "write_xlsx",
                "write_ppt", "write_sheet", "python_write", "write_html"}


def build_ledger(msgs, max_items=10):
    """确定性「工作记忆账本」：不调模型，把被压缩区压成可执行的事实摘要。

    包含：操作序列（工具名+关键参数+短结果）、改动过的文件、最近的失败线索。
    比单纯的动作列表更能防止模型重复劳动或忘记自己写过什么。
    """
    msgs = msgs or []
    parts = []
    digest = _action_digest(msgs, max_items=max_items)
    if digest:
        parts.append("操作步骤：%s" % digest)
    files, errors = [], []
    for m in msgs:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        if role == "assistant":
            for c in (m.get("tool_calls") or []):
                fn = (c or {}).get("function") or {}
                name = str(fn.get("name") or "").strip()
                if name not in _WRITE_NAMES:
                    continue
                raw = fn.get("arguments")
                try:
                    a = json.loads(raw) if isinstance(raw, str) else (raw or {})
                except Exception:
                    a = {}
                p = a.get("path") or a.get("file") or a.get("target") or ""
                if p and str(p) not in files:
                    files.append(str(p)[:160])
        elif role == "tool" or (role == "user" and _content(m).startswith("【工具 ")):
            txt = _content(m)
            low = txt.lower()
            if any(k in low for k in ("error", "traceback", "失败", "不存在",
                                      "异常", "denied", "winerror")):
                b = _brief(txt, 140)
                if b and b not in errors:
                    errors.append(b)
    if files:
        parts.append("改动文件：%s" % "、".join(files[:8]))
    if errors:
        parts.append("最近问题：%s" % " ｜ ".join(errors[-3:]))
    return "；".join(parts)


def age_tool_results(messages, keep_tail=AGE_KEEP_TAIL, threshold=AGE_THRESHOLD,
                     head=AGE_HEAD, tail=AGE_TAIL):
    """旧工具结果按头/尾老化，中间内容折叠；最近 keep_tail 条保持原文。

    返回 (out, aged_count, saved_tokens)。不改变角色/配对结构（native 的
    role:tool 与 JSON 的「【工具 …】」文本都保留前缀）。
    """
    out = list(messages or [])
    n = len(out)
    cutoff = max(HEAD_KEEP, n - max(0, int(keep_tail)))
    aged, saved = 0, 0
    for i in range(HEAD_KEEP, cutoff):
        m = out[i]
        if not isinstance(m, dict):
            continue
        is_tool = m.get("role") == "tool"
        is_json_tool = m.get("role") == "user" and _content(m).startswith("【工具 ")
        if not (is_tool or is_json_tool):
            continue
        body = _content(m)
        if OLD_AGE_MARKER.split("%d")[0] in body:
            continue
        if len(body) <= threshold:
            continue
        prefix, core = "", body
        if is_json_tool:
            nl = body.find("\n")
            if nl > 0:
                prefix, core = body[:nl + 1], body[nl + 1:]
        if len(core) <= head + tail + 80:
            continue
        omitted = len(core) - head - tail
        new_core = core[:head] + "\n\n" + (OLD_AGE_MARKER % omitted) + "\n\n" + core[-tail:]
        nm = dict(m)
        nm["content"] = prefix + new_core
        before = count_tokens([m])
        after = count_tokens([nm])
        if after < before:
            out[i] = nm
            aged += 1
            saved += before - after
    return out, aged, saved


def compact_history(history, model=None, max_tokens=None, keep_turns=4):
    """多轮会话历史压缩：保留最近若干轮原文，更早轮次压成确定性摘要。

    返回新列表（不修改原 history）；预算充足时原样返回同一列表对象。
    摘要合并进第一条保留的 user 消息，保证消息角色仍交替、首条仍是 user。
    """
    hist = list(history or [])
    if not hist:
        return hist
    limit = int(max_tokens) if max_tokens else int(ctx_budget(model) * 0.35)
    limit = max(400, limit)
    if count_tokens(hist) <= limit:
        return hist

    keep = max(2, int(keep_turns) * 2)
    while True:
        cut = max(0, len(hist) - keep)
        while 0 < cut < len(hist) and hist[cut].get("role") != "user":
            cut -= 1
        def _build():
            dropped, kept = hist[:cut], hist[cut:]
            if not dropped:
                return hist
            lines, turns = [], 0
            for m in dropped:
                role = m.get("role")
                txt = _brief(m.get("content"), 96)
                if role == "user":
                    lines.append("用户：" + txt)
                    turns += 1
                elif role == "assistant":
                    lines.append("助手：" + txt)
            if len(lines) > 10:
                lines = lines[:3] + ["…（中间省略 %d 条旧对话）…" % (len(lines) - 8)] + lines[-5:]
            summary = ("【更早对话摘要：已压缩 %d 轮旧对话，保留最近轮次原文；"
                       "需要细节可再向用户确认】\n%s" % (turns, "\n".join(lines)))
            kept = [dict(x) for x in kept]
            if kept and kept[0].get("role") == "user":
                first = dict(kept[0])
                first["content"] = summary + "\n\n" + _content(first)
                kept[0] = first
                return kept
            return [{"role": "user", "content": summary}] + kept
        cand = _build()
        if count_tokens(cand) <= limit or keep <= 2 or cut <= 0:
            return cand
        keep -= 2


class ContextManager(object):
    """统一上下文预算管理器（V1.3.2）。

    每次请求前执行四级流水线：
      1. token 计量 + 动态预算（窗口 - 工具 schema/输出保留）；
      2. 接近阈值时先老化旧工具结果（保最近原文）；
      3. 仍超预算则按 tool-pairing 安全裁剪并插入工作记忆账本；
      4. 记录压缩次数/节省 token/峰值用量，供状态栏与诊断面板读取。
    """

    def __init__(self, model=None, reserve_tokens=0, keep_tail=AGE_KEEP_TAIL):
        self.model = model
        self.reserve = max(0, int(reserve_tokens or 0))
        self.keep_tail = max(0, int(keep_tail))
        self.stats = {"compactions": 0, "aged": 0, "aged_steps": 0,
                      "saved_tokens": 0, "dropped_tokens": 0, "raw_used": 0,
                      "last_used": 0, "peak_used": 0, "budget": 0,
                      "window": 0, "messages": 0}

    def prepare(self, messages, tools_tokens=0):
        budget = max(2000, ctx_budget(self.model) - self.reserve
                     - max(0, int(tools_tokens or 0)))
        raw_used = count_tokens(messages)
        out = messages
        if raw_used > int(budget * AGE_TRIGGER_RATIO) and len(messages) > HEAD_KEEP + self.keep_tail:
            aged_out, aged, saved = age_tool_results(messages, keep_tail=self.keep_tail)
            if aged:
                out = aged_out
                self.stats["aged"] += aged
                self.stats["aged_steps"] += 1
                self.stats["saved_tokens"] += saved
        before_trim = count_tokens(out)
        out = trim_messages(out, budget_tokens=budget, model=self.model)
        used = count_tokens(out)
        if used < before_trim:
            self.stats["compactions"] += 1
            self.stats["dropped_tokens"] += before_trim - used
        self.stats.update(window=window_of(self.model), budget=budget,
                          raw_used=raw_used, last_used=used,
                          messages=len(out))
        if used > self.stats.get("peak_used", 0):
            self.stats["peak_used"] = used
        self.last_messages = out
        return out

    def snapshot(self):
        d = dict(self.stats)
        d["window"] = window_of(self.model)
        d["reserve"] = self.reserve
        return d


def usage_breakdown(messages):
    """按角色拆分 token，供上下文用量面板展示。"""
    parts = {"system": 0, "user": 0, "assistant": 0, "tool": 0}
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        key = role if role in parts else "user"
        parts[key] += count_tokens([m])
    return parts


def trim_messages(messages, budget_tokens=None, model=None, describe=False):
    """按 token 预算裁剪对话，只在成对边界下刀。

    - 预算内：原样返回同一个列表对象（调用方可用 `is` 判断）
    - 超预算：保留 system + 首条任务，从尾部按 token 累加，切点若落在
      「工具结果 / 系统提示」上，就把它的上一条调用一起拉进来，
      最后插入一条省略提示。
    - 省略提示里带上被丢步骤的动作摘要（工作记忆账本的可读版）。
    - describe=True 时额外返回 (used, budget) 供 UI 展示。
    """
    if not messages:
        return ([], 0, 0) if describe else messages
    budget = budget_tokens or ctx_budget(model)
    used = count_tokens(messages)
    if used <= budget:
        return (messages, used, budget) if describe else messages

    tail_start = len(messages)
    acc = 0
    while tail_start > HEAD_KEEP:
        t = count_tokens([messages[tail_start - 1]])
        if acc + t > budget:
            break
        acc += t
        tail_start -= 1

    # 配对修正：切点落在依赖消息上 → 把它的调用一起带进来（安全优先于省钱）
    while HEAD_KEEP < tail_start < len(messages) and is_dependent(messages[tail_start]):
        tail_start -= 1
        acc += count_tokens([messages[tail_start]])

    dropped = tail_start - HEAD_KEEP
    if dropped <= 0:
        return (messages, used, budget) if describe else messages

    head = list(messages[:HEAD_KEEP])
    digest = _action_digest(messages[HEAD_KEEP:tail_start])
    ledger = build_ledger(messages[HEAD_KEEP:tail_start])
    detail = ledger or digest
    if detail:
        content = ("（更早的 %d 条中间步骤已省略。已做过的事，按顺序：%s。"
                   "需要原始输出就用 read_file 重新读取对应文件，"
                   "或重新执行对应工具取回；不要凭记忆猜结果。）" % (dropped, detail))
    else:
        content = "（更早的 %d 条中间步骤已省略，继续当前任务）" % dropped
    notice = {"role": "user", "content": content}
    out = head + [notice] + list(messages[tail_start:])
    return (out, used, budget) if describe else out


# ---------------------------------------------------------------- 结果剪枝
def prune_result(text, threshold=PRUNE_THRESHOLD, head=PRUNE_HEAD, tail=PRUNE_TAIL):
    """确定性头/中/尾剪枝，返回 (新文本, 省略字符数)。

    - 未超阈值：原样返回，省略 0
    - 超阈值：head 前缀 + marker + tail 后缀，保证结果一定更短
    Python 的 str 按码位索引，天然不会劈开代理对。
    """
    s = str(text or "")
    if len(s) <= threshold:
        return s, 0
    removed = len(s) - head - tail
    if removed <= 0:
        return s, 0
    out = s[:head] + PRUNE_MARKER + (s[-tail:] if tail else "")
    return out, removed


def omit_notice(omitted):
    """剪枝后的取回指引：告诉模型少了多少、怎么拿回来。"""
    if not omitted or omitted <= 0:
        return ""
    return ("\n\n（中间 %d 个字符已省略；需要完整内容请分段读取，"
            "或缩小范围后重新取一次）" % omitted)


def fit_tool_result(text, threshold=PRUNE_THRESHOLD):
    """工具结果统一过闸：返回 (给模型看的文本, 是否被剪枝)。"""
    out, omitted = prune_result(text, threshold=threshold)
    if omitted:
        return out + omit_notice(omitted), True
    return out, False


# ---------------------------------------------------------------- 有界输出
# 输出保留器：只管「留了什么、丢了多少」，业务语义
# （怎么分组、给什么指引）仍归各工具自己。omitted 一律是精确数，不用「更多」糊弄。

class ItemRetainer:
    """按条数上限保留前 N 个逻辑项，并给出精确省略数。"""

    def __init__(self, max_items):
        if not isinstance(max_items, int) or max_items < 0:
            raise ValueError("max_items 必须是非负整数")
        self.max_items = max_items
        self._items = []
        self._seen = 0

    def push(self, item):
        """喂入一项；返回 (是否保留, 是否已截断)。"""
        self._seen += 1
        if len(self._items) < self.max_items:
            self._items.append(item)
            return True, False
        return False, True

    def finish(self):
        kept = len(self._items)
        return {"items": list(self._items), "seen": self._seen, "kept": kept,
                "omitted": self._seen - kept}


class TextRetainer:
    """按字符上限保留头部 / 尾部 / 头+尾，并给出精确省略数。"""

    def __init__(self, kind="head", max_chars=8000, tail_chars=0):
        if kind not in ("head", "tail", "headTail"):
            raise ValueError("kind 只能是 head / tail / headTail")
        if not isinstance(max_chars, int) or max_chars < 0:
            raise ValueError("max_chars 必须是非负整数")
        if kind == "headTail" and (not isinstance(tail_chars, int) or tail_chars < 0):
            raise ValueError("tail_chars 必须是非负整数")
        self.kind = kind
        self.max_chars = max_chars
        self.tail_chars = tail_chars if kind == "headTail" else 0

    def finish(self, text):
        s = str(text or "")
        total = len(s)
        if self.kind == "head":
            head, tail = self.max_chars, 0
        elif self.kind == "tail":
            head, tail = 0, self.max_chars
        else:
            head, tail = self.max_chars, self.tail_chars
        if head + tail >= total:
            return {"text": s, "truncated": False, "omitted": 0, "total": total}
        out = (s[:head] if head else "") + (s[-tail:] if tail else "")
        return {"text": out, "truncated": True, "omitted": total - head - tail,
                "total": total}


def describe_omitted(omitted, unit="字符"):
    """省略措辞：精确数就说精确数，没有就什么都不说。"""
    if omitted and omitted > 0:
        return "（已省略 %d 个%s）" % (omitted, unit)
    return ""


# ---------------------------------------------------------------- 重复调用提醒
# 重复调用提醒：本地小模型最常见的退化就是同一工具
# 同一参数反复打，结果当然不变。到阈值就提醒它换路子，而不是干等到 MAX_STEPS。

class RepeatTracker:
    """跟踪「同工具 + 完全同参」的连续调用次数。"""

    def __init__(self, threshold=2):
        self.threshold = max(1, int(threshold))
        self._last = None
        self._count = 0

    def key(self, tool, args):
        try:
            a = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
        except Exception:
            a = str(args)
        return (str(tool), a)

    def feed(self, tool, args):
        """喂一次调用；达到阈值后返回给模型看的提醒，否则返回空串。"""
        k = self.key(tool, args)
        if k == self._last:
            self._count += 1
        else:
            self._last, self._count = k, 1
        if self._count <= self.threshold:
            return ""
        return ("【系统提示】你已经连续 %d 次用完全相同的参数调用 %s，结果不会变。"
                "换一种做法（不同参数 / 不同工具 / 先看目录再决定），"
                "或者用 finish 如实汇报当前进展。" % (self._count, tool))

    def reset(self):
        self._last, self._count = None, 0

