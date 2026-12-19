# -*- coding: utf-8 -*-
"""
mcp_client —— 最小可用的 MCP 客户端（P1，stdio 传输）
====================================================
DeepBuddy 自己的工具永远是手写的那十几个。MCP（Model Context Protocol）是
外部工具生态的入口：只要在 ``config.json`` 里登记服务器，它的工具就会以
``mcp__<服务器>__<工具>`` 的名字出现在 schema 里，模型照常调用，由本模块转发。

实现范围（刻意只做「够用」的部分，不做全家桶）：
- 传输：stdio，按行分隔的 JSON-RPC 2.0（MCP 规范里的 stdio 就是这个形状）
- 握手：``initialize`` → ``notifications/initialized``
- 能力：``tools/list``、``tools/call``
- 不做：resources、prompts、sampling、HTTP/SSE 传输、OAuth

为什么要有读线程：Windows 上 ``select`` 不能用在管道上，同步 read 一旦服务器
不吐字就会永久卡死整个任务。这里用「读线程 + 每个请求一个队列 + 超时」，
服务器卡住时只会让这一次调用超时，不会拖死 agent 循环。
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

__all__ = ["MCP_PREFIX", "McpError", "McpServer", "McpHttpServer", "McpManager",
           "full_name", "parse_full_name", "schema_from_mcp"]

MCP_PREFIX = "mcp__"
PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT = 30
CALL_TIMEOUT = 180


class McpError(Exception):
    """MCP 调用失败（服务器没起来 / 超时 / 协议错 / 工具返回错误）。"""


def _sanitize(s):
    """名字里只留 [A-Za-z0-9_-]；中文服务器名转成拼音不现实，直接丢字符。"""
    out = "".join(c for c in str(s) if c.isalnum() or c in "_-")
    return out or "srv"


def full_name(server, tool):
    return "%s%s__%s" % (MCP_PREFIX, _sanitize(server), _sanitize(tool))


def parse_full_name(name):
    """→ (server, tool)；不是 MCP 名字返回 (None, None)。"""
    if not str(name).startswith(MCP_PREFIX):
        return None, None
    rest = str(name)[len(MCP_PREFIX):]
    if "__" not in rest:
        return None, None
    server, tool = rest.split("__", 1)
    return server, tool


def schema_from_mcp(name, description, input_schema):
    """MCP 的 inputSchema 本身就是 JSON Schema，补上 function 外壳即可。"""
    params = input_schema if isinstance(input_schema, dict) else {}
    if params.get("type") != "object":
        params = {"type": "object", "properties": {}}
    return {"type": "function",
            "function": {"name": name,
                         "description": (description or name)[:400],
                         "parameters": params}}


def _resource_list_text(res):
    items = (res or {}).get("resources") if isinstance(res, dict) else None
    if not isinstance(items, list) or not items:
        return ("（服务器没有列出资源；如果你知道 file:// 之类的 uri，"
                "可以直接用 read_resource 读）")
    rows = []
    for r in items[:50]:
        if not isinstance(r, dict):
            continue
        rows.append("- %s（%s，%s）" % (r.get("uri"), r.get("name") or "未命名",
                                       r.get("mimeType") or "未知类型"))
    return "资源 %d 个：\n%s" % (len(items), "\n".join(rows))


def _resource_read_text(res):
    contents = (res or {}).get("contents") if isinstance(res, dict) else None
    parts = []
    if isinstance(contents, list):
        for c in contents:
            if not isinstance(c, dict):
                continue
            if c.get("text") is not None:
                parts.append(str(c["text"]))
            elif c.get("blob") is not None:
                parts.append("[二进制资源 %s，%d 字节 base64]"
                             % (c.get("uri"), len(str(c["blob"]))))
    return "\n".join(parts) or "（资源没有可读内容）"


def _prompt_list_text(res):
    items = (res or {}).get("prompts") if isinstance(res, dict) else None
    if not isinstance(items, list) or not items:
        return "（这个服务器没有提供提示词模板）"
    rows = []
    for p in items[:50]:
        if not isinstance(p, dict):
            continue
        args = [a.get("name") for a in (p.get("arguments") or []) if isinstance(a, dict)]
        rows.append("- %s：%s%s" % (p.get("name"), (p.get("description") or "")[:80],
                                   "（参数：%s）" % "、".join(args) if args else ""))
    return "提示词模板 %d 个：\n%s" % (len(items), "\n".join(rows))


def _prompt_get_text(res):
    msgs = (res or {}).get("messages") if isinstance(res, dict) else None
    parts = []
    if isinstance(msgs, list):
        for m in msgs:
            if not isinstance(m, dict):
                continue
            c = m.get("content")
            if isinstance(c, dict) and c.get("text") is not None:
                parts.append(str(c["text"]))
    return "\n".join(parts) or "（模板没有渲染出内容）"


def _flatten_call_result(res):
    """tools/call 的 result → 给模型看的文本（两种传输共用）。"""
    parts = []
    is_error = bool(res.get("isError")) if isinstance(res, dict) else False
    content = res.get("content") if isinstance(res, dict) else None
    if isinstance(content, list):
        for c in content:
            if not isinstance(c, dict):
                continue
            t = c.get("type")
            if t == "text":
                parts.append(str(c.get("text") or ""))
            elif t == "image":
                parts.append("[图片：%s，%s 字节]" % (c.get("mimeType"),
                                                    len(str(c.get("data") or ""))))
            elif t == "resource":
                r = c.get("resource") or {}
                parts.append(str(r.get("text") or ("[资源 %s]" % r.get("uri"))))
    if not parts and isinstance(res, dict) and res.get("structuredContent"):
        parts.append(json.dumps(res["structuredContent"], ensure_ascii=False))
    text = "\n".join(p for p in parts if p).strip()
    if is_error:
        return "MCP 工具返回错误：" + (text or "（服务器没有给出原因）")
    return text or "（工具执行成功，无文本输出）"


class McpReverse(object):
    """服务器 → 客户端的反向请求（sampling / elicitation / roots/list / ping）。

    两种传输共用：子类只需实现 ``_reply(msg_id, result=None, error=None)``
    把自己的一侧写回去（stdio 写一行 JSON，HTTP 发 POST）。
    """

    def attach_handlers(self, sampling=None, elicit=None, roots=None):
        self.sampling_handler = sampling
        self.elicit_handler = elicit
        self.roots = list(roots or [])

    def _reverse_dispatch(self, msg):
        """收到「带 id 的 method」时起线程处理，绝不阻塞读线程。"""
        mid = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}

        def work():
            try:
                result = self._reverse_result(method, params)
            except Exception as e:
                self._reply(mid, error={"code": -32601,
                                        "message": "客户端未处理：%s" % e})
            else:
                self._reply(mid, result=result)

        threading.Thread(target=work, daemon=True,
                         name="mcp-rev-%s" % self.name).start()

    def _reverse_result(self, method, params):
        if method == "sampling/createMessage":
            if not self.sampling_handler:
                raise McpError("未配置 sampling 处理器")
            return self.sampling_handler(params)
        if method == "elicitation/create":
            if self.elicit_handler:
                return self.elicit_handler(params)
            return {"action": "decline"}       # 没有 UI 就明确拒绝，不让服务器等
        if method == "roots/list":
            return {"roots": self.roots}
        if method == "ping":
            return {}
        raise McpError("不支持的服务器请求 %s" % method)

    def _record_notification(self, msg):
        method = str(msg.get("method") or "")
        self.notifications.append(method)
        del self.notifications[:-50]
        if "list_changed" in method:
            self.changed = True


class McpServer(McpReverse):
    """一个 stdio MCP 服务器进程。线程安全：请求/响应按 id 配对。"""

    def __init__(self, name, command, env=None, cwd=None, timeout=DEFAULT_TIMEOUT):
        if isinstance(command, str):
            command = [command]
        if not isinstance(command, (list, tuple)) or not command:
            raise McpError("mcp_servers.%s.command 必须是字符串数组，如 [\"npx\",\"-y\",\"...\"]"
                           % name)
        self.name = name
        self.command = [str(c) for c in command]
        self.env = env if isinstance(env, dict) else {}
        self.cwd = cwd
        self.timeout = timeout
        self.proc = None
        self._reader = None
        self._stderr_reader = None
        self._pending = {}
        self._lock = threading.Lock()
        self._next_id = 0
        self._dead = False
        self.stderr_tail = []
        self.tools = []
        self.info = None
        self.caps = {}
        self.notifications = []
        self.changed = False
        self.attach_handlers()

    # ------------------------------------------------------------ 生命周期
    def start(self):
        if self.proc is not None:
            return self
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in self.env.items()})
        env.setdefault("PYTHONIOENCODING", "utf-8")
        flags = 0x08000000 if os.name == "nt" else 0     # 不弹黑框
        try:
            self.proc = subprocess.Popen(
                self.command, cwd=self.cwd or None, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", bufsize=1, creationflags=flags)
        except Exception as e:
            raise McpError("启动失败（%s）：%s" % (" ".join(self.command[:2]), e))
        self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                        name="mcp-read-%s" % self.name)
        self._reader.start()
        self._stderr_reader = threading.Thread(target=self._read_stderr, daemon=True,
                                               name="mcp-err-%s" % self.name)
        self._stderr_reader.start()
        try:
            res = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "DeepBuddy", "version": "1.0"},
            })
        except McpError:
            self.close()
            raise
        self.notify("notifications/initialized", {})
        self.info = res.get("serverInfo") if isinstance(res, dict) else None
        self.caps = (res.get("capabilities") or {}) if isinstance(res, dict) else {}
        return self

    def close(self):
        self._dead = True
        proc = self.proc
        self.proc = None
        if proc is not None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass
        for q in list(self._pending.values()):
            try:
                q.put_nowait(None)
            except Exception:
                pass

    def alive(self):
        return self.proc is not None and self.proc.poll() is None

    # ------------------------------------------------------------ IO
    def _read_stderr(self):
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                line = (line or "").rstrip()
                if line:
                    self.stderr_tail.append(line)
                    del self.stderr_tail[:-30]
        except Exception:
            pass

    def _read_loop(self):
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                line = (line or "").strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue        # 服务器往 stdout 打了日志：忽略，别崩
                mid = msg.get("id")
                if mid is None:
                    self._record_notification(msg)      # 通知：进度/日志/list_changed
                    continue
                if msg.get("method"):
                    self._reverse_dispatch(msg)         # 服务器请求（带 id 的 method）
                    continue
                with self._lock:
                    q = self._pending.pop(mid, None)
                if q is not None:
                    q.put(msg)
        except Exception:
            pass
        finally:
            self._dead = True
            with self._lock:
                pend = list(self._pending.values())
                self._pending.clear()
            for q in pend:
                try:
                    q.put_nowait(None)
                except Exception:
                    pass

    def _reply(self, msg_id, result=None, error=None):
        payload = {"jsonrpc": "2.0", "id": msg_id}
        if error is not None:
            payload["error"] = error
        else:
            payload["result"] = result
        try:
            self._write(payload)
        except McpError:
            pass

    def _write(self, payload):
        if self.proc is None or self.proc.stdin is None:
            raise McpError("服务器 %s 未启动" % self.name)
        try:
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except Exception as e:
            raise McpError("写入服务器 %s 失败：%s" % (self.name, e))

    def notify(self, method, params=None):
        self._write({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method, params=None, timeout=None):
        timeout = timeout or self.timeout
        q = queue.Queue()
        with self._lock:
            self._next_id += 1
            mid = self._next_id
            self._pending[mid] = q
        self._write({"jsonrpc": "2.0", "id": mid, "method": method,
                     "params": params or {}})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            with self._lock:
                self._pending.pop(mid, None)
            tail = ("；服务器最后输出：" + self.stderr_tail[-1]) if self.stderr_tail else ""
            raise McpError("%s 超时（%d 秒没响应）%s" % (method, timeout, tail))
        if msg is None:
            tail = ("\n" + "\n".join(self.stderr_tail[-6:])) if self.stderr_tail else ""
            raise McpError("服务器 %s 在 %s 期间退出%s" % (self.name, method, tail))
        if msg.get("error"):
            err = msg["error"]
            raise McpError("%s 失败：%s" % (method, err.get("message") or err))
        return msg.get("result") or {}

    # ------------------------------------------------------------ 能力
    def list_tools(self):
        res = self.request("tools/list", {}, timeout=self.timeout)
        tools = res.get("tools") if isinstance(res, dict) else None
        self.tools = tools if isinstance(tools, list) else []
        return self.tools

    def call_tool(self, tool, arguments=None, timeout=CALL_TIMEOUT):
        res = self.request("tools/call",
                           {"name": tool, "arguments": arguments or {}},
                           timeout=timeout)
        return _flatten_call_result(res)

    # -------------------------------------------------- resources / prompts
    def list_resources(self):
        return _resource_list_text(self.request("resources/list", {}))

    def read_resource(self, uri):
        return _resource_read_text(self.request("resources/read", {"uri": str(uri)}))

    def list_prompts(self):
        return _prompt_list_text(self.request("prompts/list", {}))

    def get_prompt(self, name, args=None):
        res = self.request("prompts/get", {"name": name, "arguments": args or {}})
        return _prompt_get_text(res)

    def resource_items(self):
        cached = getattr(self, "_res_cache", None)
        if cached is not None:
            return cached
        try:
            res = self.request("resources/list", {})
            self._res_cache = res.get("resources") if isinstance(res, dict) else []
        except McpError:
            self._res_cache = []
        return self._res_cache

    def prompt_items(self):
        cached = getattr(self, "_prompt_cache", None)
        if cached is not None:
            return cached
        try:
            res = self.request("prompts/list", {})
            self._prompt_cache = res.get("prompts") if isinstance(res, dict) else []
        except McpError:
            self._prompt_cache = []
        return self._prompt_cache


class McpHttpServer(McpReverse):
    """MCP Streamable HTTP 传输（POST JSON-RPC；响应可以是 JSON 或 SSE）。

    与 McpServer 同接口（start/list_tools/call_tool/close），Manager 按配置
    里有 ``url`` 还是有 ``command`` 自动选传输。
    """

    def __init__(self, name, url, headers=None, timeout=DEFAULT_TIMEOUT):
        if not str(url or "").startswith("http"):
            raise McpError("mcp_servers.%s.url 必须是 http/https" % name)
        self.name = name
        self.url = str(url)
        self.headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.timeout = timeout
        self.session_id = None
        self.started = False
        self.info = None
        self.tools = []
        self.caps = {}
        self._next_id = 0
        self._lock = threading.Lock()
        self.notifications = []
        self.changed = False
        self._stream_thread = None
        self.attach_handlers()

    def start(self):
        with self._lock:
            self._next_id += 1
            mid = self._next_id
        res, hdrs = self._post({"jsonrpc": "2.0", "id": mid, "method": "initialize",
                                "params": {"protocolVersion": PROTOCOL_VERSION,
                                           "capabilities": {},
                                           "clientInfo": {"name": "DeepBuddy",
                                                          "version": "1.0"}}},
                               timeout=self.timeout)
        for m in res:
            if m.get("id") == mid:
                if m.get("error"):
                    raise McpError("initialize 失败：%s"
                                   % (m["error"].get("message") or m["error"]))
                self.info = (m.get("result") or {}).get("serverInfo")
                self.caps = (m.get("result") or {}).get("capabilities") or {}
                break
        self.session_id = hdrs.get("mcp-session-id") or hdrs.get("Mcp-Session-Id")
        self.started = True
        try:
            self.notify("notifications/initialized", {})
        except McpError:
            pass          # 有的服务器不回 202 也无所谓
        return self

    def alive(self):
        return self.started

    # ------------------------------------------- GET 长连接（服务端推送）
    def start_stream(self):
        """开一条 GET text/event-stream 长连接，收 list_changed 这类通知。

        服务器不支持 GET（405/404）就安静放弃：这只是增量能力，不能影响
        initialize/tools 主流程。线程是 daemon，close() 后自己退出。
        """
        if self._stream_thread and self._stream_thread.is_alive():
            return
        self._stream_thread = threading.Thread(target=self._stream_loop,
                                               daemon=True)
        self._stream_thread.start()

    def _stream_loop(self):
        headers = {"Accept": "text/event-stream"}
        headers.update(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        try:
            req = urllib.request.Request(self.url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=300) as r:
                data = []
                for raw in r:
                    if not self.started:
                        break
                    line = raw.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif line == "":
                        if data:
                            try:
                                msg = json.loads("\n".join(data))
                            except Exception:
                                msg = None
                            if isinstance(msg, dict):
                                if msg.get("method") and msg.get("id") is not None:
                                    self._reverse_dispatch(msg)
                                else:
                                    self._on_notification(msg)
                            data = []
        except Exception:
            return          # 不支持 GET / 网络断开，都不致命

    def _on_notification(self, msg):
        if isinstance(msg, dict):
            self._record_notification(msg)

    def _reply(self, msg_id, result=None, error=None):
        payload = {"jsonrpc": "2.0", "id": msg_id}
        if error is not None:
            payload["error"] = error
        else:
            payload["result"] = result
        try:
            self._post(payload, timeout=self.timeout)
        except McpError:
            pass

    def close(self):
        self.started = False

    # ------------------------------------------------------------ 传输
    def _post(self, payload, timeout=None):
        """→ (消息列表, 响应头)。SSE 与 JSON 两种响应都接。"""
        timeout = timeout or self.timeout
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        headers.update(self.headers)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(self.url, data=data, headers=headers,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read(4 * 1024 * 1024)
                ctype = (r.headers.get("Content-Type") or "").lower()
                hdrs = {k.lower(): v for k, v in r.headers.items()}
                status = r.status
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read(2000).decode("utf-8", "replace")
            except Exception:
                pass
            raise McpError("HTTP %d：%s" % (e.code, body[:300] or e.reason))
        except Exception as e:
            raise McpError("连接 %s 失败：%s" % (self.url, e))
        text = raw.decode("utf-8", "replace")
        if status == 202 or not text.strip():
            return [], hdrs
        if "text/event-stream" in ctype:
            return _parse_sse(text), hdrs
        try:
            obj = json.loads(text)
        except Exception:
            raise McpError("响应不是 JSON（%s）：%s" % (ctype, text[:200]))
        return (obj if isinstance(obj, list) else [obj]), hdrs

    def notify(self, method, params=None):
        self._post({"jsonrpc": "2.0", "method": method, "params": params or {}},
                   timeout=self.timeout)

    def request(self, method, params=None, timeout=None):
        with self._lock:
            self._next_id += 1
            mid = self._next_id
        msgs, _ = self._post({"jsonrpc": "2.0", "id": mid, "method": method,
                              "params": params or {}}, timeout=timeout)
        for m in msgs:
            if not isinstance(m, dict) or m.get("id") != mid:
                continue
            if m.get("error"):
                err = m["error"]
                raise McpError("%s 失败：%s" % (method, err.get("message") or err))
            return m.get("result") or {}
        raise McpError("%s 没有返回对应 id 的响应（收到 %d 条消息）" % (method, len(msgs)))

    # ------------------------------------------------------------ 能力
    def list_tools(self):
        res = self.request("tools/list", {}, timeout=self.timeout)
        tools = res.get("tools") if isinstance(res, dict) else None
        self.tools = tools if isinstance(tools, list) else []
        return self.tools

    def call_tool(self, tool, arguments=None, timeout=CALL_TIMEOUT):
        res = self.request("tools/call",
                           {"name": tool, "arguments": arguments or {}},
                           timeout=timeout)
        return _flatten_call_result(res)

    # -------------------------------------------------- resources / prompts
    def list_resources(self):
        return _resource_list_text(self.request("resources/list", {}))

    def read_resource(self, uri):
        return _resource_read_text(self.request("resources/read", {"uri": str(uri)}))

    def list_prompts(self):
        return _prompt_list_text(self.request("prompts/list", {}))

    def get_prompt(self, name, args=None):
        res = self.request("prompts/get", {"name": name, "arguments": args or {}})
        return _prompt_get_text(res)

    def resource_items(self):
        cached = getattr(self, "_res_cache", None)
        if cached is not None:
            return cached
        try:
            res = self.request("resources/list", {})
            self._res_cache = res.get("resources") if isinstance(res, dict) else []
        except McpError:
            self._res_cache = []
        return self._res_cache

    def prompt_items(self):
        cached = getattr(self, "_prompt_cache", None)
        if cached is not None:
            return cached
        try:
            res = self.request("prompts/list", {})
            self._prompt_cache = res.get("prompts") if isinstance(res, dict) else []
        except McpError:
            self._prompt_cache = []
        return self._prompt_cache


def _parse_sse(text):
    """把 SSE 响应解析成消息列表（data: 行可能是多行拼接的一段 JSON）。"""
    out = []
    buf = []
    for line in (text or "").splitlines():
        if line.startswith("data:"):
            buf.append(line[5:].lstrip())
        elif not line.strip():
            if buf:
                try:
                    out.append(json.loads("\n".join(buf)))
                except Exception:
                    pass
                buf = []
    if buf:
        try:
            out.append(json.loads("\n".join(buf)))
        except Exception:
            pass
    return out


class McpManager(object):
    """按 config 的 mcp_servers 管理多个服务器；工具清单有缓存，可显式刷新。"""

    def __init__(self, servers_cfg=None, timeout=DEFAULT_TIMEOUT,
                 sampling=None, elicit=None, roots=None):
        self.servers_cfg = servers_cfg if isinstance(servers_cfg, dict) else {}
        self.timeout = timeout
        self.servers = {}
        self.errors = {}
        self._lock = threading.RLock()
        self._tools = None
        self.sampling_handler = sampling
        self.elicit_handler = elicit
        self.roots = list(roots or [])

    # --- 配置视图
    def enabled_names(self):
        out = []
        for name, cfg in (self.servers_cfg or {}).items():
            cfg = cfg if isinstance(cfg, dict) else {}
            if cfg.get("enabled", True):
                out.append(name)
        return out

    def ensure(self, name):
        """按需启动；失败抛 McpError 并记在 errors 里。"""
        with self._lock:
            srv = self.servers.get(name)
            if srv is not None and srv.alive():
                return srv
            cfg = self.servers_cfg.get(name) or {}
            if not isinstance(cfg, dict):
                raise McpError("mcp_servers.%s 配置必须是对象" % name)
            if cfg.get("url"):
                srv = McpHttpServer(name, cfg["url"], headers=cfg.get("headers"),
                                    timeout=int(cfg.get("timeout") or self.timeout))
            elif cfg.get("command"):
                srv = McpServer(name, cfg.get("command") or [],
                                env=cfg.get("env"), cwd=cfg.get("cwd"),
                                timeout=int(cfg.get("timeout") or self.timeout))
            else:
                raise McpError("mcp_servers.%s 必须配 command（stdio）或 url（HTTP）"
                               % name)
            try:
                srv.start()
                srv.attach_handlers(sampling=self.sampling_handler,
                                    elicit=self.elicit_handler,
                                    roots=self.roots)
                if isinstance(srv, McpHttpServer) and cfg.get("stream", True):
                    srv.start_stream()
            except McpError as e:
                self.errors[name] = str(e)
                raise
            self.servers[name] = srv
            self.errors.pop(name, None)
            return srv

    def tools(self, refresh=False):
        """→ [{full_name, server, tool, description, inputSchema, read_only}]

        除了 tools/list 里的工具，还会把 resources / prompts 合成为普通工具：
        ``mcp__<srv>__list_resources``、``mcp__<srv>__read_resource``，
        以及每个提示词模板一个 ``mcp__<srv>__prompt__<name>``。服务器没声明
        这些能力时自动跳过（不加幽灵工具）。
        """
        with self._lock:
            if self._tools is not None and not refresh:
                stale = [s for s in self.servers.values()
                         if isinstance(s, McpHttpServer) and s.changed]
                if not stale:
                    return self._tools
            for s in list(self.servers.values()):
                if isinstance(s, McpHttpServer) and s.changed:
                    s.changed = False
        out = []
        for name in self.enabled_names():
            cfg = self.servers_cfg.get(name) or {}
            try:
                srv = self.ensure(name)
                raw = srv.list_tools()
            except McpError as e:
                self.errors[name] = str(e)
                continue
            for t in raw:
                if not isinstance(t, dict) or not t.get("name"):
                    continue
                ann = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
                ro = bool(ann.get("readOnlyHint")) or bool(cfg.get("read_only"))
                idem = bool(ann.get("idempotentHint")) and not bool(ann.get("destructiveHint"))
                out.append({
                    "full_name": full_name(name, t["name"]),
                    "server": name,
                    "tool": str(t["name"]),
                    "description": str(t.get("description") or t["name"]),
                    "inputSchema": t.get("inputSchema") or {},
                    "read_only": ro,
                    # 只有服务器明确声明「幂等且非破坏」的写工具才允许并发
                    "idempotent": idem,
                })
            # 资源/提示词：以握手声明的 capabilities 为准（resources/list 可能
            # 合法地返回空列表，但 resources/read 仍然可用，不能因此不发工具）
            caps = getattr(srv, "caps", {}) or {}
            if caps.get("resources") or srv.resource_items():
                out.append({"full_name": full_name(name, "list_resources"),
                            "server": name, "tool": "list_resources",
                            "description": "列出 MCP 服务器 %s 暴露的资源" % name,
                            "inputSchema": {"type": "object", "properties": {}},
                            "read_only": True})
                out.append({"full_name": full_name(name, "read_resource"),
                            "server": name, "tool": "read_resource",
                            "description": "按 uri 读取 MCP 服务器 %s 的资源内容" % name,
                            "inputSchema": {"type": "object",
                                            "properties": {"uri": {"type": "string"}},
                                            "required": ["uri"]},
                            "read_only": True})
            for p in srv.prompt_items():
                if not isinstance(p, dict) or not p.get("name"):
                    continue
                props = {}
                for a in (p.get("arguments") or []):
                    if isinstance(a, dict) and a.get("name"):
                        props[str(a["name"])] = {"type": "string",
                                                 "description": str(a.get("description") or "")}
                out.append({
                    "full_name": full_name(name, "prompt__" + str(p["name"])),
                    "server": name, "tool": "prompt__" + str(p["name"]),
                    "description": "MCP 提示词模板 %s：%s"
                                   % (p["name"], (p.get("description") or "")[:100]),
                    "inputSchema": {"type": "object", "properties": props},
                    "read_only": True})
        with self._lock:
            self._tools = out
        return out

    def read_only(self, name):
        for t in self.tools():
            if t["full_name"] == name:
                return t["read_only"]
        return False

    def call(self, name, arguments=None, timeout=CALL_TIMEOUT):
        server, tool = parse_full_name(name)
        if not server:
            raise McpError("不是 MCP 工具名：%s" % name)
        if server not in self.servers_cfg:
            raise McpError("没有配置 MCP 服务器 %r（config.json 的 mcp_servers）" % server)
        if server not in self.enabled_names():
            raise McpError("MCP 服务器 %r 已被配置为 disabled" % server)
        srv = self.ensure(server)
        args = arguments if isinstance(arguments, dict) else {}
        if tool == "list_resources":
            return srv.list_resources()
        if tool == "read_resource":
            uri = str(args.get("uri") or "").strip()
            if not uri:
                raise McpError("read_resource 需要 uri")
            return srv.read_resource(uri)
        if tool.startswith("prompt__"):
            return srv.get_prompt(tool[len("prompt__"):], args)
        return srv.call_tool(tool, args, timeout=timeout)

    def describe(self):
        rows = []
        for name in self.enabled_names():
            err = self.errors.get(name)
            cnt = len([t for t in (self._tools or []) if t["server"] == name])
            if err:
                rows.append("%s（不可用：%s）" % (name, err[:120]))
            else:
                rows.append("%s（%d 个工具）" % (name, cnt))
        return "；".join(rows)

    def close_all(self):
        with self._lock:
            for srv in self.servers.values():
                try:
                    srv.close()
                except Exception:
                    pass
            self.servers = {}
            self._tools = None
