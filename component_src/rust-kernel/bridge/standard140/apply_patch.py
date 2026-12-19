# -*- coding: utf-8 -*-
"""
DeepBuddy · 补丁式多文件编辑（apply_patch）
============================================
补丁格式沿用 openai/codex 的公开补丁格式（Apache-2.0，本文件为独立实现）：

    *** Begin Patch
    *** Add File: src/new.py
    +print("hi")
    *** Update File: src/app.py
    @@ def main():
     old line
    -removed line
    +added line
    *** Delete File: old.txt
    *** End Patch

支持的操作：
  - Add File     新建文件（每行以 + 开头）
  - Update File  按上下文块替换（' ' 上下文 / '-' 删除 / '+' 新增，@@ 可带锚点文字）
                 后面紧跟 *** Move to: 新路径 时可在改完后重命名
  - Delete File  删除文件

所有操作先在内存里算完，任何一块失败整份补丁都不落盘（原子性），
这样模型改错一块不会留下半截改动。
"""

import os
import re

__all__ = ["PatchError", "parse_patch", "apply_patch_text"]


class PatchError(Exception):
    """补丁格式错误或无法应用。"""


_ADD_RE = re.compile(r"^\*\*\* Add File:\s*(.+?)\s*$")
_UPD_RE = re.compile(r"^\*\*\* Update File:\s*(.+?)\s*$")
_DEL_RE = re.compile(r"^\*\*\* Delete File:\s*(.+?)\s*$")
_MOVE_RE = re.compile(r"^\*\*\* Move to:\s*(.+?)\s*$")


def _is_header(line):
    return line.startswith("*** ")


def _parse_add_follow(lines, i):
    """读 Add File 正文，返回 (content, next_i)。"""
    body = []
    n = len(lines)
    while i < n and not _is_header(lines[i]):
        ln = lines[i]
        if ln.startswith("+"):
            body.append(ln[1:])
        elif ln == "":
            body.append("")
        else:
            raise PatchError("Add File 段里每行都要以 + 开头：%r" % ln[:80])
        i += 1
    text = "\n".join(body)
    if text and not text.endswith("\n"):
        text += "\n"
    return text, i


def _parse_hunks(lines, i):
    """读 Update File 的若干 hunk，返回 (hunks, next_i)。"""
    hunks = []
    cur = None
    n = len(lines)
    while i < n and not _is_header(lines[i]):
        ln = lines[i]
        if ln.startswith("@@"):
            if cur is not None:
                hunks.append(cur)
            cur = {"anchor": ln[2:].strip(), "lines": []}
            i += 1
            continue
        if cur is None:
            # 没写 @@ 直接写上下文也接受
            cur = {"anchor": "", "lines": []}
        if ln.startswith("+"):
            cur["lines"].append(("+", ln[1:]))
        elif ln.startswith("-"):
            cur["lines"].append(("-", ln[1:]))
        elif ln.startswith(" "):
            cur["lines"].append((" ", ln[1:]))
        elif ln == "":
            # 行尾空白被模型吃掉的空上下文行
            cur["lines"].append((" ", ""))
        else:
            raise PatchError("Update File 段里有无法识别的行：%r" % ln[:80])
        i += 1
    if cur is not None:
        hunks.append(cur)
    return hunks, i


def parse_patch(text):
    """把补丁文本解析成操作列表，格式不对抛 PatchError。"""
    if not text or not str(text).strip():
        raise PatchError("补丁为空")
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    while lines and lines[-1].strip() == "":
        lines.pop()
    while lines and lines[0].strip() == "":
        lines.pop(0)
    if not lines or lines[0].strip() != "*** Begin Patch":
        raise PatchError("补丁第一行必须是 *** Begin Patch")
    if not lines or lines[-1].strip() != "*** End Patch":
        raise PatchError("补丁最后一行必须是 *** End Patch")

    ops = []
    i = 1
    end = len(lines) - 1
    while i < end:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        m = _ADD_RE.match(line)
        if m:
            content, i = _parse_add_follow(lines, i + 1)
            ops.append({"op": "add", "path": m.group(1), "content": content})
            continue
        m = _UPD_RE.match(line)
        if m:
            path = m.group(1)
            i += 1
            move_to = None
            if i < end:
                mm = _MOVE_RE.match(lines[i])
                if mm:
                    move_to = mm.group(1)
                    i += 1
            hunks, i = _parse_hunks(lines, i)
            if not hunks:
                raise PatchError("Update File 没有改动内容：%s" % path)
            ops.append({"op": "update", "path": path,
                        "move_to": move_to, "hunks": hunks})
            continue
        m = _DEL_RE.match(line)
        if m:
            ops.append({"op": "delete", "path": m.group(1)})
            i += 1
            continue
        raise PatchError("无法识别的补丁头：%r" % line[:80])

    if not ops:
        raise PatchError("补丁里没有任何文件操作")
    return ops


def _eq(a, b):
    """行相等：允许行尾空白有细微差别（模型很容易多打/少打一个空格）。"""
    return a == b or a.rstrip() == b.rstrip()


