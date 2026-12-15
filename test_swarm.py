# -*- coding: utf-8 -*-
"""蜂群 v2 测试：只读工具、上限、重试、汇总裁决"""
import sys
import time

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db
import swarm

sys.stdout, sys.stderr = _out, _err
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def final_chat(messages, model, cancel, timeout, tools=None):
    time.sleep(0.3)
    sysmsg = messages[0]["content"]
    if sysmsg.startswith("你是蜂群汇总裁决"):
        return {"content": "共识：都同意。裁决：采纳方案。建议：先做 A。", "tool_calls": []}
    if "反方" in sysmsg and not failed["反方"]:
        failed["反方"] = True
        raise RuntimeError("模拟参谋失败")
    return {"content": "结论：" + sysmsg.split("「")[1].split("」")[0], "tool_calls": []}


failed = {"反方": False}


roles = [{"name": "方案", "focus": "给做法"},
         {"name": "反方", "focus": "挑毛病"},
         {"name": "风险", "focus": "列风险"}]
items, wall, merged, msec = swarm.run("测试目标", roles, "上下文", final_chat, "m",
                                      max_workers=3, merge=True)
check("三个参谋都有结果", len(items) == 3, items)
check("并行耗时小于串行", wall < 1.2, wall)
check("单个失败会重试一次", sum(1 for x in items if x["ok"]) == 3, items)
check("汇总裁决被调用", "共识" in merged, merged)
check("汇总含每个角色", all(x["name"] in swarm.render(items, wall, merged, msec) for x in items))

# 工具循环：第一轮要求读文件，第二轮给结论
seen = {"n": 0}


def tool_chat(messages, model, cancel, timeout, tools=None):
    seen["n"] += 1
    if seen["n"] == 1:
        return {"content": "", "tool_calls": [{
            "id": "call_1", "type": "function",
            "function": {"name": "read_file", "arguments": '{"path":"a.py"}'}}]}
    return {"content": "读完 a.py，结论是 OK", "tool_calls": []}


called = []


def fake_tool(name, args):
    called.append((name, args))
    return "print('hi')  # 文件内容"


items2, wall2, merged2, _ = swarm.run("读文件", [{"name": "读", "focus": "读 a.py"}],
                                      "", tool_chat, "m", merge=False,
                                      tool_fn=fake_tool, schema=[{"type": "function"}], root="D:/w")
check("参谋真的调用了工具", called and called[0][0] == "read_file", called)
check("工具轨迹被记录", items2[0]["tools"][0]["name"] == "read_file", items2[0])
check("工具输出进入结论", "OK" in items2[0]["text"], items2[0])

# 工具调用上限
seen2 = {"n": 0}


def loop_chat(messages, model, cancel, timeout, tools=None):
    if tools is None:
        return {"content": "强制结论", "tool_calls": []}
    seen2["n"] += 1
    return {"content": "", "tool_calls": [{
        "id": "c%d" % seen2["n"], "type": "function",
        "function": {"name": "grep", "arguments": '{"pattern":"x"}'}}]}


items3, _, _, _ = swarm.run("循环", [{"name": "查", "focus": "查"}], "", loop_chat,
                            "m", merge=False, tool_fn=lambda n, a: "hit",
                            schema=[{"type": "function"}])
check("工具调用不超过 6 次", items3[0]["tool_calls"] == 6, items3[0]["tool_calls"])
check("到上限后仍给结论", items3[0]["text"] == "强制结论", items3[0]["text"])

# 接入
check("swarm 已注册", "swarm" in db.TOOLS)
check("swarm 不参与批量并发", db._batch_kind("swarm", "agent", {}, None) is None)
check("只读工具白名单正确", set(swarm.ALLOWED_TOOLS) == {"list_dir", "read_file", "grep", "glob"})
check("参谋不能写文件", "只能用" in db._swarm_tool("write_file", {"path": "x"}))

tid = db._new_task()
db._TL.tid = tid
db._TOOL_CTX.tid = tid
db._LAST_MODEL = "m"
db.chat = lambda **kw: ({"content": "共识/裁决/建议", "tool_calls": []}
                        if "汇总裁决" in str(kw.get("messages", [{}])[0].get("content", ""))
                        else {"content": "参谋结论", "tool_calls": []})
db.TASKS[tid]["step"] = 3
out = db.tool_swarm({"goal": "选 A 还是 B", "roles": [{"name": "方案", "focus": "选型"},
                                                     {"name": "反方", "focus": "反对"}],
                     "context": "A 便宜，B 稳定"})
check("工具返回汇总", "蜂群结果" in out and "汇总裁决" in out, out[:300])
evs = [e for e in db.TASKS[tid]["events"] if e["kind"] in ("swarm", "swarm_result", "swarm_merge")]
check("发出开始/结果/裁决三类事件", [e["kind"] for e in evs] ==
      ["swarm", "swarm_result", "swarm_merge"], [e["kind"] for e in evs])
check("蜂群事件带步号", all(e.get("step") == 3 for e in evs), evs)
check("结果含工具次数", "tool_calls" in evs[1]["items"][0], evs[1]["items"][0])

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)