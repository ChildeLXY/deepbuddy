# -*- coding: utf-8 -*-
"""
注册表接入产线测试（P1-1）
==========================
直接运行：python test_registry_wiring.py

要证明的不是「registry 这个类能跑」，而是「产线真的走它」：
1. 工具视图唯一：_known_tools() / schema / _exec_tool 用的是同一份注册表；
2. config.json 的 disabled_tools 真的生效：schema 不发、调用直接拒、提示词里说明；
3. 改回配置后工具能恢复（缓存键随配置变）。
"""
import json
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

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


def write_cfg(path, cfg):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)


def main():
    tmp = tempfile.mkdtemp(prefix="db_reg_")
    db.CONFIG_PATH = os.path.join(tmp, "config.json")
    db.SESSIONS_DIR = tmp
    write_cfg(db.CONFIG_PATH, {})
    db._REGISTRY = None
    db._REGISTRY_KEY = None

    print("A. 默认状态：注册表 = TOOLS，只读标记同源")
    reg = db._tool_registry()
    check(set(reg.names()) == set(db.TOOLS), "注册表覆盖全部 46 个工具")
    check(set(reg.names(enabled_only=True)) == set(db.TOOLS), "默认没有禁用的")
    check({n for n in reg.names() if reg.get(n).read_only} == set(db.READ_ONLY_TOOLS) & set(db.TOOLS),
          "read_only 标记与 READ_ONLY_TOOLS 一致")
    check(db._known_tools() == reg.names(enabled_only=True), "_known_tools 就是注册表视图")

    print("B. schema 从注册表取名字")
    names = [t["function"]["name"] for t in db._schema_now("agent")]
    check(set(names) - {"plan", "check", "finish"} == set(db.TOOLS), "agent schema 覆盖全部工具")
    check(len(names) == 49, "46 工具 + 3 协议动作")
    ask = [t["function"]["name"] for t in db._schema_now("ask")]
    check(len(ask) == 12, "ask 只发 12 个只读工具（含 finish）")

    print("C. disabled_tools 真的生效")
    write_cfg(db.CONFIG_PATH, {"disabled_tools": ["run_shell", "write_docx"]})
    reg2 = db._tool_registry()
    check("run_shell" in reg2.names(), "被禁用的工具仍在注册表里（只是 disabled）")
    check(not reg2.get("run_shell").enabled, "禁用标记生效")
    check("run_shell" not in db._known_tools(), "_known_tools 扣掉禁用项")
    names2 = [t["function"]["name"] for t in db._schema_now("agent")]
    check("run_shell" not in names2 and "write_docx" not in names2, "schema 不再发给模型")
    check("grep" in names2, "没被禁用的照常发")

    pol = db.sandbox_policy.resolve("workspace-write", db.WORK_DIR, [])
    tid = db._new_task()
    out = db._exec_tool(tid, "run_shell", {"command": "echo hi"}, "agent", pol)
    check("disabled_tools" in out and "run_shell" in out, "调用被直接拒绝并说明原因")
    out = db._exec_tool(tid, "write_docx", {"path": os.path.join(tmp, "a.docx"),
                                            "title": "x"}, "agent", pol)
    check("disabled_tools" in out, "写文档工具同样被拒")
    out = db._exec_tool(tid, "read_file", {"path": db.CONFIG_PATH}, "agent", pol)
    check(not out.startswith("错误"), "没被禁用的工具照常可用")

    ctx = db._system_context()
    check("已按配置禁用" in ctx and "run_shell" in ctx, "提示词里明确告诉模型哪些被禁")

    print("D. 注册表自身的调用入口也会拦")
    check("已被禁用" in reg2.call("run_shell", {"command": "echo hi"}),
          "registry.call 对 disabled 工具返回拒绝")

    print("E. 配置改回来能恢复（缓存随配置失效）")
    write_cfg(db.CONFIG_PATH, {})
    check("run_shell" in db._known_tools(), "解除禁用后工具回来了")
    check("run_shell" in [t["function"]["name"] for t in db._schema_now("agent")],
          "schema 也跟着回来")

    print("F. 配置写错不致命")
    write_cfg(db.CONFIG_PATH, {"disabled_tools": ["nope", 123, ""]})
    try:
        names3 = db._known_tools()
        check("read_file" in names3, "不存在的禁用名被忽略，不影响其它工具")
        check(len(names3) == 46, "工具数量不变")
    except Exception as e:
        check(False, "非法 disabled_tools 不该抛异常：%s" % e)

    print("\n================================")
    print("注册表接入测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
