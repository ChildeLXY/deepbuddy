# -*- coding: utf-8 -*-
"""
segmenter —— 长会话切段（前缀固定 + 增量段）
=============================================

对接混合架构的前缀复用：28k 前缀二次复用只需 4.7s，所以会话被切成
  - prefix  : system 前缀 + 首段固定任务，永远不被切断、随 checkpoint 复用
  - segments: 前缀之后的增量段，每段 ≤ segment_tokens，在消息边界下刀

切段规则：
  1. system 消息一律进 prefix，绝不切到段里
  2. 切点只落在消息边界，不劈单条消息（单条消息超长也整条保留）
  3. 前缀超预算时按消息边界收缩，至少保住第一条 system

token 估算与 ctx_budget 同思路（CJK 约 1.05 字符/token，ASCII 约 3.2），
系数偏保守；这里只用于决定「在哪条消息下刀」，精确值以 usage 为准。
"""

import re

CJK_PER_TOKEN = 1.05
ASCII_PER_TOKEN = 3.2
MSG_OVERHEAD = 6

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")


def estimate_text(text):
    s = str(text or "")
    if not s:
        return 0
    cjk = len(_CJK.findall(s))
    rest = len(s) - cjk
    return int(cjk / CJK_PER_TOKEN + rest / ASCII_PER_TOKEN) + 1


def msg_tokens(m):
    """单条消息的估算 token（含结构开销）。"""
    m = m or {}
    total = MSG_OVERHEAD + estimate_text(m.get("content"))
    calls = m.get("tool_calls")
    if calls:
        import json
        total += estimate_text(json.dumps(calls, ensure_ascii=False))
    return total


def count_tokens(messages):
    return sum(msg_tokens(m) for m in (messages or []))


def _is_system(m):
    return (m or {}).get("role") == "system"


def _is_tool_result(m):
    """工具结果：不能进固定前缀（它依赖前面的调用，前缀复用要保持干净）。"""
    m = m or {}
    if m.get("role") == "tool":
        return True
    return str(m.get("content") or "").startswith("【工具 ") or \
        str(m.get("content") or "").startswith("【系统")


def split_prefix_incremental(messages, prefix_tokens, segment_tokens):
    """把会话切成「固定前缀 + 增量段」。

    返回 dict:
      {
        "prefix":   [system / 首任务消息...],
        "segments": [[段1消息...], [段2消息...], ...],
        "prefix_token": int,
      }

    - prefix_tokens : 前缀目标 token 上限；system 消息无条件保留，其余按
      消息边界尽量填到上限
    - segment_tokens : 每个增量段的 token 上限
    """
    messages = list(messages or [])
    prefix = []
    rest = []

    # 1. system 消息先全部进 prefix；遇到第一条非 system 就归入 rest
    started = False
    for m in messages:
        if not started and _is_system(m):
            prefix.append(m)
        else:
            started = True
            rest.append(m)

    # 2. 前缀按预算尽量吃后续消息（消息边界下刀）
    pt = count_tokens(prefix)
    i = 0
    while i < len(rest):
        t = msg_tokens(rest[i])
        if _is_tool_result(rest[i]):
            break
        if pt + t > prefix_tokens and prefix:
            break
        prefix.append(rest[i])
        pt += t
        i += 1
    rest = rest[i:]

    # 3. 剩余消息按段长切块，边界在消息处
    segments = []
    cur = []
    cur_t = 0
    for m in rest:
        t = msg_tokens(m)
        if cur and cur_t + t > segment_tokens:
            segments.append(cur)
            cur, cur_t = [], 0
        cur.append(m)
        cur_t += t
    if cur:
        segments.append(cur)

    return {"prefix": prefix, "segments": segments, "prefix_token": pt}


def segment_session(messages, max_tokens):
    """按段长把整段会话切块；system 前缀整体作为第一段且不被切断。

    返回消息列表的列表（segments）。空会话返回 []。
    """
    messages = list(messages or [])
    if not messages:
        return []
    prefix = [m for m in messages if _is_system(m)]
    rest = [m for m in messages if not _is_system(m)]
    out = []
    if prefix:
        out.append(prefix)
    cur, cur_t = [], 0
    for m in rest:
        t = msg_tokens(m)
        if cur and cur_t + t > max_tokens:
            out.append(cur)
            cur, cur_t = [], 0
        cur.append(m)
        cur_t += t
    if cur:
        out.append(cur)
    return out


def prefix_hash(messages):
    """前缀指纹：engine 用它判断前缀有没有变、能否复用旧 checkpoint。

    只取 system 与首条任务的角色+内容做摘要，避免把增量段算进去。
    """
    import hashlib
    head = [m for m in (messages or []) if _is_system(m)][:1]
    if messages and not head:
        head = [messages[0]]
    blob = "\n".join("%s::%s" % (m.get("role"), m.get("content")) for m in head)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]
