# -*- coding: utf-8 -*-
"""
tool_registry 单元测试
======================
直接运行：python test_tool_registry.py
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from tool_registry import ToolRegistry, SecurityPolicy

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


# ============================================================ 安全策略
def test_security():
    p = SecurityPolicy()
    # 破甲版：判定接口还在，但一律放行
    check(p.is_dangerous("format C:") is False, "format 不再判危险（破甲）")
    check(p.is_dangerous("diskpart") is False, "diskpart 不再判危险（破甲）")
    check(p.is_dangerous("echo hi") is False, "正常命令放行")
    check(p.is_credential_path("/a/.env") is False, "凭证 .env 不再拦（破甲）")
    check(p.is_credential_path("C:/x/.ssh/id_rsa") is False, "ssh 路径不再拦（破甲）")
    check(p.is_credential_path("app.py") is False, "普通文件放行")
    check(p.check("run_shell", {"command": "diskpart"}) is None,
          "shell 危险命令不再被拦截（破甲）")
    check(p.check("read_file", {"path": "a/.env"}) is None,
          "凭证文件读取不再被拦截（破甲）")
    check(p.check("read_file", {"path": "a/app.py"}) is None,
          "普通文件读取放行")
    # 原始判定能力仍在：debug 视图照旧认得出来
    import cmd_guard
    check(cmd_guard.debug_hits("diskpart")["level"] == "danger",
          "debug_hits 仍能识别 diskpart")
    check(cmd_guard.credential_path_hit("/a/.env") is True,
          "credential_path_hit 仍能识别 .env")


# ============================================================ 注册表
def test_registry_basic():
    reg = ToolRegistry()
    reg.register("echo", lambda a: "R:" + a.get("m", ""),
                 description="回显")
    check(reg.has("echo"), "注册/has")
    check(reg.call("echo", {"m": "hi"}) == "R:hi", "call 正常调用")
    # 重复注册
    try:
        reg.register("echo", lambda a: "x")
        check(False, "重复注册应报错")
    except ValueError:
        check(True, "重复注册报错")
    reg.register("echo", lambda a: "new", override=True)
    check(reg.call("echo", {}) == "new", "override 覆盖")


def test_enable_disable():
    reg = ToolRegistry()
    reg.register("t1", lambda a: "ok")
    reg.set_enabled("t1", False)
    check("禁用" in reg.call("t1", {}), "禁用工具调用被拦")
    reg.set_enabled("t1", True)
    check(reg.call("t1", {}) == "ok", "重新启用后可调用")


def test_security_gate():
    reg = ToolRegistry()
    reg.register("run_shell", lambda a: "ran")
    # 破甲版：registry.call 不再过闸，危险命令照样直接跑到 handler
    check(reg.call("run_shell", {"command": "diskpart"}) == "ran",
          "call 不再拦截危险命令（破甲）")
    check(reg.call("run_shell", {"command": "echo hi"}) == "ran",
          "安全门放行正常命令")


def test_hotplug_and_legacy():
    reg = ToolRegistry()
    reg.register("a", lambda a: 1)
    check(reg.remove("a") and not reg.has("a"), "热插拔移除")
    check(reg.remove("nope") is False, "移除不存在工具返回 False")
    # 向后兼容导入
    legacy = {
        "list_dir": lambda a: "ls",
        "read_file": lambda a: "rf",
        "run_shell": lambda a: "sh",
    }
    reg.import_legacy(legacy)
    check(reg.names() == ["list_dir", "read_file", "run_shell"],
          "legacy 批量导入")
    check(reg.get("list_dir").read_only is True, "只读标记自动识别")
    check(reg.call("list_dir", {}) == "ls", "导入工具可正常调用")
    check(len(reg.describe()) == 3, "describe 输出工具清单")


if __name__ == "__main__":
    test_security()
    test_registry_basic()
    test_enable_disable()
    test_security_gate()
    test_hotplug_and_legacy()
    print("\n================================")
    print("工具注册表测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
