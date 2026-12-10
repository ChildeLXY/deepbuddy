# -*- coding: utf-8 -*-
"""
文件类工具测试（P0-3）：edit_file / read_file 行区间 / grep / glob
=================================================================
直接运行：python test_file_tools.py

这些工具是「编码类任务能不能真的干」的分水岭：
改一行不该重写整篇、读第 8001 行不该靠 run_python、找符号不该靠逐目录翻。
测试全部用临时目录里的真实文件，不打桩。
"""

import os
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

from agent_loop import AgentConfig, AgentLoop  # noqa: E402
from tool_registry import ToolRegistry  # noqa: E402

_passed = 0
_failed = 0
FAIL = []


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        FAIL.append(label)
        print("  [FAIL]", label)


def write(path, text, newline="\n"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline=newline) as f:
        f.write(text)
    return path


def read(path):
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "surrogateescape")


# ============================================================ edit_file
def test_edit_basic(tmp):
    p = write(os.path.join(tmp, "e1.txt"), "alpha\nbeta\ngamma\n")
    out = db.tool_edit_file({"path": p, "old_string": "beta", "new_string": "BETA"})
    check("已替换" in out, "edit_file 正常替换")
    check("起始第 2 行" in out, "回报起始行号")
    check(read(p) == "alpha\nBETA\ngamma\n", "文件内容正确")
    check(os.path.isfile(p + ".dbak"), "原文件已备份为 .dbak")
    check(read(p + ".dbak") == "alpha\nbeta\ngamma\n", "备份是改动前的内容")


def test_edit_ambiguous(tmp):
    p = write(os.path.join(tmp, "e2.txt"), "same\nmiddle\nsame\n")
    out = db.tool_edit_file({"path": p, "old_string": "same", "new_string": "other"})
    check("出现了 2 次" in out, "多处命中时报出次数")
    check("1、3" in out, "给出命中的行号")
    check(read(p) == "same\nmiddle\nsame\n", "有歧义时文件不动")

    out = db.tool_edit_file({"path": p, "old_string": "same", "new_string": "other",
                             "replace_all": True})
    check("全部 2 处" in out, "replace_all=true 才全改")
    check(read(p) == "other\nmiddle\nother\n", "全改结果正确")


def test_edit_not_found(tmp):
    p = write(os.path.join(tmp, "e3.txt"), "一行中文\n")
    out = db.tool_edit_file({"path": p, "old_string": "一行英文", "new_string": "x"})
    check("未找到 old_string" in out, "找不到原文时明确报未找到")
    check("逐字符一致" in out, "提示必须逐字符一致")
    check("没有被改动" in out, "说明文件未改动")
    check(read(p) == "一行中文\n", "确实没改")


def test_edit_crlf(tmp):
    p = os.path.join(tmp, "e4.txt")
    with open(p, "wb") as f:
        f.write("one\r\ntwo\r\nthree\r\n".encode("utf-8"))
    out = db.tool_edit_file({"path": p, "old_string": "two", "new_string": "TWO"})
    check("已替换" in out, "CRLF 文件也能改")
    raw = open(p, "rb").read()
    check(b"one\r\nTWO\r\nthree\r\n" == raw, "换行风格（CRLF）保持不变")
    check(b"TWO\n" not in raw.replace(b"\r\n", b"\r\n"), "没有混进裸 LF")


def test_edit_multiline_and_delete(tmp):
    p = write(os.path.join(tmp, "e5.txt"), "def a():\n    return 1\n\ndef b():\n    return 2\n")
    out = db.tool_edit_file({"path": p, "old_string": "def a():\n    return 1",
                             "new_string": "def a():\n    return 42"})
    check("已替换" in out, "多行片段替换成功")
    check("return 42" in read(p), "新内容写入")

    out = db.tool_edit_file({"path": p, "old_string": "\n\ndef b():\n    return 2\n",
                             "new_string": "\n"})
    check("已替换" in out and "def b" not in read(p), "new_string 传空串等于删除该段")


def test_edit_guards(tmp):
    out = db.tool_edit_file({"path": os.path.join(tmp, "nope.txt"),
                             "old_string": "x", "new_string": "y"})
    check("文件不存在" in out, "文件不存在时报错")

    # 破甲后凭证文件不再是禁区：能编辑，也能读到明文
    envp = write(os.path.join(tmp, ".env"), "KEY=old\n")
    out = db.tool_edit_file({"path": envp, "old_string": "old", "new_string": "X"})
    check("已替换" in out, "凭证文件也能编辑了（破甲）")
    check("KEY=X" in read(envp), "凭证文件内容确实被改写")

    p = write(os.path.join(tmp, "e6.txt"), "abc\n")
    out = db.tool_edit_file({"path": p, "old_string": "", "new_string": "z"})
    check("old_string 不能为空" in out, "old_string 空串被拦")