def _find_block(file_lines, old_lines, start=0):
    """在 file_lines 的 start 之后找连续匹配 old_lines 的起点，找不到 -1。"""
    n = len(old_lines)
    if n == 0:
        return start
    limit = len(file_lines) - n
    for i in range(max(0, start), limit + 1):
        ok = True
        for k in range(n):
            if not _eq(file_lines[i + k], old_lines[k]):
                ok = False
                break
        if ok:
            return i
    return -1


def _find_anchor(file_lines, anchor, start):
    """把 @@ 后面的锚点文字当成行内容定位（忽略行首空白）。"""
    if not anchor:
        return -1
    needle = anchor.strip()
    # 去掉可能带的 "def main():" 之外的装饰，只按包含匹配
    for i in range(max(0, start), len(file_lines)):
        if needle and needle in file_lines[i].strip():
            return i
    return -1


def _apply_hunks(path, text, hunks):
    file_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    # split 会留一个末尾空串，先记下是否以换行结尾，算完再拼回去
    trailing_nl = True
    if file_lines and file_lines[-1] == "":
        file_lines.pop()
    else:
        trailing_nl = False
    cursor = 0
    for hi, h in enumerate(hunks, 1):
        old_lines = [v for op, v in h["lines"] if op in (" ", "-")]
        new_lines = [v for op, v in h["lines"] if op in (" ", "+")]
        if not old_lines:
            raise PatchError("%s 第 %d 块没有上下文/删除行可定位" % (path, hi))
        pos = _find_block(file_lines, old_lines, cursor)
        if pos < 0 and h.get("anchor"):
            a = _find_anchor(file_lines, h["anchor"], cursor)
            if a >= 0:
                pos = _find_block(file_lines, old_lines, a)
        if pos < 0 and cursor > 0:
            # 允许 hunk 顺序不严格按文件顺序
            pos = _find_block(file_lines, old_lines, 0)
        if pos < 0:
            raise PatchError("%s 第 %d 块的上下文没有匹配到（文件可能已被改过）"
                             % (path, hi))
        file_lines[pos:pos + len(old_lines)] = new_lines
        cursor = pos + len(new_lines)
    out = "\n".join(file_lines)
    if trailing_nl or not out:
        out += "\n"
    return out


def _resolve(path, root_dir):
    p = str(path or "").strip().strip('"')
    if not os.path.isabs(p):
        p = os.path.join(root_dir or os.getcwd(), p)
    return os.path.normpath(p)


def apply_patch_text(text, root_dir=None):
    """应用一份补丁。

    @returns (ok: bool, message: str, changed: [路径...])
    """
    root_dir = root_dir or os.getcwd()
    try:
        ops = parse_patch(text)
    except PatchError as e:
        return False, "补丁错误：%s" % e, []

    # 1) 读入原始内容，全部校验通过再写盘（原子性）
    state = {}          # abs_path -> str or None（None 表示不存在）
    order = []
    status = {}         # abs_path -> A/M/D
    try:
        for op in ops:
            p = _resolve(op["path"], root_dir)
            if op["op"] == "add":
                if os.path.isdir(p):
                    raise PatchError("Add File 目标是一个目录：%s" % p)
                if p not in state:
                    state[p] = None
                    order.append(p)
                state[p] = op["content"]
                status[p] = "A"
            elif op["op"] == "update":
                if p not in state:
                    if not os.path.isfile(p):
                        raise PatchError("要修改的文件不存在：%s" % p)
                    with open(p, "r", encoding="utf-8", errors="replace", newline="") as f:
                        state[p] = f.read()
                    order.append(p)
                if state[p] is None:
                    raise PatchError("Add 之后不能马上 Update：%s" % p)
                new_text = _apply_hunks(os.path.relpath(p, root_dir), state[p], op["hunks"])
                target = _resolve(op["move_to"], root_dir) if op.get("move_to") else p
                if target != p:
                    state[target] = new_text
                    if target not in order:
                        order.append(target)
                    state[p] = None
                    status[p] = "D"          # 写完新文件后删掉旧路径
                    status[target] = "M"
                else:
                    state[p] = new_text
                    status[p] = "M"
            elif op["op"] == "delete":
                if not os.path.isfile(p):
                    raise PatchError("要删除的文件不存在：%s" % p)
                if p not in state:
                    order.append(p)
                state[p] = None
                status[p] = "D"
    except PatchError as e:
        return False, "补丁未应用：%s" % e, []

    # 2) 落盘
    changed = []
    try:
        for p in order:
            st = status.get(p)
            if st is None:
                continue
            if st == "D":
                if os.path.isfile(p):
                    os.remove(p)
            else:
                d = os.path.dirname(p)
                if d:
                    os.makedirs(d, exist_ok=True)
                with open(p, "w", encoding="utf-8", newline="\n") as f:
                    f.write(state[p] or "")
            changed.append((st, p))
    except OSError as e:
        return False, "写入失败：%s" % e, [p for _, p in changed]

    lines = ["Success. 已更新 %d 个文件：" % len(changed)]
    for st, p in changed:
        try:
            shown = os.path.relpath(p, root_dir)
        except Exception:
            shown = p
        lines.append("%s %s" % (st, shown))
    return True, "\n".join(lines), [p for _, p in changed]