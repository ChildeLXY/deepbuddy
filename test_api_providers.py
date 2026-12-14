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