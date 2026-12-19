# -*- coding: utf-8 -*-
"""蜂群 v3 测试：并发子 Agent、可执行工具、细粒度事件、弹窗回归"""
import os
import sys
import tempfile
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
    role_name = messages[1]["content"].split("角色：")[-1].splitlines()[0]
    if "反方" in role_name and not failed["反方"]:
        failed["反方"] = True
        raise RuntimeError("模拟参谋失败")
    return {"content": "结论：" + role_name, "tool_calls": []}


failed = {"反方": False}

roles = [{"name": "方案", "focus": "给做法"},
         {"name": "反方", "focus": "挑毛病"},
         {"name": "风险", "focus": "列风险"}]
events = []
items, wall, merged, msec = swarm.run("测试目标", roles, "上下文", final_chat, "m",
                                      max_workers=3, merge=True, mode="advice",
                                      event_fn=events.append)
check("三个子 Agent 都有结果", len(items) == 3, items)
check("并行耗时小于串行", wall < 1.2, wall)
check("单个失败会重试一次", sum(1 for x in items if x["ok"]) == 3, items)
check("汇总裁决被调用", "共识" in merged, merged)
check("汇总含每个角色", all(x["name"] in swarm.render(items, wall, merged, msec) for x in items))
check("每个结果带详细 steps", all("steps" in x and x["steps"] for x in items), items)
check("发出生命周期事件",
      any(e.get("kind") == "swarm_agent_start" for e in events) and
      any(e.get("kind") == "swarm_agent_step" for e in events) and
      any(e.get("kind") == "swarm_agent_done" for e in events),
      [e.get("kind") for e in events])
check("advice 模式标记为只读", all(x.get("mode") == "advice" for x in items), items)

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
check("子 Agent 真的调用了工具", called and called[0][0] == "read_file", called)
check("工具轨迹被记录", items2[0]["tools"][0]["name"] == "read_file", items2[0])
check("工具输出进入结论", "OK" in items2[0]["text"], items2[0])
check("work 模式默认", items2[0].get("mode") == "work", items2[0])

# work 模式可写文件并记录 changed_files + 工具明细事件
seen_work = {"n": 0}
work_events = []


def work_chat(messages, model, cancel, timeout, tools=None):
    seen_work["n"] += 1
    if seen_work["n"] == 1:
        return {"content": "", "tool_calls": [{
            "id": "w1", "type": "function",
            "function": {"name": "write_file", "arguments": '{"path":"out.txt","content":"hi"}'}}]}
    return {"content": "已写入 out.txt 并完成", "tool_calls": []}


def work_tool(name, args):
    return "已写入 2 字符 → out.txt"


items_w, wall_w, _, _ = swarm.run("写文件", [{"name": "执行", "focus": "写 out.txt"}], "",
                                  work_chat, "m", merge=False, tool_fn=work_tool,
                                  schema=[{"type": "function"}], mode="work",
                                  event_fn=work_events.append)
check("work 模式允许写文件工具", items_w[0]["tools"][0]["name"] == "write_file", items_w[0])
check("记录改动文件", items_w[0]["changed_files"] == ["out.txt"], items_w[0]["changed_files"])
tool_steps = [e for e in work_events
              if e.get("kind") == "swarm_agent_step" and e.get("phase") in ("start", "done")
              and e.get("tool") == "write_file"]
check("推送工具开始/完成明细事件", len(tool_steps) >= 2, tool_steps)
check("明细事件带参数和结果预览",
      any(e.get("phase") == "done" and "out.txt" in str(e.get("preview")) for e in tool_steps),
      tool_steps)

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
check("相同参数在第五次派发前被拦截", items3[0]["tool_calls"] == 4, items3[0]["tool_calls"])


def distinct_chat(messages, model, cancel, timeout, tools=None):
    reply = loop_chat(messages, model, cancel, timeout, tools)
    for call in reply["tool_calls"]:
        call["function"]["arguments"] = '{"pattern":"x%d"}' % seen2["n"]
    return reply


items3, _, _, _ = swarm.run("上限", [{"name": "查", "focus": "查"}], "", distinct_chat,
                            "m", merge=False, tool_fn=lambda n, a: "hit",
                            schema=[{"type": "function"}])
check("不同参数可调用至上限", items3[0]["tool_calls"] == swarm.MAX_TOOL_CALLS,
      (items3[0]["tool_calls"], swarm.MAX_TOOL_CALLS))
check("到上限后仍给结论", items3[0]["text"] == "强制结论", items3[0]["text"])

