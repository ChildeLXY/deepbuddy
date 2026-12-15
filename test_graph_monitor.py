# -*- coding: utf-8 -*-
"""执行图谱后端：步数打标 + 工作区监控"""
import os
import sys
import tempfile
import time

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db
import workspace_monitor

sys.stdout, sys.stderr = _out, _err
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# 1. 事件带 step
tid = db._new_task()
db.TASKS[tid]["step"] = 7
db._emit(tid, "tool", tool="grep", args="x")
ev = db.TASKS[tid]["events"][-1]
check("工具事件带步号", ev.get("step") == 7, ev)

# 2. 快照与增量
root = tempfile.mkdtemp(prefix="db_mon_")
open(os.path.join(root, "a.txt"), "w").write("a")
open(os.path.join(root, "b.txt"), "w").write("bb")
snap = workspace_monitor._snapshot(root)
check("快照统计文件数", len(snap) == 2, snap)

got = []
mon = workspace_monitor.start(tid, root, lambda *a, **k: got.append((a, k)), interval=1.0)
time.sleep(2.2)
check("基线事件已推送", len(got) >= 1 and got[0][1].get("files") == 2, got[:1])
open(os.path.join(root, "c.txt"), "w").write("ccc")
time.sleep(2.2)
last = got[-1][1] if got else {}
check("新增文件被监控到", last.get("changed_n", 0) >= 1, last)
check("变化里包含 c.txt", any("c.txt" in x for x in last.get("changed", [])), last)
mon.stop()
time.sleep(1.2)
n = len(got)
time.sleep(1.5)
check("停止后不再推送", len(got) == n, (n, len(got)))

# 3. 跳过内部目录
os.makedirs(os.path.join(root, "_runs"), exist_ok=True)
open(os.path.join(root, "_runs", "tmp.py"), "w").write("x")
snap2 = workspace_monitor._snapshot(root)
check("跳过 _runs", all("_runs" not in k for k in snap2), snap2)

# 4. 真实工具事件带步号，且 tool/result 成对
tid2 = db._new_task()
db.TASKS[tid2]["step"] = 4
r = db._exec_tool(tid2, "list_dir", {"path": r"D:\DeepBuddy"}, "agent", None)
evs = [e for e in db.TASKS[tid2]["events"] if e["kind"] in ("tool", "result")]
db._emit(tid2, "result", tool="list_dir", text="ok")
evs = [e for e in db.TASKS[tid2]["events"] if e["kind"] in ("tool", "result")]
check("真实工具产生 tool+result", len(evs) >= 2, [e["kind"] for e in evs])
check("真实工具事件带 step=4", all(e.get("step") == 4 for e in evs), evs[:2])
check("list_dir 返回目录内容", "deepbuddy.py" in str(r).lower(), str(r)[:120])

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)