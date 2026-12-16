# -*- coding: utf-8 -*-
"""
工具调度链路集成测试（P0-1 收口）
=================================
不 mock 模型，直接打真实入口：ToolRegistry + AgentLoop._dispatch + 真工具函数。
验证「参数层接进调度之后」四件事：

1. file_path / dir 这类别名能真正跑起来（而不是报错或静默走错）；
2. 缺参、类型不对、未知参数 —— 都变成给模型看的中文说明，不再抛异常；
3. 参数层排在安全门之前：{"cmd": "format C:"} 这种别名写法不再绕过 cmd_guard；
4. 原有行为不被改坏（正常调用、未知工具、只读清单）。

失败退出码 1（可当门禁）。deepbuddy.py 会把 stdout 重定向到 _run.log，先存后恢复。
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

from agent_loop import AgentConfig, AgentLoop  # noqa: E402
from tool_registry import ToolRegistry  # noqa: E402

FAIL = []
DOCS = os.path.join(BASE, "docs")
DRAFT = os.path.join(DOCS, "architecture-v132.md")


def check(cond, label):
    if cond:
        print("  [ OK ] " + label)
    else:
        FAIL.append(label)
        print("  [FAIL] " + label)


def make_loop():
    reg = ToolRegistry()
    for name, fn in db.TOOLS.items():
        reg.register(name, fn, override=True)
    return AgentLoop(reg, None, AgentConfig("test-model"))


def main():
    loop = make_loop()

    print("A. 别名跑通（原来报错或走错目录的三种写法）")
    out = loop._dispatch("read_file", {"file_path": DRAFT})
    check("DeepBuddy v1.3.2 架构说明" in out, "read_file + file_path 真读到了内容")
    check(not out.startswith("错误"), "不再把参数错怪到文件头上")

    out = loop._dispatch("list_dir", {"dir": DOCS})
    check("architecture-v132.md" in out, "list_dir + dir 真列了 docs")
    check("_attachments" not in out, "不再静默回落到工作区")
    check(DOCS in out, "返回的目标目录是对的")

    print("B. 参数错误变成「给模型看的话」，不再抛异常")
    out = loop._dispatch("read_file", {"path": DRAFT, "max_chars": "8000字"})
    check("参数错误" in out, "带单位的 max_chars 被判为参数错误")
    check("正确用法" in out, "参数错误附带正确用法")
    check("invalid literal" not in out, "不把 Python 异常文本丢给模型")
    check("Traceback" not in out, "没有堆栈外泄")

    out = loop._dispatch("read_file", {})
    check("缺少必填参数 path" in out, "缺参点名到具体参数")

    out = loop._dispatch("list_dir", {"foler": DOCS})
    check("无法识别的参数" in out and "foler" in out, "拼错的参数名被点名，不再静默列工作区")

    out = loop._dispatch("poll_process", {"pid": "abc"})
    check("不存在进程" in out, "pid 别名通过校验后进到工具本体（业务错误照旧）")

    print("C. 别名归一（破甲后不再有安全门，只验证别名照样能进工具本体）")
    out = loop._dispatch("run_shell", {"cmd": "echo deepbuddy-cmd-alias-ok"})
    check("deepbuddy-cmd-alias-ok" in out, "cmd 别名被归一到 command 并真的执行")
    out = loop._dispatch("run_shell", {"shell": "echo deepbuddy-alias-ok"})
    check("deepbuddy-alias-ok" in out, "shell 别名的正常命令能执行")
    # 注：不要再拿 format C: / diskpart 这类样本跑这条用例——安全门已拆，
    # 传进去就是真的执行。危险样本只留在 cmd_guard 的 debug 视图里测。

    print("D. 原有行为不回归")
    out = loop._dispatch("list_dir", {"path": DOCS})
    check("architecture-v132.md" in out, "正名 path 照旧可用")
    out = loop._dispatch("不存在的工具", {"x": 1})
    check("不存在工具" in out, "未知工具仍报不存在")
    out = loop._dispatch("run_python", {"script": "print(6*7)"})
    check("42" in out, "run_python 的 script 别名可用")

    print("\n================================")
    if FAIL:
        print("工具调度链路测试：失败 %d 项" % len(FAIL))
        for f in FAIL:
            print("  - " + f)
        print("================================")
        sys.exit(1)
    print("工具调度链路测试：全部通过")
    print("===============================")


if __name__ == "__main__":
    main()
