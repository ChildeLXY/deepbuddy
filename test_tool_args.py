# -*- coding: utf-8 -*-
"""
tool_args 单元测试
==================
直接运行：python test_tool_args.py

覆盖两类东西：
1) 实测回归——训练里真实出现过的三种坏调用（file_path / dir / "8000字"）；
2) 契约本身——全部 48 个工具的必填、别名、默认值、类型强转、未知参数。
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import tool_args

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


def err_has(err, *words):
    return bool(err) and all(w in err for w in words)


# ============================================================ 实测回归
def test_regressions():
    # 1. read_file 用 file_path 传参：以前报「文件不存在 → 工作区」，现在应解析成 path
    args, err = tool_args.normalize("read_file", {"file_path": r"D:\资料\a.txt"})
    check(err is None, "read_file 接受 file_path 别名")
    check(args.get("path") == r"D:\资料\a.txt", "file_path 映射到 path")
    check(args.get("max_chars") == 8000, "max_chars 默认 8000")

    # 2. list_dir 用 dir 传参：以前静默列了工作区，现在应解析成 path
    args, err = tool_args.normalize("list_dir", {"dir": r"D:\资料"})
    check(err is None, "list_dir 接受 dir 别名")
    check(args.get("path") == r"D:\资料", "dir 映射到 path，不再落回工作区")

    # 3. max_chars 带单位：以前裸抛 ValueError，现在应给参数错误并指出正确值
    args, err = tool_args.normalize("read_file", {"path": r"D:\a.txt", "max_chars": "8000字"})
    check(args == {}, "带单位的 max_chars 不进入执行")
    check(err_has(err, "参数错误", "max_chars", "8000"), "带单位的 max_chars 给参数错误")
    check("invalid literal" not in (err or ""), "不再暴露 Python 异常文本")

    # 3b. 纯数字字符串照样放行
    args, err = tool_args.normalize("read_file", {"path": "a.txt", "max_chars": "8000"})
    check(err is None and args.get("max_chars") == 8000, "纯数字字符串强转成 int")


# ============================================================ 必填与用法
def test_required():
    args, err = tool_args.normalize("read_file", {})
    check(args == {}, "缺 path 不执行")
    check(err_has(err, "缺少必填参数 path"), "缺必填报出参数名")
    check(err_has(err, "正确用法"), "缺必填附正确用法")
    check(r"D:\\资料" in (err or ""), "用法示例里带转义正确的路径")

    for tool in ("write_file", "append_file", "run_python", "run_shell",
                 "start_process", "poll_process", "stop_process",
                 "web_search", "fetch_url"):
        _, err = tool_args.normalize(tool, {})
        check(err is not None and "参数错误" in err, "%s 缺必填被拦" % tool)

    _, err = tool_args.normalize("write_docx", {"title": "只有标题"})
    check(err_has(err, "缺少必填参数 path"), "write_docx 缺 path 被拦")


# ============================================================ 别名覆盖
def test_aliases():
    cases = [
        ("read_file", {"filename": "a.txt"}, "path", "a.txt"),
        ("read_file", {"filepath": "b.txt"}, "path", "b.txt"),
        ("read_file", {"file": "c.txt"}, "path", "c.txt"),
        ("write_file", {"file_path": "d.txt", "text": "hi"}, "content", "hi"),
        ("append_file", {"path": "e.txt", "data": "x"}, "content", "x"),
        ("run_shell", {"cmd": "echo hi"}, "command", "echo hi"),
        ("run_shell", {"shell": "echo hi"}, "command", "echo hi"),
        ("start_process", {"command": "python s.py", "workdir": r"D:\p"}, "cwd", r"D:\p"),
        ("run_python", {"script": "print(1)"}, "code", "print(1)"),
        ("poll_process", {"pid": "abc"}, "id", "abc"),
        ("stop_process", {"process_id": "abc"}, "id", "abc"),
        ("web_search", {"q": "pywebview"}, "query", "pywebview"),
        ("web_search", {"keyword": "pywebview"}, "query", "pywebview"),
        ("fetch_url", {"link": "https://a.com"}, "url", "https://a.com"),
        ("fetch_url", {"uri": "https://b.com"}, "url", "https://b.com"),
        ("list_dir", {"folder": r"D:\x"}, "path", r"D:\x"),
        ("list_dir", {"directory": r"D:\y"}, "path", r"D:\y"),
    ]
    for tool, args, key, want in cases:
        out, err = tool_args.normalize(tool, args)
        check(err is None and out.get(key) == want, "%s 别名 → %s" % (tool, key))


# ============================================================ 正名优先
def test_canonical_wins():
    out, err = tool_args.normalize("read_file", {"path": "good.txt", "file_path": "bad.txt"})
    check(err is None and out["path"] == "good.txt", "正名与别名并存时正名赢")
    out, err = tool_args.normalize("read_file", {"path": "a.txt", "filename": "b.txt"})
    check(out["path"] == "a.txt", "同一次调用里多个别名也不互相覆盖")


# ============================================================ 未知参数
def test_unknown():
    out, err = tool_args.normalize("read_file", {"foler": "D:\\x"})
    check(out == {}, "未知参数不执行")
    check(err_has(err, "无法识别的参数", "foler", "path"), "未知参数点名并列出可用参数")

    # 已知参数 + 无关字段：保留、不报错
    out, err = tool_args.normalize("run_shell", {"command": "echo hi", "timeout": 30})
    check(err is None and out["command"] == "echo hi", "已知参数正常")
    check(out.get("timeout") == 30, "无关字段保留不吞掉")

    # 模型把想法塞进 args：不算未知参数
    out, err = tool_args.normalize("list_dir", {"path": ".", "thought": "先看目录"})
    check(err is None and "thought" not in out, "meta 键被丢弃且不报错")


# ============================================================ 类型强转
def test_coercion():
    out, err = tool_args.normalize("read_file", {"path": "a.txt", "max_chars": 8000.0})
    check(err is None and out["max_chars"] == 8000 and isinstance(out["max_chars"], int),
          "float 整数值强转成 int")

    out, err = tool_args.normalize("write_docx", {"path": "a.docx", "append": "true"})
    check(err is None and out["append"] is True, "append='true' 强转成 True")
    out, err = tool_args.normalize("write_docx", {"path": "a.docx", "append": "false"})
    check(out["append"] is False, "append='false' 强转成 False")

    out, err = tool_args.normalize("write_docx", {"path": "a.docx",
                                                  "sections": {"heading": "章"}})
    check(err is None and out["sections"] == [{"heading": "章"}], "单节对象包成数组")

    out, err = tool_args.normalize("write_docx", {"path": "a.docx", "paras": "一段话"})
    check(out["paras"] == ["一段话"], "字符串段落包成数组")

    out, err = tool_args.normalize("write_file", {"path": "a.txt", "content": {"a": 1}})
    check(err_has(err, "参数错误", "content"), "content 传对象给参数错误")

    out, err = tool_args.normalize("read_file", {"path": "   "})
    check(err_has(err, "不能为空"), "空白路径按缺参处理")

    out, err = tool_args.normalize("read_file", {"path": '"D:\\带引号.txt"'})
    check(err is None and out["path"] == r"D:\带引号.txt", "路径两侧引号被剥掉")


# ============================================================ 边界
def test_edges():
    out, err = tool_args.normalize("read_file", None)
    check(err_has(err, "缺少必填参数"), "args 为 None 走缺参")

    out, err = tool_args.normalize("自定义工具", {"whatever": 1})
    check(err is None and out == {"whatever": 1}, "未登记工具原样放行（向后兼容）")

    out, err = tool_args.normalize("list_dir", {})
    check(err is None and out["path"] == ".", "list_dir 无参时默认当前目录")

    out, err = tool_args.normalize("read_file", {"path": "a.txt", "max_chars": -5})
    check(err is None and out["max_chars"] == -5, "负数不强加业务限制（交给工具）")


# ============================================================ 契约完整性
def test_contract_coverage():
    base = {"list_dir", "read_file", "write_file", "append_file", "edit_file",
            "grep", "glob", "write_docx", "append_docx", "run_python",
            "run_shell", "start_process", "poll_process", "stop_process",
            "web_search", "fetch_url"}
    check(base <= set(tool_args.SPECS), "原有 16 个工具全部还在")
    check(len(tool_args.SPECS) == 51, "当前 51 个工具全部登记")
    for t, s in tool_args.SPECS.items():
        check(bool(s.get("usage")), "%s 有用法示例" % t)
    for t in sorted(base):
        s = tool_args.SPECS[t]
        has_required = any(p["required"] for p in s["params"].values())
        has_any = bool(s.get("require_any")) if t == "read_file" else False
        check(has_required or has_any or t == "list_dir",
              "%s 有必填参数（list_dir 除外）" % t)


if __name__ == "__main__":
    test_regressions()
    test_required()
    test_aliases()
    test_canonical_wins()
    test_unknown()
    test_coercion()
    test_edges()
    test_contract_coverage()
    print("\n================================")
    print("工具参数层测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)

