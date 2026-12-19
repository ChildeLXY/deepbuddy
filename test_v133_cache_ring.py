# -*- coding: utf-8 -*-
"""V1.3.3 缓存命中圆环回归（V1.3.4 版本号同步）：usage 解析、流式 usage 统计、前端圆环接线与版本号。"""
import json
import sys

_out, _err = sys.stdout, sys.stderr
from pathlib import Path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import deepbuddy as db

sys.stdout, sys.stderr = _out, _err

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------- 1. 版本号 ----------
check("预览版版本为 1.5.0-preview", db.APP_VERSION == "1.5.0-preview", db.APP_VERSION)

# ---------- 2. usage 解析：火山方舟 / DeepSeek / 通用 OpenAI ----------
check("火山方舟 cached_tokens 解析",
      db._parse_usage_numbers({"prompt_tokens": 1955, "completion_tokens": 3,
                               "prompt_tokens_details": {"cached_tokens": 1920}}) == (1955, 3, 1920))
check("DeepSeek prompt_cache_hit_tokens 解析",
      db._parse_usage_numbers({"prompt_cache_hit_tokens": 800, "prompt_cache_miss_tokens": 200,
                               "completion_tokens": 5}) == (1000, 5, 800))
check("input/output_tokens 命名兼容",
      db._parse_usage_numbers({"input_tokens": 500, "output_tokens": 9,
                               "input_tokens_details": {"cached_tokens": 300}}) == (500, 9, 300))
check("cached 超过 prompt 时封顶",
      db._parse_usage_numbers({"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 999}}) == (100, 0, 100))
check("空 usage 返回 None", db._parse_usage_numbers({}) is None)

# ---------- 3. 累计统计与百分比 ----------
db._reset_usage_stats()
db._record_usage({"prompt_tokens": 1955, "completion_tokens": 3,
                  "prompt_tokens_details": {"cached_tokens": 1920}})
db._record_usage({"prompt_cache_hit_tokens": 500, "prompt_cache_miss_tokens": 500,
                  "completion_tokens": 10})
s = db._usage_stats()
check("累计 2 次调用", s["calls"] == 2, s)
check("累计输入 token", s["prompt_tokens"] == 2955, s)
check("累计缓存命中 token", s["cached_tokens"] == 2420, s)
check("累计输出 token", s["completion_tokens"] == 13, s)
check("命中率 = cached / prompt", abs(s["cache_hit_pct"] - 81.9) < 0.05, s)
check("Api.usage_stats 暴露同口径数据", db.Api().usage_stats().get("prompt_tokens") == 2955)

# ---------- 4. 流式请求带 stream_options 且读取末尾 usage ----------
class FakeResp:
    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __iter__(self):
        return iter(self.lines)


class FakeOpener:
    def __init__(self, lines):
        self.lines = lines
        self.body = None

    def open(self, req, timeout=0):
        self.body = json.loads(req.data.decode("utf-8"))
        return FakeResp(self.lines)


db._reset_usage_stats()
opener = FakeOpener([
    b'data: {"choices":[{"delta":{"content":"\xe6\x94\xb6\xe5\x88\xb0"}}]}\n',
    b'data: {"choices":[{"delta":{}}],"usage":{"prompt_tokens":2195,"completion_tokens":2,"prompt_tokens_details":{"cached_tokens":2176}}}\n',
    b'data: [DONE]\n',
])
content, thinking, calls = db._stream_chat(
    "https://example.invalid/v1/chat/completions",
    {"model": "m", "messages": []}, opener, 30, None, "openai",
    headers={"Authorization": "Bearer test"}, include_usage=True)
check("流式正文正常返回", content == "收到", content)
check("流式请求附带 include_usage", opener.body.get("stream_options") == {"include_usage": True}, opener.body)
check("流式末尾 usage 计入统计", db._usage_stats()["cached_tokens"] == 2176, db._usage_stats())

# ---------- 5. Api.poll 带 usage、run_task 开始清零 ----------
tid = db._new_task()
db._begin_turn(db.TASKS[tid], "model-test")
db._TL.tid = tid
db._record_usage({"prompt_tokens": 11, "completion_tokens": 2})
check("poll 返回本轮 usage", db.Api().poll(tid)["usage"]["prompt_tokens"] == 11)
db._begin_turn(db.TASKS[tid], "model-test")
check("新一轮清零", db.Api().poll(tid)["usage"]["calls"] == 0)
db._TL.tid = None

# ---------- 6. 前端圆环接线 ----------
html = (ROOT / "ui.html").read_text(encoding="utf-8")
for token in ('id="cacheRing"', 'id="cacheArc"', 'id="cachePct"', "updateCacheRing",
              "refreshUsageStats", "usage_stats", ".cache-ring", "cache_hit_pct"):
    check("UI 含 " + token, token in html)
# updateCacheRing 不出现错字占位：前端调用的就是定义的名字
check("前端定义并调用 updateCacheRing", "function updateCacheRing(" in html and "updateCacheRing(" in html)
check("send 时清零缓存圈", "updateCacheRing({calls:0,prompt_tokens:0" in html)
check("poll 时刷新缓存圈", "if(r.usage) updateCacheRing(r.usage);" in html)
check("版本展示为 v1.5.0-preview", 'id="avText">v1.5.0-preview' in html and "_appVersion='1.5.0-preview'" in html)

print("\nRESULT pass=%d fail=%d" % (len(OK), len(FAIL)))
if FAIL:
    print("FAILED:", "; ".join(FAIL))
sys.exit(1 if FAIL else 0)
