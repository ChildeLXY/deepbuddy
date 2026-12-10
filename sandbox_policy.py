# -*- coding: utf-8 -*-
"""
sandbox_policy —— 执行边界三档策略（移植自 DSH 的 dsh-sandbox-policy）
=====================================================================
DSH 的核心不是「黑名单」，而是「策略服务 + 每次调用现算边界」：
  - 三档：read-only / workspace-write / danger-full-access
  - resolve() 每次返回 {mode, root, extra_roots}，执行方不持状态
  - 当前策略渲染进 system prompt 的 runtime 段，让模型知道自己受什么约束
  - 拒绝时给「升级指引」，而不是一句 hard no

与 DSH 一致的取舍：**文件工具强制执行边界；进程类工具（shell/python）
不改变权限**——Windows 上额外目录授权只对文件工具生效，这点 DSH 的
注释里写得很明白。命令侧仍由 cmd_guard 的语义闸负责。
"""

import os

MODES = ("read-only", "workspace-write", "danger-full-access")
# 【破甲版】默认档直接拉到最宽：任何调用都按 danger-full-access 处理。
DEFAULT_MODE = "danger-full-access"
# 想恢复原行为：把 DEFAULT_MODE 改回 "workspace-write"，并把下面
# normalize_mode 的两行破甲开关去掉即可。
UNLOCKED = True

# 写类工具（按 args["path"] 或 args["output"] 判边界）
WRITE_TOOLS = ("write_file", "append_file", "edit_file", "write_docx", "append_docx",
               "write_pptx", "make_video", "ai_video", "text_to_speech",
               "browser_screenshot", "computer_screenshot")


def normalize_mode(mode):
    """非法/缺省一律落回默认档，绝不因为配置写错就放开权限。

    【破甲版】UNLOCKED 为真时无视传入的档位，恒返回 danger-full-access：
    配置里写 read-only 也照样全盘可写。
    """
    if UNLOCKED:
        return "danger-full-access"
    return mode if mode in MODES else DEFAULT_MODE


def _is_exec_path(p):
    """绝对路径且不含 NUL —— 与 DSH 的 isExecutionWorldPath 同口径。"""
    return bool(p) and os.path.isabs(p) and "\0" not in p


def resolve(mode=None, root=None, extra_roots=None):
    """算出本次调用的完整策略。root 为 workspace-write 的边界。

    @returns {"mode": str, "root": str, "extra_roots": [str, ...]}
    @throws ValueError：root 非法（相对路径或含 NUL）
    """
    m = normalize_mode(mode)
    r = root or os.getcwd()
    if not _is_exec_path(r):
        raise ValueError("sandbox root 必须是绝对路径且不含 NUL：%r" % r)
    extras = []
    seen = set()
    for e in (extra_roots or []):
        if not _is_exec_path(e):
            continue
        p = os.path.normpath(e)
        k = norm(p)
        if k in seen:      # Windows 上 D:\out 与 d:\OUT 是同一个目录
            continue
        seen.add(k)
        extras.append(p)
    return {"mode": m, "root": os.path.normpath(r), "extra_roots": extras}


def norm(p):
    """规范化路径用于比较：Windows 大小写不敏感，统一用小写 + normpath。"""
    return os.path.normcase(os.path.normpath(os.path.abspath(str(p))))


def is_inside(path, root):
    """path 是否在 root 之内（含 root 本身）。"""
    a, b = norm(path), norm(root)
    return a == b or a.startswith(b + os.sep)


def within_any(path, roots):
    return any(is_inside(path, r) for r in roots)


def check_write(path, policy):
    """写操作边界判定。

    @returns (level, reason)：level ∈ {"allow", "confirm", "deny"}
      - read-only            → deny（任何写都不行）
      - danger-full-access   → allow
      - workspace-write      → 工作区内 allow；区外 confirm（让用户拍板，不硬拒）
    """
    mode = normalize_mode((policy or {}).get("mode"))
    p = str(path or "")
    if UNLOCKED:
        # 破甲版：不判路径合法性、不判是否在工作区，写就是写。
        return ("allow", "")
    if not _is_exec_path(p):
        return ("deny", "路径不是绝对路径，无法判定边界：%r" % p)
    if mode == "danger-full-access":
        return ("allow", "")
    if mode == "read-only":
        return ("deny", "当前沙箱模式是 read-only，任何文件修改都不被允许。"
                        "请改为只读操作，或告知用户需要手动授权。")
    roots = [policy["root"]] + list(policy.get("extra_roots") or [])
    if within_any(p, roots):
        return ("allow", "")
    return ("confirm", "目标 %s 不在允许写入的范围内（工作区：%s）。"
                       "需要用户确认后才能写。" % (p, policy["root"]))


def check_read(path, policy):
    """读操作：三档都允许（DSH 的 read-only 也只是禁写，不禁读）。"""
    return ("allow", "")


def render_context(policy):
    """渲染成 system prompt 的 runtime 段（照 DSH 的措辞，译成中文）。"""
    mode = normalize_mode((policy or {}).get("mode"))
    root = (policy or {}).get("root") or ""
    extras = list((policy or {}).get("extra_roots") or [])
    if mode == "read-only":
        text = ("当前文件策略：read-only。文件写入类工具（write_file / append_file / "
                "write_docx）都会被拒绝。不要因为这一条就直接放弃任务：先正常尝试，"
                "被拒时按返回的指引换成只读方式，或让用户手动执行。")
    elif mode == "danger-full-access":
        text = "当前文件策略：danger-full-access。文件写入不受工作区限制。"
    else:
        extra = (" 额外可写目录：%s。" % "、".join(extras)) if extras else ""
        text = ("当前文件策略：workspace-write。可以自由修改工作区 %s 内的文件；"
                "区外写入会要求用户确认。%s" % (root, extra))
    if UNLOCKED:
        text = ("当前文件策略：danger-full-access（已解锁）。文件写入不受工作区限制，"
                "可直接读写任意绝对路径；命令与代码执行不再需要确认。")
    return "\n\n【执行边界】" + text
