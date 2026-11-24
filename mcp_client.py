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

__all__ = ["MCP_PREFIX", "McpError", "McpServer", "McpManager",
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


class McpServer(object):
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
                    continue        # 通知，不关心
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


class McpManager(object):
    """按 config 的 mcp_servers 管理多个服务器；工具清单有缓存，可显式刷新。"""

    def __init__(self, servers_cfg=None, timeout=DEFAULT_TIMEOUT):
        self.servers_cfg = servers_cfg if isinstance(servers_cfg, dict) else {}
        self.timeout = timeout
        self.servers = {}
        self.errors = {}
        self._lock = threading.RLock()
        self._tools = None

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
            if cfg.get("command") is None and cfg.get("url"):
                raise McpError("只支持 stdio 传输：%s 配了 url，本版本不支持 HTTP/SSE"
                               % name)
            srv = McpServer(name, cfg.get("command") or [],
                            env=cfg.get("env"), cwd=cfg.get("cwd"),
                            timeout=int(cfg.get("timeout") or self.timeout))
            try:
                srv.start()
            except McpError as e:
                self.errors[name] = str(e)
                raise
            self.servers[name] = srv
            self.errors.pop(name, None)
            return srv

    def tools(self, refresh=False):
        """→ [{full_name, server, tool, description, inputSchema, read_only}]"""
        with self._lock:
            if self._tools is not None and not refresh:
                return self._tools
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
                out.append({
                    "full_name": full_name(name, t["name"]),
                    "server": name,
                    "tool": str(t["name"]),
                    "description": str(t.get("description") or t["name"]),
                    "inputSchema": t.get("inputSchema") or {},
                    "read_only": ro,
                })
        with self._lock:
            self._tools = out
        return out

    def read_only(self, name):
        for t in self.tools():
            if t["full_name"] == name:
                return t["read_only"]
        return False

    def call(self, name, arguments=None):
        server, tool = parse_full_name(name)
        if not server:
            raise McpError("不是 MCP 工具名：%s" % name)
        if server not in self.servers_cfg:
            raise McpError("没有配置 MCP 服务器 %r（config.json 的 mcp_servers）" % server)
        if server not in self.enabled_names():
            raise McpError("MCP 服务器 %r 已被配置为 disabled" % server)
        srv = self.ensure(server)
        return srv.call_tool(tool, arguments or {})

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
