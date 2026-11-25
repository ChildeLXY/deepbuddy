# -*- coding: utf-8 -*-
"""
MCP HTTP 传输测试（Streamable HTTP + SSE）
==========================================
直接运行：python test_mcp_http.py

起一个本地 HTTP 服务器模拟 MCP：initialize 返回 JSON + Mcp-Session-Id，
tools/list 与 tools/call 故意用 SSE 返回（把两种响应形状都走到），
再验 500 / 401 这种失败会不会被翻译成人话。
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402,F401  （只为保持与其他测试一致的导入方式，顺便验不冲突）
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

import mcp_client  # noqa: E402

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


TOOLS = [
    {"name": "echo", "description": "回声",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                     "required": ["text"]},
     "annotations": {"readOnlyHint": True}},
    {"name": "boom", "description": "报错",
     "inputSchema": {"type": "object", "properties": {}}},
]

SEEN = []
REPLIES = []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _json(self, obj, code=200, extra=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, obj):
        payload = ("event: message\n"
                   "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        """GET 长连接：先推 list_changed，再发一个 sampling 反向请求等客户端回。"""
        SEEN.append({"path": self.path, "method": "GET",
                     "sid": self.headers.get("Mcp-Session-Id"),
                     "accept": self.headers.get("Accept")})
        payload = ('event: message\n'
                   'data: {"jsonrpc":"2.0","method":"notifications/tools/list_changed"}\n\n'
                   'event: message\n'
                   'data: {"jsonrpc":"2.0","id":"srv-http-1",'
                   '"method":"sampling/createMessage",'
                   '"params":{"messages":[{"role":"user","content":"hi"}],"maxTokens":20}}\n\n'
                   ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        try:
            msg = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            msg = {}
        sid = self.headers.get("Mcp-Session-Id")
        SEEN.append({"path": self.path, "method": msg.get("method"), "sid": sid,
                     "accept": self.headers.get("Accept")})

        if self.path == "/bad":
            self._json({"error": "boom"}, code=500)
            return
        if self.path == "/auth":
            self._json({"error": "no token"}, code=401)
            return
        if msg.get("id") == "srv-http-1" and not msg.get("method"):
            REPLIES.append(msg.get("result") or {})
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if "id" not in msg:          # 通知：202 无内容
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        mid = msg["id"]
        m = msg.get("method")
        if m == "initialize":
            self._json({"jsonrpc": "2.0", "id": mid,
                        "result": {"protocolVersion": "2024-11-05",
                                   "capabilities": {"tools": {}},
                                   "serverInfo": {"name": "httpfake", "version": "1"}}},
                       extra={"Mcp-Session-Id": "sess-abc"})
        elif m == "tools/list":
            self._sse({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
        elif m == "tools/call":
            p = msg.get("params") or {}
            if p.get("name") == "echo":
                self._sse({"jsonrpc": "2.0", "id": mid, "result": {
                    "content": [{"type": "text",
                                 "text": "HTTP:" + str((p.get("arguments") or {}).get("text"))}]}})
            elif p.get("name") == "boom":
                self._sse({"jsonrpc": "2.0", "id": mid, "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": "炸了"}]}})
            else:
                self._json({"jsonrpc": "2.0", "id": mid,
                            "error": {"code": -32601, "message": "no tool"}})
        else:
            self._json({"jsonrpc": "2.0", "id": mid,
                        "error": {"code": -32601, "message": "no method"}})


def main():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    url = "http://127.0.0.1:%d/mcp" % port

    print("A. 握手：JSON 响应 + 会话 id")
    s = mcp_client.McpHttpServer("h", url, timeout=6)
    s.start()
    check(s.session_id == "sess-abc", "从响应头拿到 Mcp-Session-Id")
    check(s.info and s.info.get("name") == "httpfake", "拿到 serverInfo")
    check(any(x["method"] == "notifications/initialized" for x in SEEN),
          "握手后发了 initialized 通知")
    check(SEEN[0]["accept"] and "text/event-stream" in SEEN[0]["accept"],
          "请求 Accept 同时声明 JSON 与 SSE")

    print("B. SSE 响应也能读")
    tools = s.list_tools()
    check([x["name"] for x in tools] == ["echo", "boom"], "SSE 里解析出工具列表")
    check(SEEN[-1]["sid"] == "sess-abc", "后续请求带上会话 id")

    print("B2. GET 长连接收服务端通知与反向请求")
    s.attach_handlers(sampling=lambda p: {"role": "assistant",
                                          "content": {"type": "text",
                                                      "text": "HTTP采样"}})
    s.start_stream()
    deadline = time.time() + 3
    while time.time() < deadline and (not s.changed or not REPLIES):
        time.sleep(0.05)
    check(s.changed is True, "收到 notifications/tools/list_changed")
    check("notifications/tools/list_changed" in s.notifications, "通知被记下来")
    check(any(x["method"] == "GET" and x["sid"] == "sess-abc" for x in SEEN),
          "GET 带上了会话 id")
    check(REPLIES and (REPLIES[0].get("content") or {}).get("text") == "HTTP采样",
          "GET 上的 sampling 请求被客户端 POST 回去")

    print("C. 调用与错误")
    check(s.call_tool("echo", {"text": "你好"}) == "HTTP:你好", "SSE 调用返回文本")
    check(s.call_tool("boom", {}) == "MCP 工具返回错误：炸了", "isError 被标出")
    try:
        s.call_tool("nope", {})
        check(False, "未知工具应报错")
    except mcp_client.McpError as e:
        check("no tool" in str(e), "错误消息透传")

    print("D. HTTP 状态码翻译成人话")
    bad = mcp_client.McpHttpServer("bad", "http://127.0.0.1:%d/bad" % port)
    try:
        bad.request("tools/list", {})
        check(False, "500 应抛错")
    except mcp_client.McpError as e:
        check("HTTP 500" in str(e) and "boom" in str(e), "5xx 带状态码与响应体")
    bad.close()
    auth = mcp_client.McpHttpServer("auth", "http://127.0.0.1:%d/auth" % port)
    try:
        auth.start()
        check(False, "401 应抛错")
    except mcp_client.McpError as e:
        check("HTTP 401" in str(e), "401 明确报出来（不会静默当作空工具）")
    auth.close()
    s.close()
    check(not s.alive(), "close 之后不再是 alive")

    print("E. Manager 自动按 url 选传输")
    mgr = mcp_client.McpManager({"h": {"url": url, "timeout": 6}})
    try:
        got = mgr.tools()
        check([x["tool"] for x in got] == ["echo", "boom"], "manager 走 HTTP 也能列出工具")
        check(got[0]["read_only"] is True and got[1]["read_only"] is False,
              "HTTP 传输同样认 readOnlyHint")
        check(mgr.call("mcp__h__echo", {"text": "x"}) == "HTTP:x", "manager 调用 HTTP 工具")
        check(isinstance(mgr.servers["h"], mcp_client.McpHttpServer), "选的是 HTTP 实现")
    finally:
        mgr.close_all()

    print("F. SSE 解析器")
    multi = ('data: {"jsonrpc":"2.0","id":1,"result":{}}\n\n'
             'data: {"jsonrpc":"2.0",\ndata: "id":2,"result":{}}\n\n')
    msgs = mcp_client._parse_sse(multi)
    check(len(msgs) == 2, "一段响应里多条事件都能拆出来")
    check(msgs[1]["id"] == 2, "跨行 data 能拼回一个 JSON")

    srv.shutdown()
    print("\n================================")
    print("MCP HTTP 测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
