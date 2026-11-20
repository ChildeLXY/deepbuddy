# -*- coding: utf-8 -*-
"""故障注入测试：模型失败/超时/空响应、工具抛异常、大输出、进程回收。

原版 MockRouter 永远返回成功串、MockRegistry 永远成功，错误路径等于没测。
这里专门喂异常。
"""
import os
import subprocess
import sys
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from agent_loop import AgentLoop, AgentConfig  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  PASS " if cond else "  FAIL ") + name + (("  ← " + detail) if detail and not cond else ""))


def J(tool, args=None, thought=""):
    import json
    return json.dumps({"thought": thought, "tool": tool, "args": args or {}})


class FlakyRouter(object):
    """前 n 次抛异常，之后返回固定内容。"""

    def __init__(self, fail_times, then, exc=None):
        self.fail_times = fail_times
        self.then = then
        self.n = 0
        self.exc = exc or RuntimeError("429 Too Many Requests")

    def chat(self, transport=None, messages=None, model=None, temperature=None):
        self.n += 1
        if self.n <= self.fail_times:
            raise self.exc
        return {"content": self.then}


class ErrRouter(object):
    def __init__(self):
        self.n = 0

    def chat(self, **kw):
        self.n += 1
        raise RuntimeError("connection reset by peer")


class EmptyRouter(object):
    def chat(self, **kw):
        return {"content": ""}


class NoneRouter(object):
    def chat(self, **kw):
        return None


class BoomRegistry(object):
    def has(self, name):
        return True

    def call(self, name, args):
        raise ValueError("工具内部炸了")


class BigRegistry(object):
    def has(self, name):
        return True

    def call(self, name, args):
        return "X" * 200000


def cfg(**kw):
    base = dict(model="m1", max_steps=6, mode="act")
    base.update(kw)
    return AgentConfig(**base)


print("== 1. 模型瞬时失败（429）后可恢复 ==")
r = AgentLoop(BoomRegistry(), FlakyRouter(1, J("finish", {"answer": "活了"})),
              cfg()).run("x")
check("一次失败后重试成功", r["status"] == "done" and r["answer"] == "活了", str(r))

print()
print("== 2. 模型持续失败必须报 error 而不是崩栈 ==")
try:
    r = AgentLoop(BoomRegistry(), ErrRouter(), cfg()).run("x")
    check("持续失败返回 error 状态", r["status"] == "error", str(r))
    check("error 里带原因", bool(r.get("error")), str(r))
except Exception as e:
    check("持续失败不应该抛异常出循环", False, repr(e))

print()
print("== 3. 空响应 / None 响应按「非法 JSON」处理 ==")
r = AgentLoop(BoomRegistry(), EmptyRouter(), cfg()).run("x")
check("空响应 → error（连续 3 次非法）", r["status"] == "error", str(r))
try:
    r = AgentLoop(BoomRegistry(), NoneRouter(), cfg()).run("x")
    check("None 响应不崩栈", r["status"] == "error", str(r))
except Exception as e:
    check("None 响应不崩栈", False, repr(e))

print()
print("== 4. 工具抛异常不会中断循环 ==")


class RecoverAfterToolError(object):
    def __init__(self):
        self.n = 0

    def chat(self, **kw):
        self.n += 1
        if self.n == 1:
            return {"content": J("list_dir", {"path": "."})}
        return {"content": J("finish", {"answer": "带着错误继续"})}


r = AgentLoop(BoomRegistry(), RecoverAfterToolError(), cfg()).run("x")
check("工具异常被吞成工具结果，模型继续", r["status"] == "done", str(r))
check("答案来自第二步", r.get("answer") == "带着错误继续", str(r))

print()
print("== 5. 超大工具输出被截断回灌，不撑爆上下文 ==")
r = AgentLoop(BigRegistry(), FlakyRouter(0, J("finish", {"answer": "ok"})), cfg()).run("x")
check("大输出不致命", r["status"] == "done", str(r))

print()
print("== 6. 后台进程停止后真的消失（PID 级断言）==")
sys.path.insert(0, r"D:\DeepBuddy")
_o, _e = sys.stdout, sys.stderr
import deepbuddy as db       # noqa: E402
sys.stdout, sys.stderr = _o, _e

cmd = '"%s" -c "import time; time.sleep(30)"' % sys.executable
r = db.tool_start_process({"command": cmd})
pid = None
if "id=" in r:
    import re
    m = re.search(r"id=([0-9a-f]+)", r)
    pid = m.group(1) if m else None
check("后台进程已启动", bool(pid), r[:80])
if pid:
    proc = db._BG_PROCS[pid]["proc"]
    child_pid = proc.pid
    time.sleep(0.4)
    check("启动后进程存活", proc.poll() is None)
    db.tool_stop_process({"id": pid})
    proc.wait(timeout=10)
    check("stop 后进程已退出（poll 非 None）", proc.poll() is not None)
    alive = subprocess.run(["tasklist", "/FI", "PID eq %d" % child_pid],
                          capture_output=True, text=True).stdout
    check("任务管理器里查不到该 PID", str(child_pid) not in alive,
          alive.strip()[:120])

print()
print("=" * 60)
print("通过 %d / 失败 %d" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
