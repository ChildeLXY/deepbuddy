# -*- coding: utf-8 -*-
"""长任务 / 无人值守模式测试：预算、步数、放宽后的循环监控、检查点"""
import json
import os
import shutil
import sys
import tempfile

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db
import loop_guard

sys.stdout, sys.stderr = _out, _err
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------- 预算 ----------
check("普通任务仍是 20 分钟", db._task_budget_seconds("agent") == 1200,
      db._task_budget_seconds("agent"))
check("长任务默认 8 小时", db._task_budget_seconds("long") == 8 * 3600,
      db._task_budget_seconds("long"))
_real_cfg = db._load_cfg
db._load_cfg = lambda: {"long_task_hours": 2}
check("长任务小时数可配置", db._task_budget_seconds("long") == 2 * 3600,
      db._task_budget_seconds("long"))
db._load_cfg = lambda: {"long_task_hours": 0.1}
check("长任务最短 0.5 小时", db._task_budget_seconds("long") == 1800,
      db._task_budget_seconds("long"))
db._load_cfg = lambda: {"long_task_hours": 100}
check("长任务最长 24 小时", db._task_budget_seconds("long") == 24 * 3600,
      db._task_budget_seconds("long"))
db._load_cfg = _real_cfg

db._load_cfg = lambda: {}
check("普通任务默认 120 步", db._step_limit_now("agent") == 120, db._step_limit_now("agent"))
check("长任务默认不限步数", db._step_limit_now("long") == 0, db._step_limit_now("long"))
db._load_cfg = lambda: {"long_task_max_steps": 500}
check("长任务步数可配置", db._step_limit_now("long") == 500, db._step_limit_now("long"))
db._load_cfg = _real_cfg

# ---------- 循环监控放宽 ----------
g = loop_guard.LoopGuard(max_steps=0, long_mode=True)
vs = [g.before("run_shell", {"command": "pytest"})[0] for _ in range(40)]
check("长任务同一动作 39 次不终止", all(v != "stop" for v in vs[:39]), vs[-3:])
check("长任务同一动作第 40 次终止", vs[-1] == "stop", vs[-1])

g2 = loop_guard.LoopGuard(max_steps=0, long_mode=False)
vs2 = [g2.before("run_shell", {"command": "pytest"})[0] for _ in range(7)]
check("普通任务仍然第 7 次终止", vs2[-1] == "stop", vs2)

g3 = loop_guard.LoopGuard(max_steps=0, long_mode=True)
for _ in range(18):
    g3.after("list_dir", {"path": "x"}, "同样结果")
check("长任务同结果 19 次不终止", g3.after("list_dir", {"path": "x"}, "同样结果")[0] != "stop")
check("长任务同结果第 20 次终止", g3.after("list_dir", {"path": "x"}, "同样结果")[0] == "stop")

# ---------- 检查点 ----------
tmp = tempfile.mkdtemp(prefix="db_long_")
try:
    db.LONG_DIR = tmp
    tid = "aabbccddeeff"
    db.TASKS[tid] = {"title": "整夜构建", "step": 3}
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "干活"}]
    ok = db._long_checkpoint(tid, msgs, 3, 12345.0, "m", 28800, done=False)
    check("检查点写入成功", ok and os.path.exists(os.path.join(tmp, tid + ".json")))
    with open(os.path.join(tmp, tid + ".json"), encoding="utf-8") as f:
        data = json.load(f)
    check("检查点保留完整消息", data["messages"] == msgs, data.get("messages"))
    check("检查点记录预算和步号", data["step"] == 3 and data["budget_secs"] == 28800)
    check("检查点标记未完成", data["done"] is False)
    db._long_checkpoint(tid, msgs, 4, 12345.0, "m", 28800, done=True)
    with open(os.path.join(tmp, tid + ".json"), encoding="utf-8") as f:
        data2 = json.load(f)
    check("完成时标记 done", data2["done"] is True)
finally:
    db.LONG_DIR = os.path.join(db.WORK_DIR, "_long")
    shutil.rmtree(tmp, ignore_errors=True)

check("长任务模式提示词存在", "长任务" in db._MODE_PROMPTS["long"] and
      "长任务" in db._MODE_PROMPTS_FC["long"])

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)