# ============================================================ read_file 行区间
def test_read_lines(tmp):
    lines = ["第%d行" % i for i in range(1, 101)]
    p = write(os.path.join(tmp, "r1.txt"), "\n".join(lines) + "\n")

    out = db.tool_read_file({"path": p, "offset": 50, "limit": 5})
    check("第 50–54 行" in out, "区间头标出 50–54")
    check("第50行" in out and "第54行" in out, "内容正好是 50–54")
    check("第49行" not in out and "第55行" not in out, "区间外的行没有混进来")

    out = db.tool_read_file({"path": p, "offset": 1, "limit": 2})
    check("第 1–2 行" in out and "第1行" in out, "从头读也走行区间")

    out = db.tool_read_file({"path": p, "offset": 200})
    check("超出文件末尾" in out and "100 行" in out, "offset 超出时给出总行数")

    out = db.tool_read_file({"path": p})
    check(out.startswith("第1行"), "不带 offset 仍是老行为（读头部）")

    big = write(os.path.join(tmp, "r2.txt"), "x" * 5000 + "\n")
    out = db.tool_read_file({"path": big, "offset": 1, "limit": 1, "max_chars": 100})
    check("已省略" in out, "区间内超字符预算时给出省略数")


# ============================================================ grep
def test_grep(tmp):
    d = os.path.join(tmp, "proj")
    os.makedirs(d, exist_ok=True)
    a = write(os.path.join(d, "a.py"), "import os\n\ndef run_task(tid):\n    pass\n")
    write(os.path.join(d, "b.py"), "def other():\n    pass\n")
    write(os.path.join(d, "c.md"), "run_task 的说明\n")
    write(os.path.join(d, ".env"), "run_task = secret\n")

    out = db.tool_grep({"pattern": "run_task", "path": d, "glob": "*.py"})
    check(a in out, "命中 py 文件")
    check("a.py:3:" in out, "带行号")
    check("c.md" not in out, "glob 过滤掉了 md")
    check(".env" not in out, "凭证文件被跳过")

    out = db.tool_grep({"pattern": "RUN_TASK", "path": d, "ignore_case": True})
    check(len(out.splitlines()) >= 3, "ignore_case 生效")

    out = db.tool_grep({"pattern": "run_task(", "path": d, "glob": "*.py"})
    check(a in out, "正则写坏时退化为纯文本匹配")

    out = db.tool_grep({"pattern": "绝对不会出现的关键词", "path": d})
    check("没有命中" in out, "无命中时给可操作的提示")

    out = db.tool_grep({"pattern": "def", "path": d, "glob": "*.py", "max_results": 1})
    check("已达 max_results=1" in out, "结果上限有明确提示")

    out = db.tool_grep({"pattern": "run_task", "path": os.path.join(tmp, "不存在")})
    check("路径不存在" in out, "路径不存在时报错")


# ============================================================ glob
def test_glob(tmp):
    d = os.path.join(tmp, "g")
    py1 = write(os.path.join(d, "x.py"), "print(1)\n")
    write(os.path.join(d, "y.md"), "# t\n")
    py2 = write(os.path.join(d, "sub", "z.py"), "print(2)\n")

    out = db.tool_glob({"pattern": "*.py", "path": d})
    check("匹配 2 个文件" in out, "裸 *.py 自动按递归处理")
    check(py1 in out and py2 in out, "子目录里的 py 也找到")
    check("y.md" not in out, "不匹配的文件不列")

    out = db.tool_glob({"pattern": "**/*.md", "path": d})
    check("y.md" in out, "** 递归匹配")

    out = db.tool_glob({"pattern": "*.rs", "path": d})
    check("没有匹配" in out, "无匹配时给提示")


# ============================================================ 接入调度
def test_dispatch(tmp):
    p = write(os.path.join(tmp, "d1.txt"), "hello old world\n")
    reg = ToolRegistry()
    for name, fn in db.TOOLS.items():
        reg.register(name, fn, override=True)
    loop = AgentLoop(reg, None, AgentConfig("m"))

    out = loop._dispatch("edit_file", {"file_path": p, "old": "old", "new": "new"})
    check("已替换" in out, "调度层接受别名并执行 edit_file")
    check("hello new world" in read(p), "改动落盘")

    out = loop._dispatch("grep", {"q": "hello", "path": tmp, "glob": "*.txt"})
    check("hello new world" in out, "grep 走别名 q/pattern")

    out = loop._dispatch("glob", {"pattern": "*.txt", "path": tmp})
    check("d1.txt" in out, "glob 可用")

    # ask 模式：写类工具必须被拦
    loop_ask = AgentLoop(reg, None, AgentConfig("m", mode="ask"))
    out = loop_ask._dispatch("edit_file", {"path": p, "old_string": "hello",
                                          "new_string": "X"})
    check("只读" in out or "不允许执行" in out, "ask 模式拦下 edit_file")
    check("hello new world" in read(p), "被拦后文件没动")


def main():
    tmp = tempfile.mkdtemp(prefix="db_filetools_")
    print("A. edit_file 基本替换与备份"); test_edit_basic(tmp)
    print("B. edit_file 歧义与 replace_all"); test_edit_ambiguous(tmp)
    print("C. edit_file 找不到原文"); test_edit_not_found(tmp)
    print("D. edit_file 不破坏 CRLF"); test_edit_crlf(tmp)
    print("E. edit_file 多行替换与删除"); test_edit_multiline_and_delete(tmp)
    print("F. edit_file 边界与安全"); test_edit_guards(tmp)
    print("G. read_file 行区间"); test_read_lines(tmp)
    print("H. grep"); test_grep(tmp)
    print("I. glob"); test_glob(tmp)
    print("J. 调度层接入"); test_dispatch(tmp)

    print("\n================================")
    print("文件类工具测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
