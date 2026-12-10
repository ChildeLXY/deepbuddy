# -*- coding: utf-8 -*-
"""DeepBuddy 插件网关：在本机 11436 端口提供 Ollama 协议。

DeepBuddy 只认 Ollama / OpenAI 两种协议，所以三个反代插件统一在这里
翻译成 Ollama 的 /api/tags 与 /api/chat。模型名前缀决定走哪个插件：
  wb/<id>   WorkBuddy
  db/<id>   豆包
  free/<id> 免费模型
"""

import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from plugins.workbuddy import WorkBuddyPlugin  # noqa: E402
from plugins.doubao import DoubaoPlugin  # noqa: E402
from plugins.base import PluginError, state_path  # noqa: E402

HOST = "127.0.0.1"
PORT = 11436
LOG_FILE = state_path("gateway.log")

PLUGINS = {
    "wb": WorkBuddyPlugin(),
    "db": DoubaoPlugin(),
}


def log(msg):
    try:
        if os.path.exists(LOG_FILE) and os.path.getsize(LOG_FILE) > 2 * 1024 * 1024:
            os.replace(LOG_FILE, LOG_FILE + ".1")
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def all_models():
    out = []
    for prefix, plugin in PLUGINS.items():
        try:
            rows = plugin.models()
        except Exception as e:
            log("models %s failed: %s" % (prefix, e))
            rows = []
        for m in rows:
            name = "%s/%s" % (prefix, m["id"])
            out.append({
                "name": name,
                "model": name,
                "modified_at": "2026-01-01T00:00:00Z",
                "size": 0,
                "digest": "plugin-model",
                "details": {
                    "parent_model": "",
                    "format": "plugin",
                    "family": m.get("name") or prefix,
                    "families": [prefix],
                    "parameter_size": "%dk" % (int(m.get("ctx") or 0) // 1000),
                    "quantization_level": "remote",
                },
                "plugin_meta": m,
            })
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/health":
            status = {}
            for prefix, pl in PLUGINS.items():
                try:
                    status[prefix] = pl.status()
                except Exception as e:
                    status[prefix] = {"ok": False, "error": str(e)}
            self._send(200, {"ok": True, "plugins": status})
            return
        if p == "/api/tags":
            self._send(200, {"models": all_models()})
            return
        if p == "/api/version":
            self._send(200, {"version": "0.1.0-deepbuddy-plugins"})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        p = self.path.split("?")[0]
        if p not in ("/api/chat", "/api/show"):
            self._send(404, {"error": "not found"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8", "ignore") or "{}")
        except Exception as e:
            self._send(400, {"error": "bad json: %s" % e})
            return
        if p == "/api/show":
            self._send(200, {"modelfile": "", "parameters": ""})
            return
        model = str(body.get("model") or "")
        if "/" in model:
            prefix, real = model.split("/", 1)
        else:
            prefix, real = "", model
        if real.endswith("#plugin"):
            real = real[: -len("#plugin")]
        plugin = PLUGINS.get(prefix)
        if plugin is None:
            self._send(404, {"error": "unknown plugin model: %s" % model})
            return
        messages = body.get("messages") or []
        options = body.get("options") or {}
        tools = body.get("tools") or None
        started = time.time()
        try:
            out = plugin.chat(
                messages, real,
                tools=tools,
                num_predict=int(options.get("num_predict") or 3000),
                temperature=options.get("temperature", 0.2),
            )
            out = out or {}
            calls = out.get("tool_calls") or []
            for i, c in enumerate(calls):
                c["index"] = i
                c.setdefault("type", "function")
            msg = {
                "role": "assistant",
                "content": out.get("content") or "",
                "thinking": out.get("thinking") or "",
            }
            if calls:
                msg["tool_calls"] = calls
            log("%s/%s ok %.1fs content=%d think=%d calls=%d" % (
                prefix, real, time.time() - started, len(msg["content"]),
                len(msg.get("thinking") or ""), len(calls)))
            payload = {"model": model, "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "message": msg, "done": True,
                       "prompt_eval_count": 0, "eval_count": 0}
            self._send(200, payload)
        except PluginError as e:
            log("%s/%s plugin error: %s %s" % (prefix, real, e.message, e.body[:300]))
            msg = "[%s] %s" % (plugin.label, e.message)
            self._send(200, {"model": model, "message": {"role": "assistant", "content": msg},
                             "done": True, "error": e.message})
        except Exception as e:
            log("%s/%s crash: %s\n%s" % (prefix, real, e, traceback.format_exc()))
            self._send(200, {"model": model,
                             "message": {"role": "assistant", "content": "[插件异常] %s" % e},
                             "done": True, "error": str(e)})


def main():
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    log("gateway started on %s:%d" % (HOST, PORT))
    server.serve_forever()


if __name__ == "__main__":
    main()
