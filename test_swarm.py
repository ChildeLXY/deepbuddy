# -*- coding: utf-8 -*-
"""蜂群 v1 测试：并行、失败隔离、工具接入"""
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


# 1. 并行：3 个参谋各睡 0.5s，总墙钟应明显小于 1.5s
def fake_chat(messages, model, cancel, timeout):
    sysmsg = messages[0]["content"]
    time.sleep(0.5)
    if "反方" in sysmsg:
        raise RuntimeError("模拟参谋失败")
    return "结论：" + sysmsg.split("「")[1].split("」")[0]


roles = [{"name": "方案", "focus": "给做法"},
         {"name": "反方", "focus": "挑毛病"},
         {"name": "风险", "focus": "列风险"}]
items, wall = swarm.run("测试目标", roles, "上下文", fake_chat, "m", None, max_workers=3)
check("三个参谋都有结果", len(items) == 3, items)
check("并行耗时小于串行", wall < 1.4, wall)
check("单个失败不影响其它", sum(1 for x in items if x["ok"]) == 2, items)
check("失败项标为失败", any(not x["ok"] and "失败" in x["text"] for x in items), items)

# 2. 角色归一化与上限
roles2 = swarm._norm_roles(["调研", {"role": "实现", "task": "写代码"}] + ["r%d" % i for i in range(6)])
check("字符串/字典角色都能识别", roles2[0]["name"] == "调研" and roles2[1]["name"] == "实现", roles2)
check("最多 4 个参谋", len(roles2) == 4, len(roles2))

text = swarm.render(items, wall)
check("汇总含每个角色", all(x["name"] in text for x in items), text[:200])
check("汇总含成功计数", "2/3" in text, text.split("\n")[0])

# 3. 工具接入
check("swarm 已注册", "swarm" in db.TOOLS)
check("swarm 有参数规格", "swarm" in db.tool_args.SPECS)
check("swarm 不参与批量并发", db._batch_kind("swarm", "agent", {}, None) is None)
check("swarm 在只读白名单", "swarm" in db.READ_ONLY_TOOLS)

tid = db._new_task()
db._TL.tid = tid
db._TOOL_CTX.tid = tid
db._LAST_MODEL = "m"
db.chat = lambda **kw: {"content": "参谋结论", "thinking": ""}
db.TASKS[tid]["step"] = 3
out = db.tool_swarm({"goal": "选 A 还是 B", "roles": [{"name": "方案", "focus": "选型"},
                                                     {"name": "反方", "focus": "反对"}],
                     "context": "A 便宜，B 稳定"})
check("工具返回汇总", "蜂群结果" in out and "方案" in out, out[:200])
evs = [e for e in db.TASKS[tid]["events"] if e["kind"] in ("swarm", "swarm_result")]
check("发出蜂群开始/结束事件", len(evs) == 2, [e["kind"] for e in evs])
check("蜂群事件带步号", all(e.get("step") == 3 for e in evs), evs)
check("结果事件含两个参谋", len(evs[-1].get("items", [])) == 2, evs[-1].get("items"))

# 4. 空目标要报错而不是瞎跑
check("缺 goal 明确报错", "需要 goal" in db.tool_swarm({}), db.tool_swarm({}))

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)