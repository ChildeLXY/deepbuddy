# -*- coding: utf-8 -*-
"""
cli_agents 单元测试
===================
直接运行：python test_cli_agents.py
系统未装真实 CLI，故用 python 作为 mock 可执行文件，真实走 subprocess 链路，
验证参数构造、能力探测、未安装降级、text/JSON 输出、超时、非零退出。
"""

import os
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from cli_agents import (AgentAdapter, AgentRegistry, AgentRunner,
                        AgentResultError, BUILTIN_ADAPTERS)

PY = r"D:\本地部署大肥鱼环境\venv312\Scripts\python.exe"
_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


def expect_error(fn, etype, label):
    try:
        fn()
        check(False, label + "（应抛 %s）" % etype.__name__)
    except etype:
        check(True, label)
    except Exception as e:
        check(False, label + "（类型不对 %r）" % e)


# ---- mock CLI 参数构造（用 python -c 真实执行）----
def mock_text_args(prompt, json_mode):
    return ["-c", "import sys; print('MOCK '+sys.argv[1])", prompt]


def mock_json_args(prompt, json_mode):
    return ["-c",
            "import json,sys; print(json.dumps({'result':'JSON '+sys.argv[1]}))",
            prompt]


def mock_sleep_args(prompt, json_mode):
    return ["-c", "import time; time.sleep(5); print('done')"]


def mock_fail_args(prompt, json_mode):
    return ["-c", "import sys; print('err'); sys.exit(1)"]


def make_mock(id, fn, version_flag="--version"):
    return AgentAdapter(id, "Mock-" + id, "test", PY, "x", fn,
                        version_flag=version_flag)


# ============================================================ 适配器参数
def test_adapter_args():
    expect = {
        "claude": ["-p", "hi", "--output-format", "json"],
        "gemini": ["-p", "hi", "--output-format", "json"],
        "codex": ["exec", "hi"],
        "opencode": ["run", "hi"],
    }
    for a in BUILTIN_ADAPTERS:
        if a.id in ("claude", "gemini"):
            check(a.headless_args("hi", True) == expect[a.id],
                  "%s json 参数准确" % a.id)
        else:
            check(a.headless_args("hi", True) == expect[a.id],
                  "%s 参数准确" % a.id)
        check(a.install_command().startswith("npm install -g "),
              "%s 安装命令" % a.id)


# ============================================================ 注册表探测
def test_registry():
    reg = AgentRegistry()
    agents = reg.list_agents()
    check(len(agents) == 4, "内置 4 个适配器")
    # 系统未装真实 CLI，全部应 unavailable
    for info in agents:
        check(info["available"] is False, "%s 未安装被正确识别" % info["id"])
        check(info["install"].startswith("npm"), "%s 带安装命令" % info["id"])
    expect_error(lambda: reg.get("nope"), AgentResultError, "未知 agent 报错")


# ============================================================ 运行器
def test_runner_not_installed():
    reg = AgentRegistry()
    runner = AgentRunner(reg)
    r = runner.run("claude", "hello")
    check(r["ok"] is False and "npm install" in r["error"],
          "未安装 agent 优雅降级并给安装命令")


def test_runner_mock_text():
    reg = AgentRegistry(extra=[make_mock("mtext", mock_text_args)])
    runner = AgentRunner(reg)
    r = runner.run("mtext", "hello")
    check(r["ok"] is True, "mock text 调用成功")
    check(r["text"] == "MOCK hello", "text 输出正确: %r" % r["text"])
    check(r["returncode"] == 0 and r["elapsed"] >= 0, "返回码与耗时")


def test_runner_mock_json():
    reg = AgentRegistry(extra=[make_mock("mjson", mock_json_args)])
    runner = AgentRunner(reg)
    r = runner.run("mjson", "hello", json_mode=True)
    check(r["ok"] is True, "mock json 调用成功")
    check(r["data"] is not None and r["data"]["result"] == "JSON hello",
          "JSON 解析正确")
    check(r["text"] == "JSON hello", "从 JSON 提取结果正文")


def test_runner_timeout():
    reg = AgentRegistry(extra=[make_mock("msleep", mock_sleep_args)])
    runner = AgentRunner(reg)
    r = runner.run("msleep", "x", timeout=2)
    check(r["ok"] is False and "超时" in r["error"], "超时被正确拦截")


def test_runner_nonzero():
    reg = AgentRegistry(extra=[make_mock("mfail", mock_fail_args)])
    runner = AgentRunner(reg)
    r = runner.run("mfail", "x")
    check(r["ok"] is False and r["returncode"] == 1,
          "非零退出标记失败")


if __name__ == "__main__":
    test_adapter_args()
    test_registry()
    test_runner_not_installed()
    test_runner_mock_text()
    test_runner_mock_json()
    test_runner_timeout()
    test_runner_nonzero()
    print("\n================================")
    print("cli_agents 测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
