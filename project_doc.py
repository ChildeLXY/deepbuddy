# -*- coding: utf-8 -*-
"""
DeepBuddy · 项目说明文件分层加载（project_doc）
================================================
参考 openai/codex 的 AGENTS.md 机制（Apache-2.0，独立实现）：

- 从工作目录一路向上找到盘符根，逐层收集项目说明文件；
- 每个目录只要发现一个就够，优先级：
    DEEPBUDDY.md > AGENTS.md > CLAUDE.md
  这样从 Claude Code / Codex 搬过来的项目不用改名就能直接用；
- 按「根目录 → 子目录」顺序拼进系统提示词，后面的（更近的）约定
  自然覆盖前面的；
- 有大小上限，防止一个大文件把上下文预算吃光。

纯标准库，零副作用（只读文件），可被单测直接调用。
"""

import os

__all__ = ["DOC_NAMES", "MAX_FILE_CHARS", "MAX_TOTAL_CHARS",
           "find_docs", "load", "render"]

#: 每个目录里按这个顺序找，命中一个即停
DOC_NAMES = ("DEEPBUDDY.md", "AGENTS.md", "CLAUDE.md")

MAX_FILE_CHARS = 12000
MAX_TOTAL_CHARS = 24000


def _is_file(p):
    try:
        return os.path.isfile(p)
    except Exception:
        return False


def find_docs(start_dir):
    """从 start_dir 向上走到盘符根，返回按「根 → 当前」排序的说明文件列表。

    每个目录只取优先级最高的那一个文件（避免同一份约定被放两遍）。
    """
    if not start_dir:
        return []
    try:
        cur = os.path.abspath(start_dir)
    except Exception:
        return []
    if not os.path.isdir(cur):
        # 传进来的是文件就取它所在目录
        cur = os.path.dirname(cur)
    chain = []
    seen = set()
    while cur and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    found = []
    for d in reversed(chain):          # 根 → 当前
        for name in DOC_NAMES:
            p = os.path.join(d, name)
            if _is_file(p):
                found.append(p)
                break
    return found


def _read_text(path, limit):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            s = f.read(limit + 200)
    except Exception:
        return ""
    s = s.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(s) > limit:
        s = s[:limit].rstrip() + "\n…（内容过长已截断，共 %d 字符）" % len(s)
    return s


def load(start_dir, max_file_chars=MAX_FILE_CHARS,
         max_total_chars=MAX_TOTAL_CHARS):
    """读取并合并项目说明。

    @returns {"files": [绝对路径...], "text": "拼好的正文", "items": [{"path","text","truncated"}]}
    """
    files = find_docs(start_dir)
    items = []
    total = 0
    for p in files:
        remain = max_total_chars - total
        if remain <= 0:
            break
        budget = min(max_file_chars, remain)
        text = _read_text(p, budget)
        if not text:
            continue
        items.append({"path": p, "text": text})
        total += len(text)
    return {"files": [it["path"] for it in items],
            "items": items,
            "text": "\n\n".join(
                "<!-- %s -->\n%s" % (os.path.basename(it["path"]), it["text"])
                for it in items)}


def render(doc):
    """把 load() 的结果渲染成可拼进 system prompt 的一段文字。

    没有找到任何说明文件时返回空字符串（不污染提示词）。
    """
    if not doc or not doc.get("items"):
        return ""
    lines = ["\n\n【项目说明（用户项目里的约定，优先遵守；与当前任务冲突时以当前任务为准）】"]
    for it in doc["items"]:
        lines.append("---- 来自 %s ----" % it["path"])
        lines.append(it["text"])
    return "\n".join(lines)