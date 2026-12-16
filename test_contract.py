# -*- coding: utf-8 -*-
"""
跨模块契约测试
==============
直接运行：python test_contract.py

工具这件事最容易出的一类问题不是「功能写错」，是「几份清单各自漂了」：
多一份 TOOLS、多一份只读白名单、多一份 schema、多一份提示词说明，
改一处忘一处，就会出现「提示词让模型用的工具其实不存在」这种幽灵引用。

这里把这几份清单钉成断言；以后新增工具只要漏改一处就会红。
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

import agent_loop  # noqa: E402
import ctx_budget  # noqa: E402
import fc_protocol as fc  # noqa: E402
import sandbox_policy  # noqa: E402
import tool_args  # noqa: E402
import tool_registry  # noqa: E402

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


PHANTOM = ("open_path", "run_node", "run_js", "delete_file", "move_file")


def main():
    tools = set(db.TOOLS)
    specs = set(tool_args.SPECS)

    print("A. 工具清单与参数契约一一对应")
    check(tools == specs, "TOOLS 与 tool_args.SPECS 完全一致")
    check(len(tools) == 51, "当前 51 个工具（基础 16 + 办公/媒体/浏览器/电脑接管/蜂群 + apply_patch/worktree + browser_download）")

    print("B. schema 只发真实存在的工具（+ 协议动作）")
    agent_names = {t["function"]["name"] for t in fc.schema_for("agent")}
    check(agent_names - tools == {"plan", "check", "finish"},
          "agent schema 多出来的只有 plan/check/finish")
    ask_names = {t["function"]["name"] for t in fc.schema_for("ask")}
    check(ask_names <= tools | {"finish"}, "ask schema 不包含协议动作之外的未知工具")

    print("C. 只读白名单四份清单必须一致")
    ro = db.READ_ONLY_TOOLS
    check(ro == tool_registry.READ_ONLY_DEFAULT, "deepbuddy 与 tool_registry 的只读集合一致")
    check(ro == agent_loop.READ_ONLY, "deepbuddy 与 agent_loop 的只读集合一致")
    check(set(fc.READ_ONLY) == ro, "fc_protocol 的只读集合一致")
    check("grep" in ro and "glob" in ro, "grep/glob 是只读工具")
    check("edit_file" not in ro, "edit_file 不是只读工具")
    check(ro <= tools | {"finish"}, "只读白名单里的名字都是真工具")

    print("D. 写类工具与只读不重叠，且都在真实工具里")
    check(set(sandbox_policy.WRITE_TOOLS) <= tools, "WRITE_TOOLS 全部是真实工具")
    check(not (set(sandbox_policy.WRITE_TOOLS) & ro), "写类与只读没有交集")
    check("edit_file" in sandbox_policy.WRITE_TOOLS, "edit_file 受执行边界管")

    print("E. 安全层引用的工具必须存在（无幽灵条目）")
    for tbl in (tool_registry._FILE_TOOLS, tool_registry._SHELL_TOOLS,
                set(tool_registry._CODE_TOOLS), set(db._CODE_TOOLS)):
        check(set(tbl) <= tools, "安全表里的工具都真实存在：%s" % sorted(tbl))

    print("F. 提示词里不出现不存在的工具名")
    prompts = db.SYSTEM_PROMPT + db.SYSTEM_PROMPT_FC + "".join(
        e["prompt"] for e in db.EXPERTS.values())
    for name in PHANTOM:
        check(name not in prompts, "提示词里没有幽灵工具 %s" % name)

    print("G. JSON 协议的工具说明是完整的")
    for name in sorted(tools):
        check(name in db.SYSTEM_PROMPT, "SYSTEM_PROMPT 说明了 %s" % name)

    print("H. 每个工具都有 schema 描述")
    for name in sorted(tools):
        check(name in fc.TOOL_DESC, "fc.TOOL_DESC 有 %s" % name)
        check(tool_args.usage_of(name), "%s 有用法示例" % name)

    print("I. 两套 system prompt 各就各位")
    check("只输出一个 JSON" in db.SYSTEM_PROMPT, "JSON 版提示词保留 JSON 规则")
    check("只输出一个 JSON" not in db.SYSTEM_PROMPT_FC, "原生版提示词不再要求输出 JSON")
    check("工具调用规则" in db.SYSTEM_PROMPT_FC, "原生版提示词有工具调用规则")
    check("【受限内容】" in db.SYSTEM_PROMPT_FC, "原生版保留了受限内容段")
    check("【附件】" in db.SYSTEM_PROMPT_FC, "原生版保留了附件段")
    check("大肥鱼AI" in db.SYSTEM_PROMPT_FC, "原生版保留了产品关系段")
    t_json = ctx_budget.count_tokens([{"role": "system", "content": db.SYSTEM_PROMPT}])
    t_fc = ctx_budget.count_tokens([{"role": "system", "content": db.SYSTEM_PROMPT_FC}])
    check(t_fc < t_json, "原生版提示词比 JSON 版短（%d < %d）" % (t_fc, t_json))
    check(t_fc < t_json * 0.6, "原生版至少省 40%% token（%d vs %d）" % (t_fc, t_json))

    print("J. 协议分流")
    check(db._pick_protocol("x#cpp") == "native", "#cpp 默认原生")
    check(db._pick_protocol("x#cloud") == "json", "#cloud 默认 JSON")
    check(db._pick_protocol("x", {"agent_protocol": "json"}) == "json", "可强制 JSON")

    print("\n================================")
    print("跨模块契约测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
