# -*- coding: utf-8 -*-
"""
只读工具并行执行测试（P0-2 的串行取舍收窄）
==========================================
直接运行：python test_parallel_tools.py

判断是不是真并发，不看总耗时（容易 flaky），用一个 Barrier：
两个只读调用必须同时在场才能通过；如果被串行执行，先跑的那个会等不到人，
返回值里就会出现「屏障未满足」。
"""
import json
import copy
import os
import sys
import tempfile
import threading
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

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


class Script(object):
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, messages, **kw):
        self.requests.append({"messages": copy.deepcopy(messages),
                              "tools": copy.deepcopy(kw.get("tools") or [])})
        if not self.replies:
            return {"content": "", "thinking": "", "tool_calls": []}
        return self.replies.pop(0)


def call(cid, name, args):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def native(calls):
    return {"content": "", "thinking": "", "tool_calls": calls}


def main():
    tmp = tempfile.mkdtemp(prefix="db_par_")
    db.WORK_DIR = tmp          # 沙箱根也跟着挪，测试写文件不该触发「工作区外」确认
    db.CONFIG_PATH = os.path.join(tmp, "config.json")
    db.SESSIONS_DIR = tmp
    with open(db.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({}, f)
    db._REGISTRY = None
    db._REGISTRY_KEY = None

    barrier = threading.Barrier(2, timeout=4)

    def slow(args):
        try:
            barrier.wait()
        except Exception:
            return "屏障未满足（说明这次是串行执行的）"
        time.sleep(0.15)     # 让并发的重叠更明显
        return "ok-%s" % args.get("tag")

    db.TOOLS["slow_probe"] = slow
    db.READ_ONLY_TOOLS.add("slow_probe")
    db._REGISTRY = None
    db._REGISTRY_KEY = None
    try:
        print("A. 同一轮两个只读调用真的并发")
        script = Script([
            native([call("t1", "slow_probe", {"tag": "a"}),
                    call("t2", "slow_probe", {"tag": "b"})]),
            native([call("f1", "finish", {"answer": "两个都跑完了"})]),
        ])
        db.chat = script
        tid = db._new_task()
        t0 = time.time()
        db.run_task(tid, "并发探针", "stub#cpp", None, "agent")
        elapsed = time.time() - t0
        results = [str(e.get("text")) for e in db.TASKS[tid]["events"]
                   if e.get("kind") == "result"]
        joined = "\n".join(results)
        check("ok-a" in joined and "ok-b" in joined, "两个调用都成功")
        check("屏障未满足" not in joined, "确实是并发（不是先跑完一个再跑下一个）")
        check(elapsed < 3.6, "总耗时远小于串行该有的 4 秒（%.2fs）" % elapsed)
        tools = [e for e in db.TASKS[tid]["events"] if e.get("kind") == "tool"]
        check(len([x for x in tools if x.get("tool") == "slow_probe"]) == 2,
              "每个调用各有一条 tool 事件（没有重复）")

        print("B. 回灌顺序与 call 顺序一致")
        msgs = script.requests[1]["messages"]
        tool_msgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "tool"]
        check([m.get("tool_call_id") for m in tool_msgs] == ["t1", "t2"],
              "工具消息按 t1、t2 顺序回灌（并发不改变历史顺序）")
        check(all(m.get("name") == "slow_probe" for m in tool_msgs), "tool 消息带工具名")

        print("C. 写类/执行类不进并发批次")
        check(db._parallel_safe("read_file", "agent") is True, "read_file 可并发")
        check(db._parallel_safe("grep", "agent") is True, "grep 可并发")
        check(db._parallel_safe("write_file", "agent") is False, "write_file 不进并发")
        check(db._parallel_safe("run_shell", "agent") is False, "run_shell 不进并发")
        check(db._parallel_safe("edit_file", "agent") is False, "edit_file 不进并发")
        check(db._parallel_safe("finish", "agent") is False, "finish 不进并发")

        print("D. 只读 + 写类混合时，写类仍然按顺序单跑")
        marker = os.path.join(tmp, "mixed.txt")
        script = Script([
            native([call("r1", "read_file", {"path": db.CONFIG_PATH}),
                    call("w1", "write_file", {"path": marker, "content": "mixed"}),
                    call("r2", "read_file", {"path": marker})]),
            native([call("f2", "finish", {"answer": "混着做完了"})]),
        ])
        db.chat = script
        tid = db._new_task()
        db.run_task(tid, "混合任务", "stub#cpp", None, "agent")
        results = [e for e in db.TASKS[tid]["events"] if e.get("kind") == "result"]
        texts = [str(e.get("text")) for e in results]
        check(any("mixed" in t for t in texts), "写文件成功")
        check(os.path.isfile(marker), "写类工具真的落盘")
        if os.path.isfile(marker):
            check(open(marker, encoding="utf-8").read() == "mixed", "内容正确")
        # 写完之后读到的必须是新内容（顺序没乱）
        check(any(t.strip() == "mixed" for t in texts), "后面的 read_file 读到刚写的内容")
    finally:
        db.TOOLS.pop("slow_probe", None)
        db.READ_ONLY_TOOLS.discard("slow_probe")
        db._REGISTRY = None
        db._REGISTRY_KEY = None

    print("\n================================")
    print("并行执行测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
