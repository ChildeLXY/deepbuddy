# -*- coding: utf-8 -*-
"""多轮对话（同一会话连续发消息）闭环测试。

覆盖：
1. _history_content：文本 / 多模态（图片只记数量）
2. _emit("final") 把答复写进 history
3. run_task 第二轮真的把上一轮带进 messages
4. 会话落盘 / 读回带 history
5. Api.send：同 tid 复用、正在跑时拒绝、无效 tid 新建
"""
import json
import os
import sys
import tempfile
import threading

sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

sys.stdout = sys.__stdout__
sys.stderr = sys.__stderr__

TMP = tempfile.mkdtemp(prefix="db_mt_test_")
db.CONFIG_PATH = os.path.join(TMP, "config.json")
db.SESSIONS_DIR = os.path.join(TMP, "_sessions")
db.WORK_DIR = TMP
os.makedirs(db.WORK_DIR, exist_ok=True)

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------- 1. 历史内容归一 ----------
check("纯文本原样", db._history_content({"content": "你好"}) == "你好")
multi = {"content": [{"type": "text", "text": "看看这张图"},
                     {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}}]}
h = db._history_content(multi)
check("图片只留数量", "看看这张图" in h and "1 张图片" in h, h)

# ---------- 2. final 进 history ----------
tid0 = db._new_task()
db._emit(tid0, "final", text="第一次回答")
check("final 写入 history", db.TASKS[tid0]["history"] == [{"role": "assistant", "content": "第一次回答"}],
      db.TASKS[tid0]["history"])

# ---------- 3. run_task 两轮带历史 ----------
calls = []


def fake_chat(messages, model=None, **kw):
    calls.append(json.loads(json.dumps(messages, ensure_ascii=False)))
    return {"content": "", "thinking": "",
            "tool_calls": [{"id": "call_1", "type": "function",
                            "function": {"name": "finish",
                                         "arguments": json.dumps({"answer": "第%d轮回答" % len(calls)})}}]}


db.chat = fake_chat
db._load_mcp = lambda tid: None

tid = db._new_task()
db.run_task(tid, "第一句", "fake-model")
check("第一轮只有 system+1 条 user", len(calls[0]) == 2 and calls[0][1]["role"] == "user",
      [m.get("role") for m in calls[0]])
check("第一轮答复进 history",
      [x["role"] for x in db.TASKS[tid]["history"]] == ["user", "assistant"], db.TASKS[tid]["history"])

db.run_task(tid, "第二句", "fake-model")
second = calls[1]
roles = [m.get("role") for m in second]
check("第二轮消息顺序 system/user/assistant/user", roles == ["system", "user", "assistant", "user"], roles)
check("第二轮带上一句原文", any("第一句" in str(m.get("content")) for m in second), second)
check("第二轮带上一轮答复", any("第1轮回答" in str(m.get("content")) for m in second), second)
check("最后一轮是本次输入", "第二句" in str(second[-1].get("content")), second[-1])
check("history 现在 4 条", len(db.TASKS[tid]["history"]) == 4, db.TASKS[tid]["history"])

# ---------- 4. 落盘 / 读回 ----------
db._save_session(tid)
path = os.path.join(db.SESSIONS_DIR, tid + ".json")
data = json.load(open(path, encoding="utf-8"))
check("会话文件带 history", len(data.get("history") or []) == 4, data.get("history"))
loaded = db.Api().load_session(tid)
check("读回 history 一致", len(loaded.get("history") or []) == 4)

# ---------- 5. send 复用 / 拒绝 / 新建 ----------
started = []
db._run_task_threaded = lambda tid, *a, **kw: started.append((tid, a[0] if a else ""))

db.TASKS[tid]["done"] = True
r = db.Api().send(tid, "第三句", "fake-model")
check("send 复用同一会话", r.get("task_id") == tid and r.get("continued") is True, r)
check("复用时不新起线程里的新 tid", started and started[-1][0] == tid, started)

db.TASKS[tid]["done"] = False
r2 = db.Api().send(tid, "插队", "fake-model")
check("会话在跑时拒绝发送", (not r2.get("task_id")) and "还在跑" in str(r2.get("error")), r2)

r3 = db.Api().send("", "新会话", "fake-model")
check("空 tid 新建会话", r3.get("task_id") and r3.get("continued") is False, r3)
check("新会话 tid 不同", r3.get("task_id") != tid)

# 从磁盘恢复的会话（模拟程序重启后继续聊）
db.TASKS.pop(tid, None)
r4 = db.Api().send(tid, "重启后继续", "fake-model")
check("磁盘会话可继续", r4.get("task_id") == tid and r4.get("continued") is True, r4)
check("恢复时 cursor 跳过旧事件", db.TASKS[tid]["cursor"] == len(db.TASKS[tid]["events"]),
      (db.TASKS[tid]["cursor"], len(db.TASKS[tid]["events"])))

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)