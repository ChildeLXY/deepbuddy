# -*- coding: utf-8 -*-
"""Harness 对齐测试（v1.1.4）

覆盖本次与 DSH 对齐的四件事：
1. DeepSeek 采样参数：temperature=1.0 / top_p=0.95（DSH 基准口径），可被提供商覆盖
2. 超长工具结果落盘（spill）：剪枝后仍能拿回全文
3. spill 文件按数量回收，不会无限堆
4. 上下文裁剪带上「已做过什么」的动作摘要，不再只丢一句省略
"""
import os
import sys
import tempfile

sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db
import ctx_budget

sys.stdout = sys.__stdout__
sys.stderr = sys.__stderr__

TMP = tempfile.mkdtemp(prefix="db_parity_")
db.CONFIG_PATH = os.path.join(TMP, "config.json")
db.SPILL_DIR = os.path.join(TMP, "spill")

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def provider(**kw):
    p = {"id": "volc", "name": "火山", "base_url": "https://ark.cn-beijing.volces.com/api/plan/v3",
         "api_key": "ark-test", "models": [{"id": "deepseek-v4.1-flash-economy"}]}
    p.update(kw)
    db._api_providers = lambda: [p]
    return p


# 1. 默认采样参数
provider()
pl = db._api_payload([{"role": "user", "content": "hi"}],
                     "deepseek-v4.1-flash-economy", "volc")
check("DeepSeek 默认 temperature=1.0", pl.get("temperature") == 1.0, pl.get("temperature"))
check("DeepSeek 默认 top_p=0.95", pl.get("top_p") == 0.95, pl.get("top_p"))

# 2. 非 DeepSeek 仍是 0.2，且不塞 top_p
pl2 = db._api_payload([{"role": "user", "content": "hi"}], "gpt-4o-mini", "volc")
check("非 DeepSeek 保持 0.2", pl2.get("temperature") == 0.2, pl2.get("temperature"))
check("非 DeepSeek 不带 top_p", "top_p" not in pl2, pl2.get("top_p"))

# 3. 提供商显式覆盖
provider(temperature=0.3, top_p=0.8)
pl3 = db._api_payload([{"role": "user", "content": "hi"}],
                      "deepseek-v4.1-flash-economy", "volc")
check("提供商可覆盖 temperature", pl3.get("temperature") == 0.3, pl3.get("temperature"))
check("提供商可覆盖 top_p", pl3.get("top_p") == 0.8, pl3.get("top_p"))

# 4. 超长结果落盘
big = "LINE-%05d " % 0 + ("A" * 120 + "\n")
big = "".join("LINE-%05d %s\n" % (i, "A" * 120) for i in range(400))
path_box = {}


def fake_spill(tool, text):
    path = os.path.join(db.SPILL_DIR, "x_%s.txt" % tool)
    os.makedirs(db.SPILL_DIR, exist_ok=True)
    open(path, "w", encoding="utf-8").write(text)
    path_box["p"] = path
    return path


_real_spill = db._spill_write
db._spill_write = fake_spill
body = db._fit_tool_result("tid", "read_file", big)
db._spill_write = _real_spill

check("超长结果被剪枝", len(body) < len(big), "%d < %d" % (len(body), len(big)))
check("剪枝后给回 spill 路径", "x_read_file.txt" in body, body[-120:])
check("spill 文件内容完整", os.path.exists(path_box.get("p", "")) and
      len(open(path_box["p"], encoding="utf-8").read()) == len(big))

short = "ok\n"
check("短结果不落盘", db._fit_tool_result("tid", "read_file", short) == short)

# 5. spill 回收
db.SPILL_DIR = os.path.join(TMP, "spill_gc")
db.SPILL_KEEP = 5
for i in range(12):
    db._spill_write("t", "x" * (i + 1))
left = os.listdir(db.SPILL_DIR)
check("spill 只保留最近 N 个", len(left) <= 5, len(left))

# 6. 动作摘要
msgs = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "task"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": "write_file",
                                                     "arguments": '{"path": "a.py"}'}}]},
    {"role": "tool", "tool_call_id": "1", "name": "write_file", "content": "已写入 a.py"},
    {"role": "assistant", "content": "改好了"},
]
dg = ctx_budget._action_digest(msgs)
check("动作摘要包含工具名与参数", "write_file" in dg and "a.py" in dg, dg)
check("动作摘要包含结果", "已写入" in dg, dg)

# 7. 触发裁剪时摘要进入提示
long_msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
for i in range(60):
    long_msgs.append({"role": "assistant", "content": "", "tool_calls": [
        {"id": str(i), "type": "function",
         "function": {"name": "read_file", "arguments": '{"path": "f%d.txt"}' % i}}]})
    long_msgs.append({"role": "tool", "tool_call_id": str(i), "name": "read_file",
                      "content": "X" * 3000})
trimmed = ctx_budget.trim_messages(long_msgs, budget_tokens=4000, model="x")
joined = "".join(str(m.get("content") or "") for m in trimmed)
check("裁剪后仍保留任务开头", trimmed[1].get("content") == "u")
check("裁剪提示带动作摘要", "已做过的事" in joined and "read_file" in joined, joined[:200])
check("裁剪后工具消息仍成对", all(
    (m.get("role") != "tool") or any(
        (c.get("id") == m.get("tool_call_id"))
        for prev in trimmed[:trimmed.index(m)]
        for c in (prev.get("tool_calls") or []))
    for m in trimmed if m.get("role") == "tool"))

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)