# 并发：3 个子 Agent 同时跑（总耗时仍接近单只）
def slow_chat(messages, model, cancel, timeout, tools=None):
    time.sleep(0.45)
    return {"content": "ok", "tool_calls": []}


t_conc = time.time()
items_c, wall_c, _, _ = swarm.run("并发", [{"name": "A", "focus": "a"},
                                           {"name": "B", "focus": "b"},
                                           {"name": "C", "focus": "c"}],
                                  "", slow_chat, "m", merge=False, max_workers=3)
check("3 个子 Agent 真并发执行", wall_c < 1.2 and len(items_c) == 3, wall_c)

# 接入
check("swarm 已注册", "swarm" in db.TOOLS)
check("swarm 不参与批量并发", db._batch_kind("swarm", "agent", {}, None) is None)
check("只读工具白名单正确", set(swarm.ADVISOR_TOOLS) == {"list_dir", "read_file", "grep", "glob"})
check("工作子 Agent 工具包含读写/执行",
      "write_file" in swarm.WORKER_TOOLS and "run_python" in swarm.WORKER_TOOLS,
      swarm.WORKER_TOOLS)
check("子 Agent 不能开 GUI 窗口",
      "已拦截" in db._swarm_tool("run_shell", {"command": "start http://example.com"}),
      db._swarm_tool("run_shell", {"command": "start http://example.com"}))

old_work = db.WORK_DIR
tmp_work = tempfile.mkdtemp(prefix="db_swarm_")
db.WORK_DIR = tmp_work
try:
    wr = db._swarm_tool("write_file", {"path": "子agent测试.txt", "content": "hello"})
    check("子 Agent 可写工作区文件", os.path.isfile(os.path.join(tmp_work, "子agent测试.txt")), wr)

    tid = db._new_task()
    db.TASKS[tid]["mode"] = "agent"
    db._TL.tid = tid
    db._TOOL_CTX.tid = tid
    db._LAST_MODEL = "m"
    db.chat = lambda **kw: ({"content": "共识/裁决/建议", "tool_calls": []}
                            if "汇总裁决" in str(kw.get("messages", [{}])[0].get("content", ""))
                            else {"content": "子 Agent 结论", "tool_calls": []})
    db.TASKS[tid]["step"] = 3
    out = db.tool_swarm({"goal": "选 A 还是 B", "mode": "advice",
                         "roles": [{"name": "方案", "focus": "选型"},
                                   {"name": "反方", "focus": "反对"}],
                         "context": "A 便宜，B 稳定"})
    check("工具返回汇总", "蜂群结果" in out and "汇总裁决" in out, out[:300])
    evs = [e for e in db.TASKS[tid]["events"]
           if e["kind"].startswith("swarm")]
    kinds = [e["kind"] for e in evs]
    check("发出开始/结果/裁决事件",
          kinds[0] == "swarm" and kinds[-2:] == ["swarm_result", "swarm_merge"], kinds)
    check("发出子 Agent 生命周期与步骤事件",
          "swarm_agent_start" in kinds and "swarm_agent_step" in kinds and
          "swarm_agent_done" in kinds, kinds)
    check("蜂群事件带步号", all(e.get("step") == 3 for e in evs), evs)
    res_ev = [e for e in evs if e["kind"] == "swarm_result"][0]
    check("结果含工具次数", "tool_calls" in res_ev["items"][0], res_ev["items"][0])
    check("结果含详细步骤", "steps" in res_ev["items"][0], res_ev["items"][0])

    # Ask 模式强制只读
    db.TASKS[tid]["mode"] = "ask"
    db.tool_swarm({"goal": "只读分析", "roles": [{"name": "参谋", "focus": "看"}]})
    evs_ask = [e for e in db.TASKS[tid]["events"] if e["kind"] == "swarm"][-1]
    check("ask 模式强制只读", evs_ask.get("mode") == "advice", evs_ask)
finally:
    db.WORK_DIR = old_work

# 弹窗回归：冻结运行时 run_python 不能再用 DeepBuddy.exe 自己执行脚本
old_frozen = getattr(sys, "frozen", None)
had_frozen = hasattr(sys, "frozen")
old_exec = sys.executable
try:
    sys.frozen = True
    sys.executable = r"F:\DeepBuddy发布包\v1.3.1\DeepBuddy.exe"
    py = db._python_for_tools()
    check("冻结版找到外部 Python 解释器", bool(py) and os.path.basename(py).lower() != "deepbuddy.exe", py)
finally:
    sys.executable = old_exec
    if had_frozen:
        sys.frozen = old_frozen
    else:
        try:
            del sys.frozen
        except Exception:
            pass

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)
