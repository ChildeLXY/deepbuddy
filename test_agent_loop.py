# -*- coding: utf-8 -*-
"""
agent_loop 单元测试
===================
直接运行：python test_agent_loop.py
用 mock registry/router 验证循环、模式、计划、容错与中断，不依赖真实后端。
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from agent_loop import AgentLoop, AgentConfig, extract_json

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


class MockRouter(object):
    def __init__(self, contents):
        self.contents = contents
        self.calls = []
        self._n = 0

    def chat(self, transport=None, messages=None, model=None, temperature=None):
        self.calls.append(messages)
        c = self.contents[min(self._n, len(self.contents) - 1)]
        self._n += 1
        return {"content": c}


class MockRegistry(object):
    def __init__(self, tools):
        self.tools = set(tools)
        self.calls = []

    def has(self, name):
        return name in self.tools

    def call(self, name, args):
        self.calls.append((name, args))
        return "RESULT_" + name


def cfg(**kw):
    base = dict(model="m1", max_steps=10, mode="act")
    base.update(kw)
    return AgentConfig(**base)


def J(tool, args=None, thought=""):
    import json
    return json.dumps({"thought": thought, "tool": tool, "args": args or {}})


# ============================================================ extract_json
def test_extract():
    import json
    check(extract_json('{"a":1}') == {"a": 1}, "纯 JSON 解析")
    check(extract_json('前缀 {"a":2} 后缀') == {"a": 2}, "容错提取")
    check(extract_json("garbage") is None, "非法返回 None")


def test_finish_direct():
    reg = MockRegistry([])
    router = MockRouter([J("finish", {"answer": "最终答案"})])
    events = []
    loop = AgentLoop(reg, router, cfg(), on_event=lambda k, **w: events.append(k))
    r = loop.run("任务")
    check(r["status"] == "done" and r["answer"] == "最终答案", "直接 finish")
    check("final" in events, "上报 final 事件")


def test_tool_then_finish():
    reg = MockRegistry(["list_dir"])
    router = MockRouter([
        J("list_dir", {"path": "."}, thought="先看目录"),
        J("finish", {"answer": "完成"})])
    loop = AgentLoop(reg, router, cfg())
    r = loop.run("任务")
    check(reg.calls and reg.calls[0][0] == "list_dir", "工具被实际调用")
    # 第二次模型调用的 messages 里应包含工具结果
    second_msgs = router.calls[1]
    check(any("RESULT_list_dir" in m.get("content", "") for m in second_msgs),
          "工具结果回灌给模型")
    check(r["answer"] == "完成", "工具后 finish")


def test_bad_json_recovery():
    reg = MockRegistry([])
    router = MockRouter(["不是JSON", J("finish", {"answer": "恢复"})])
    r = AgentLoop(reg, router, cfg()).run("x")
    check(r["answer"] == "恢复", "非法 JSON 后纠正")
    # 连续 3 次非法
    router2 = MockRouter(["坏"] * 3)
    r2 = AgentLoop(reg, router2, cfg()).run("x")
    check(r2["status"] == "error", "连续非法中止")


def test_ask_mode_and_unknown():
    # ask 模式拦截写工具
    reg = MockRegistry(["write_file"])
    router = MockRouter([J("write_file", {"path": "a"}),
                         J("finish", {"answer": "只读答"})])
    loop = AgentLoop(reg, router, cfg(mode="ask"))
    loop.run("x")
    check(not reg.calls, "ask 模式写工具未执行")
    # 未知工具
    reg2 = MockRegistry([])
    router2 = MockRouter([J("ghost"), J("finish", {"answer": "ok"})])
    r = AgentLoop(reg2, router2, cfg()).run("x")
    check(r["status"] == "done", "未知工具不致命，模型可继续")


def test_plan_and_check():
    reg = MockRegistry([])
    # plan 模式 + confirm 批准
    router = MockRouter([
        J("propose_plan", {"summary": "计划", "steps": ["a", "b"]}),
        J("check", {"index": 1}),
        J("finish", {"answer": "done"})])
    approved = []
    loop = AgentLoop(reg, router, cfg(mode="plan"),
                     confirm=lambda s, st: approved.append(st) or True)
    loop.run("x")
    check(loop.plan and len(loop.plan["steps"]) == 2, "计划建立")
    check(loop.plan["done"][0] is True, "check 标记步骤完成")
    # confirm 拒绝
    router2 = MockRouter([J("propose_plan", {"steps": ["a"]}),
                          J("finish", {"answer": "no"})])
    loop2 = AgentLoop(MockRegistry([]), router2, cfg(mode="plan"),
                      confirm=lambda s, st: False)
    loop2.run("x")
    check(loop2.plan is None, "计划被拒绝则不建立")


def test_cancel_and_maxsteps():
    reg = MockRegistry(["list_dir"])
    router = MockRouter([J("list_dir")])
    r = AgentLoop(reg, router, cfg()).run("x", cancel=lambda: True)
    check(r["status"] == "cancelled", "cancel 立即中断")
    # 最大步数：模型一直调工具不 finish
    router2 = MockRouter([J("list_dir")])
    r2 = AgentLoop(reg, router2, cfg(max_steps=3)).run("x")
    check(r2["status"] == "error", "达到最大步数中止")


def test_unlimited_steps():
    # 0 = 不限制：连续 20 次工具调用后仍能继续，而不是在第 15 步被截断
    reg = MockRegistry(["list_dir"])
    router = MockRouter([J("list_dir")] * 20 + [J("finish", {"answer": "长任务完成"})])
    r = AgentLoop(reg, router, cfg(max_steps=0)).run("x")
    check(r["status"] == "done" and r["answer"] == "长任务完成", "0 步上限不截断")
    check(len(reg.calls) == 20, "连续执行 20 个工具步骤")


if __name__ == "__main__":
    test_extract()
    test_finish_direct()
    test_tool_then_finish()
    test_bad_json_recovery()
    test_ask_mode_and_unknown()
    test_plan_and_check()
    test_cancel_and_maxsteps()
    test_unlimited_steps()
    print("\n================================")
    print("Agent 循环测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
