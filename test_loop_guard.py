# -*- coding: utf-8 -*-
"""死循环监控 + 弹窗拦截测试"""
import os
import sys

_out, _err = sys.stdout, sys.stderr      # deepbuddy 导入时会接管 stdout，先存下来

sys.path.insert(0, r"D:\DeepBuddy")
import loop_guard
import deepbuddy as db
import browser_tools

sys.stdout, sys.stderr = _out, _err
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------------- 重复动作：3 提醒 / 5 拦截 / 7 终止 ----------------
g = loop_guard.LoopGuard(max_steps=50)
v = [g.before("grep", {"pattern": "x"})[0] for _ in range(7)]
check("重复动作 3 次提醒", v[2] == "warn", v)
check("重复动作 5 次拦截", v[4] == "block", v)
check("重复动作 7 次终止", v[6] == "stop", v)
check("前两次放行", v[:2] == ["ok", "ok"], v)

# 不同参数不累计
g = loop_guard.LoopGuard(max_steps=50)
for i in range(6):
    g.before("read_file", {"path": "f%d" % i})
check("不同参数不误判", all(v == "ok" for v in [g.before("read_file", {"path": "z"})[0]]))

# ---------------- 同结果：4 提醒 / 8 终止 ----------------
g = loop_guard.LoopGuard(max_steps=50)
vs = [g.after("grep", {"pattern": "a"}, "没有匹配")[0] for _ in range(8)]
check("同结果 4 次提醒", vs[3] == "warn", vs)
check("同结果 8 次终止", vs[7] == "stop", vs)

# 写文件成功会清空打转计数
g = loop_guard.LoopGuard(max_steps=50)
for _ in range(3):
    g.after("grep", {"pattern": "a"}, "没有匹配")
g.before("write_file", {"path": "a.py"})
g.after("write_file", {"path": "a.py"}, "已写入 a.py")
r = g.after("grep", {"pattern": "a"}, "没有匹配")[0]
check("写文件后计数清零", r == "ok", r)

# ---------------- 同错误：3 提醒 / 6 终止 ----------------
g = loop_guard.LoopGuard(max_steps=50)
vs = [g.after("run_shell", {"command": "bad"}, "错误：命令不存在")[0] for _ in range(6)]
check("同错误 3 次提醒", vs[2] == "warn", vs)
check("同错误 6 次终止", vs[5] == "stop", vs)

# ---------------- 预算：75% 提醒一次 ----------------
g = loop_guard.LoopGuard(max_steps=100)
check("未到预算不提醒", g.budget_note(50) == "")
check("75% 触发提醒", "预算提醒" in g.budget_note(76), g.budget_note(76))
check("预算只提醒一次", g.budget_note(80) == "")

# ---------------- 弹窗拦截 ----------------
r = db.tool_run_shell({"command": "start https://www.bilibili.com"})
check("拦截 start 网址", "已拦截" in r, r)
r = db.tool_run_shell({"command": 'start "" "https://a.com"'})
check("拦截 start \"\" 网址", "已拦截" in r, r)
r = db.tool_run_shell({"command": "start notepad"})
check("start 程序默认拦截", "已拦截" in r, r)
r = db.tool_run_shell({"command": "explorer D:\\资料"})
check("explorer 默认拦截", "已拦截" in r, r)
check("普通命令不误拦", not db._GUI_CMD.match("python build.py"), "python build.py")
check("start-process 不误拦", not db._GUI_CMD.match("start-process foo"), "start-process foo")
check("computer_open 默认拦截",
      "已拦截" in db.tool_computer_open({"app": "notepad"}), "computer_open")

check("浏览器默认无头", browser_tools.BrowserSession(r"D:\DeepBuddy").headless is True)
check("browser_open 支持 visible 参数", "visible" in db.tool_args.SPECS["browser_open"]["params"])

# ---------------- 集成：原生循环真的会被终止，且历史能续接 ----------------
import json
import threading
import time

events = []
db._emit = lambda tid, kind, **kw: events.append((kind, kw))
executed = []
turn = {"n": 0}


def fake_chat(tid, messages, model, cancel, schema):
    turn["n"] += 1
    return {"content": "", "thinking": "", "tool_calls": [{
        "id": "call_%d" % turn["n"], "type": "function",
        "function": {"name": "grep", "arguments": json.dumps({"pattern": "same"})}}]}


db._chat_tools = fake_chat
db._exec_tool = lambda tid, name, args, mode, pol: (executed.append(name), "没有匹配")[1]
db.TASKS["t_guard"] = {"files": []}
messages = [{"role": "user", "content": "找一下"}]
db._run_native_loop("t_guard", messages, "m", "agent", None,
                    threading.Event(), time.time() + 60)

errs = [kw.get("text", "") for k, kw in events if k == "error"]
check("集成：循环被自动终止", any("自动终止" in e for e in errs), errs)
check("集成：拦截后不再执行", len(executed) <= 6, len(executed))
assistant_ids = [tc["id"] for m in messages if m.get("tool_calls") for tc in m["tool_calls"]]
tool_ids = [m.get("tool_call_id") for m in messages if m.get("role") == "tool"]
check("集成：每个 tool_call 都有回填", sorted(assistant_ids) == sorted(tool_ids),
      (assistant_ids, tool_ids))

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)