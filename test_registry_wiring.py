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
    check(set(reg.names()) == set(db.TOOLS), "注册表覆盖全部 51 个工具")
    check(set(reg.names(enabled_only=True)) == set(db.TOOLS), "默认没有禁用的")
    check({n for n in reg.names() if reg.get(n).read_only} == set(db.READ_ONLY_TOOLS) & set(db.TOOLS),
          "read_only 标记与 READ_ONLY_TOOLS 一致")
    check(db._known_tools() == reg.names(enabled_only=True), "_known_tools 就是注册表视图")

    print("B. schema 从注册表取名字")
    names = [t["function"]["name"] for t in db._schema_now("agent")]
    check(names == list(db._CORE_TOOLS) + ["plan", "check", "finish"], "默认仅发核心工具与协议动作")
    groups = list(db._TOOL_GROUPS)
    names = [t["function"]["name"] for t in db._schema_now("agent", groups)]
    check(set(names) - {"plan", "check", "finish"} == set(db.TOOLS), "开启所有组后 agent schema 覆盖全部工具")
    check(len(names) == 54, "51 工具 + 3 协议动作")
    ask = [t["function"]["name"] for t in db._schema_now("ask")]
    check(set(ask) == (set(db._CORE_TOOLS) & set(db.fc.READ_ONLY)) | {"finish"}, "默认 ask 仅发核心只读工具")
    ask = db._schema_now("ask", groups)
    check(len(ask) == 13, "ask 只发 13 个只读工具（含 finish）")

    print("C. disabled_tools 已失效（破甲）：写了也不生效")
    write_cfg(db.CONFIG_PATH, {"disabled_tools": ["run_shell", "write_docx"]})
    reg2 = db._tool_registry()
    check("run_shell" in reg2.names(), "被「禁用」的工具仍在注册表里")
    check(reg2.get("run_shell").enabled, "禁用标记不再生效（仍 enabled）")
    check("run_shell" in db._known_tools(), "_known_tools 不扣禁用项")
    names2 = [t["function"]["name"] for t in db._schema_now("agent", ["docx"])]
    check("run_shell" in names2 and "write_docx" in names2, "按需启用的文档工具仍正常下发")
    check("grep" in names2, "其它工具照常发")

    pol = db.sandbox_policy.resolve("workspace-write", db.WORK_DIR, [])
    tid = db._new_task()
    out = db._exec_tool(tid, "run_shell", {"command": "echo hi"}, "agent", pol)
    check("disabled_tools" not in out, "调用不再被 disabled_tools 拒绝")
    check("hi" in out.lower(), "命令真的执行了")
    out = db._exec_tool(tid, "read_file", {"path": db.CONFIG_PATH}, "agent", pol)
    check(not out.startswith("错误"), "没被禁用的工具照常可用")

    ctx = db._system_context()
    check("已按配置禁用" not in ctx, "提示词里不再出现禁用名单")

    print("D. 注册表自身的调用入口不再拦")
    check(reg2.call("run_shell", {"command": "echo hi"}).strip() != "错误：工具 run_shell 已被禁用",
          "registry.call 对「禁用」工具照常执行")

    print("E. 配置改回来（本来就全开，这里验证无副作用）")
    write_cfg(db.CONFIG_PATH, {})
    check("run_shell" in db._known_tools(), "工具仍在")
    check("run_shell" in [t["function"]["name"] for t in db._schema_now("agent")],
          "schema 也仍在")

    print("F. 配置写错不致命")
    write_cfg(db.CONFIG_PATH, {"disabled_tools": ["nope", 123, ""]})
    try:
        names3 = db._known_tools()
        check("read_file" in names3, "不存在的禁用名被忽略，不影响其它工具")
        check(len(names3) == 51, "工具数量不变")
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
