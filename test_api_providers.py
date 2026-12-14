# -*- coding: utf-8 -*-
"""API 接入（自定义 OpenAI 兼容服务）闭环测试。

覆盖：
1. 模型 id 拆分 / 端点拼接
2. 增删改查 + Key 掩码 + 留空不改 Key
3. 列表进下拉框（api_models）
4. 真实发请求：流式 SSE + Authorization 头
5. 非流式回退
6. 连通性测试（/v1/models）
"""
import json
import os
import sys
import threading
import tempfile
import http.server
import socketserver

sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

# deepbuddy 导入时会把 stdout/stderr 重定向到 _run.log，测试要把控制台抢回来
sys.stdout = sys.__stdout__
sys.stderr = sys.__stderr__

TMP = tempfile.mkdtemp(prefix="db_api_test_")
db.CONFIG_PATH = os.path.join(TMP, "config.json")

OK = []
FAIL = []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------------------------------------------------------------- 假 OpenAI 服务
class Handler(http.server.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.endswith("/v1/models"):
            Handler.seen.append(("GET", self.path, self.headers.get("Authorization")))
            return self._json({"data": [{"id": "fake-chat"}, {"id": "fake-reasoner"}]})
        self._json({"error": "no"}, 404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            payload = {}
        Handler.seen.append(("POST", self.path, self.headers.get("Authorization"), payload))
        if self.path.endswith("/v1/chat/completions"):
            if payload.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for piece in ("你好", "，我是", "假模型"):
                    chunk = {"choices": [{"delta": {"content": piece}}]}
                    self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            return self._json({"choices": [{"message": {"content": "非流式回答"}}],
                               "usage": {"prompt_tokens": 3, "completion_tokens": 2}})
        self._json({"error": "no"}, 404)


srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % PORT

# ---------------------------------------------------------------- 1. 拆分与端点
check("_api_split 正常", db._api_split("gpt-4o-mini#api:myprov") == ("gpt-4o-mini", "myprov"))
check("_api_split 非 API 模型", db._api_split("qwen.gguf#cpp") == ("qwen.gguf#cpp", ""))
check("_api_endpoint 普通", db._api_endpoint("https://api.deepseek.com") == "https://api.deepseek.com/v1/chat/completions")
check("_api_endpoint 带 /v1", db._api_endpoint("https://x.cn/v1/") == "https://x.cn/v1/chat/completions")
check("_api_endpoint 方舟 /api/v3",
      db._api_endpoint("https://ark.cn-beijing.volces.com/api/v3") ==
      "https://ark.cn-beijing.volces.com/api/v3/chat/completions")
check("_api_endpoint Coding Plan",
      db._api_endpoint("https://ark.cn-beijing.volces.com/api/coding/v3") ==
      "https://ark.cn-beijing.volces.com/api/coding/v3/chat/completions")
check("_api_models_endpoint 方舟",
      db._api_models_endpoint("https://ark.cn-beijing.volces.com/api/v3") ==
      "https://ark.cn-beijing.volces.com/api/v3/models")

# ---------------------------------------------------------------- 2. 增删改查
r = db.Api().api_provider_save({"name": "假服务", "base_url": BASE, "api_key": "sk-test-123456",
                                "models": "fake-chat, fake-reasoner"})
check("保存新接入", r.get("ok") and r.get("saved") == 2, r)
pid = r.get("id")
check("模型带后缀", ("fake-chat" + db.API_SUFFIX + pid) in (r.get("models") or []), r)

lst = db.Api().api_provider_list()
check("列表回 1 条", len(lst) == 1, lst)
check("Key 只回掩码", lst[0]["has_key"] and "sk-test-123456" not in json.dumps(lst), lst[0])

r2 = db.Api().api_provider_save({"id": pid, "name": "假服务改名", "base_url": BASE,
                                 "api_key": "", "models": ["fake-chat"]})
check("编辑时留空不改 Key", r2.get("ok") and db._api_provider(pid).get("api_key") == "sk-test-123456", r2)
check("改名生效", db._api_provider(pid).get("name") == "假服务改名")

# 恢复成两个模型，供后面路由测试用
db.Api().api_provider_save({"id": pid, "name": "假服务", "base_url": BASE,
                            "api_key": "sk-test-123456", "models": "fake-chat,fake-reasoner"})

check("api_models 进下拉框", sorted(db.api_models()) ==
      sorted(["fake-chat" + db.API_SUFFIX + pid, "fake-reasoner" + db.API_SUFFIX + pid]), db.api_models())
check("list_models 含 API 模型",
      ("fake-chat" + db.API_SUFFIX + pid) in db.Api().list_models()["models"])

# ---------------------------------------------------------------- 3. 真发请求（流式）
Handler.seen.clear()
out = db.chat([{"role": "user", "content": "hi"}], model="fake-chat" + db.API_SUFFIX + pid)
check("流式内容拼接", out.get("content") == "你好，我是假模型", out)
auth = [s for s in Handler.seen if s[0] == "POST"][0][2]
check("带 Authorization", auth == "Bearer sk-test-123456", auth)

# ---------------------------------------------------------------- 4. 连通性测试
t = db.Api().api_provider_test({"id": pid})
check("测试连通拿模型列表", t.get("ok") and t.get("models") == ["fake-chat", "fake-reasoner"], t)

# ---------------------------------------------------------------- 4b. 拉取模型清单（添加提供商时勾选）
fm = db.Api().api_provider_fetch_models({"id": pid})
check("fetch_models 返回全量清单", fm.get("ok") and fm.get("models") == ["fake-chat", "fake-reasoner"], fm)
fm2 = db.Api().api_provider_fetch_models({"base_url": BASE, "api_key": "sk-test-123456"})
check("fetch_models 支持未保存的地址", fm2.get("ok") and len(fm2.get("models") or []) == 2, fm2)
fm3 = db.Api().api_provider_fetch_models({"base_url": ""})
check("fetch_models 缺地址报错", (not fm3.get("ok")) and "地址" in (fm3.get("error") or ""), fm3)

# ---------------------------------------------------------------- 4c. preset / protocol 持久化
db.Api().api_provider_save({"id": pid, "name": "假模型", "base_url": BASE,
                            "api_key": "", "preset": "deepseek", "models": "fake-chat,fake-reasoner"})
row = [x for x in db.Api().api_provider_list() if x["id"] == pid][0]
check("preset 回显", row.get("preset") == "deepseek", row)
check("protocol 默认 openai", row.get("protocol") == "openai", row)

# ---------------------------------------------------------------- 5. 非流式回退
class NoStream(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        body = json.dumps({"choices": [{"message": {"content": "非流式回答"}}]}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

srv2 = socketserver.TCPServer(("127.0.0.1", 0), NoStream)
PORT2 = srv2.server_address[1]
threading.Thread(target=srv2.serve_forever, daemon=True).start()
b = db.Api().api_provider_save({"name": "无流式", "base_url": "http://127.0.0.1:%d" % PORT2,
                                "api_key": "", "models": "plain"})
pid2 = b["id"]
out2 = db.chat([{"role": "user", "content": "hi"}], model="plain" + db.API_SUFFIX + pid2)
check("非流式回退", out2.get("content") == "非流式回答", out2)

# ---------------------------------------------------------------- 6. 上下文默认值
check("API 模型默认上下文 64k", db._ctx_for_model("x" + db.API_SUFFIX + pid) == 65536,
      db._ctx_for_model("x" + db.API_SUFFIX + pid))

# ---------------------------------------------------------------- 6b. DeepSeek V4.1 Flash
ARK_ID = "deepseek-v4-1-flash-economy-261017"
check("识别官方 Flash 名", db._is_ds_flash("deepseek-flash"))
check("识别方舟 Flash 名", db._is_ds_flash(ARK_ID), ARK_ID)
check("Flash 默认 1M 上下文", db._default_ctx(ARK_ID + db.API_SUFFIX + pid) == 1000000,
      db._default_ctx(ARK_ID + db.API_SUFFIX + pid))
check("Flash 输出上限兜到 32k", db._api_output_cap(ARK_ID, 3000) == 32768, db._api_output_cap(ARK_ID, 3000))
check("普通模型不改输出上限", db._api_output_cap("gpt-4o-mini", 3000) == 3000)

ds = db.Api().api_provider_save({"name": "方舟 Flash", "base_url": BASE, "api_key": "ark-test",
                                 "models": ARK_ID, "reasoning": ""})
dsid = ds["id"]
pl = db._api_payload([{"role": "user", "content": "hi"}], ARK_ID, dsid, tools=[{"type": "function"}])
check("Agent 请求自动拉满思考", pl.get("reasoning_effort") == "max", pl.get("reasoning_effort"))
check("Flash 请求体 max_tokens 至少 32k", pl.get("max_tokens") == 32768, pl.get("max_tokens"))

db.Api().api_provider_save({"id": dsid, "name": "方舟 Flash", "base_url": BASE, "api_key": "",
                            "models": ARK_ID, "reasoning": "disabled"})
pl2 = db._api_payload([{"role": "user", "content": "hi"}], ARK_ID, dsid)
check("可显式关闭思考", pl2.get("thinking") == {"type": "disabled"}, pl2)
check("关闭思考时不带 reasoning_effort", "reasoning_effort" not in pl2, pl2)

db.Api().api_provider_save({"id": dsid, "name": "方舟 Flash", "base_url": BASE, "api_key": "",
                            "models": ARK_ID, "reasoning": "max"})
check("reasoning 回显", [x for x in db.Api().api_provider_list() if x["id"] == dsid][0].get("reasoning") == "max")
db.Api().api_provider_delete(dsid)

# ---------------------------------------------------------------- 6b-2. Flash 视觉消息格式
try:
    from PIL import Image
    img_path = os.path.join(TMP, "tiny.jpg")
    Image.new("RGB", (4, 4), (200, 30, 30)).save(img_path, "JPEG")
except Exception:
    img_path = os.path.join(TMP, "tiny.jpg")
    with open(img_path, "wb") as f:
        f.write(b"\xff\xd8\xff\xd9")
msg, names = db._compose_user_turn("看看这张图", [{"path": img_path, "kind": "image"}],
                                   "deepseek-v4.1-flash" + db.API_SUFFIX + "volc")
parts = msg.get("content")
check("Flash 识别为视觉模型", db._model_sees_images("deepseek-v4.1-flash" + db.API_SUFFIX + "volc"))
check("图片转 OpenAI image_url", isinstance(parts, list) and
      parts[0].get("type") == "text" and
      parts[1].get("type") == "image_url" and
      parts[1].get("image_url", {}).get("url", "").startswith("data:image/jpeg;base64,"),
      parts if not isinstance(parts, list) else [p.get("type") for p in parts])

# ---------------------------------------------------------------- 6c. 端点不认 reasoning_effort 时自动摘参重试
class ReasoningStrict(http.server.BaseHTTPRequestHandler):
    hits = 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        ReasoningStrict.hits += 1
        n = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        if "reasoning_effort" in payload or "thinking" in payload:
            body = json.dumps({"error": {"message": "unsupported parameter: reasoning_effort"}}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ("摘参", "后正常"):
                chunk = {"choices": [{"delta": {"content": piece}}]}
                self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        body = json.dumps({"choices": [{"message": {"content": "摘参后正常"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

srv3 = socketserver.TCPServer(("127.0.0.1", 0), ReasoningStrict)
threading.Thread(target=srv3.serve_forever, daemon=True).start()
p3 = db.Api().api_provider_save({"name": "严格端点", "base_url": "http://127.0.0.1:%d" % srv3.server_address[1],
                                 "api_key": "", "models": "deepseek-flash", "reasoning": "max"})
out3 = db.chat([{"role": "user", "content": "hi"}], model="deepseek-flash" + db.API_SUFFIX + p3["id"])
check("400 时自动摘掉思考参数重试", out3.get("content") == "摘参后正常", out3)
check("确实重试了一次", ReasoningStrict.hits == 2, ReasoningStrict.hits)
srv3.shutdown()

# ---------------------------------------------------------------- 6d. 方舟 /api/v3 路径 + 请求参数
class FakeArk(http.server.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        FakeArk.seen.append((self.path, self.headers.get("Authorization"), payload))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in ("方舟", "通了"):
            chunk = {"choices": [{"delta": {"content": piece}}]}
            self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

srv4 = socketserver.TCPServer(("127.0.0.1", 0), FakeArk)
threading.Thread(target=srv4.serve_forever, daemon=True).start()
p4 = db.Api().api_provider_save({
    "name": "假方舟", "base_url": "http://127.0.0.1:%d/api/v3" % srv4.server_address[1],
    "api_key": "ark-test", "models": ARK_ID, "reasoning": ""}) 
out4 = db.chat([{"role": "user", "content": "hi"}],
               model=ARK_ID + db.API_SUFFIX + p4["id"],
               tools=[{"type": "function", "function": {"name": "t"}}])
path4, auth4, body4 = FakeArk.seen[0]
check("方舟请求打到 /api/v3/chat/completions", path4 == "/api/v3/chat/completions", path4)
check("方舟请求带 Bearer", auth4 == "Bearer ark-test", auth4)
check("方舟请求思考拉满", body4.get("reasoning_effort") == "max", body4.get("reasoning_effort"))
check("方舟请求 max_tokens 兜底", body4.get("max_tokens") == 32768, body4.get("max_tokens"))
check("方舟流式内容拼接", out4.get("content") == "方舟通了", out4)
srv4.shutdown()

# ---------------------------------------------------------------- 7. 删除并清理上下文
db.Api().set_model_ctx("fake-chat" + db.API_SUFFIX + pid, 32768)
d = db.Api().api_provider_delete(pid)
check("删除接入", d.get("ok"), d)
check("删除后模型不再出现", not any("fake-chat" in m for m in db.api_models()))
check("删除后上下文键清掉", ("fake-chat" + db.API_SUFFIX + pid) not in (db._load_cfg().get("model_contexts") or {}))

# ---------------------------------------------------------------- 8. 参数校验
bad1 = db.Api().api_provider_save({"name": "", "base_url": BASE, "models": "x"})
bad2 = db.Api().api_provider_save({"name": "x", "base_url": "ftp://a", "models": "x"})
bad3 = db.Api().api_provider_save({"name": "x", "base_url": BASE, "models": ""})
check("空名/坏协议/空模型都报错", (not bad1["ok"]) and (not bad2["ok"]) and (not bad3["ok"]), (bad1, bad2, bad3))

srv.shutdown()
srv2.shutdown()
print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)
