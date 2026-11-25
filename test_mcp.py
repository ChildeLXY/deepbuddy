# -*- coding: utf-8 -*-
"""
MCP 客户端 + 产线接入测试（P1-2）
=================================
直接运行：python test_mcp.py

不联网：这里自己写一个最小 MCP 服务器（stdio + 按行 JSON-RPC），
用它验证握手、tools/list、tools/call、超时、报错、进程退出，
再验证 run_task 真的能把 mcp__xxx 的调用路由过去。
"""
import copy
import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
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


FAKE_SERVER = r'''
import sys, json, time

def send(o):
    sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\n")
    sys.stdout.flush()

TOOLS = [
 {"name": "echo", "description": "回声", "annotations": {"readOnlyHint": True},
  "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                  "required": ["text"]}},
 {"name": "write_marker", "description": "写一个标记文件",
  "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
 {"name": "boom", "description": "总是报错", "inputSchema": {"type": "object", "properties": {}}},
 {"name": "sleepy", "description": "睡一会", "inputSchema": {"type": "object", "properties": {}}},
 {"name": "ask_server", "description": "向客户端发起 sampling 请求",
  "inputSchema": {"type": "object", "properties": {}}},
 {"name": "need_input", "description": "向客户端发起 elicitation 请求",
  "inputSchema": {"type": "object", "properties": {}}},
 {"name": "get_roots", "description": "问客户端要 roots",
  "inputSchema": {"type": "object", "properties": {}}},
 {"name": "idem_write", "description": "幂等写（可并发）",
  "annotations": {"idempotentHint": True, "destructiveHint": False},
  "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
]

def read_msg():
    for line in sys.stdin:
        line = line.strip()
        if line:
            try:
                return json.loads(line)
            except Exception:
                continue
    return None

ask_client = read_msg

pending = None

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    # 客户端对我们反向请求的回复（没有 method，id 是 srv-1）
    if msg.get("id") == "srv-1" and not msg.get("method"):
        if pending:
            kind, oid = pending["kind"], pending["id"]
            if msg.get("error"):
                send({"jsonrpc": "2.0", "id": oid, "result": {
                    "isError": True, "content": [{"type": "text",
                                                  "text": "CLIENTERR:" +
                                                  str(msg["error"].get("message"))}]}})
                pending = None
                continue
            res = msg.get("result") or {}
            if kind == "sampling":
                txt = ((res.get("content") or {}).get("text")) or ""
                body = "SAM:" + str(txt)
            elif kind == "elicit":
                body = "ELICIT:" + str(res.get("action"))
            elif kind == "roots":
                roots = res.get("roots") or []
                body = "ROOTS:" + (roots[0].get("uri") if roots else "none")
            else:
                body = "?"
            send({"jsonrpc": "2.0", "id": oid, "result": {
                "content": [{"type": "text", "text": body}]}})
            pending = None
        continue
    if "id" not in msg:
        continue
    i = msg["id"]; m = msg.get("method"); p = msg.get("params") or {}
    if m == "initialize":
        send({"jsonrpc": "2.0", "id": i, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": "fake", "version": "0.1"}}})
    elif m == "tools/list":
        send({"jsonrpc": "2.0", "id": i, "result": {"tools": TOOLS}})
    elif m == "resources/list":
        send({"jsonrpc": "2.0", "id": i, "result": {"resources": [
            {"uri": "file:///note.md", "name": "笔记", "mimeType": "text/markdown"},
            {"uri": "file:///bin.dat", "name": "二进制", "mimeType": "application/octet-stream"}]}})
    elif m == "resources/read":
        u = str(p.get("uri") or "")
        if u == "file:///note.md":
            send({"jsonrpc": "2.0", "id": i, "result": {"contents": [
                {"uri": u, "mimeType": "text/markdown", "text": "# 笔记正文"}]}})
        elif u == "file:///bin.dat":
            send({"jsonrpc": "2.0", "id": i, "result": {"contents": [
                {"uri": u, "mimeType": "application/octet-stream", "blob": "AAECAw=="}]}})
        else:
            send({"jsonrpc": "2.0", "id": i, "error": {"code": -32002,
                                                        "message": "no resource"}})
    elif m == "prompts/list":
        send({"jsonrpc": "2.0", "id": i, "result": {"prompts": [
            {"name": "summarize", "description": "总结一段文本",
             "arguments": [{"name": "text", "description": "要总结的内容"}]}]}})
    elif m == "prompts/get":
        n = p.get("name"); a = p.get("arguments") or {}
        if n == "summarize":
            send({"jsonrpc": "2.0", "id": i, "result": {
                "description": "总结",
                "messages": [{"role": "user", "content": {
                    "type": "text", "text": "请总结：" + str(a.get("text", ""))}}]}})
        else:
            send({"jsonrpc": "2.0", "id": i, "error": {"code": -32602,
                                                        "message": "no prompt"}})
    elif m == "tools/call":
        n = p.get("name"); a = p.get("arguments") or {}
        if n == "echo":
            send({"jsonrpc": "2.0", "method": "notifications/progress",
                  "params": {"progress": 1, "total": 1}})
            send({"jsonrpc": "2.0", "id": i, "result": {
                "content": [{"type": "text", "text": "ECHO:" + str(a.get("text", ""))}]}})
        elif n == "write_marker":
            with open(a.get("path") or "marker.txt", "w", encoding="utf-8") as f:
                f.write("ok")
            send({"jsonrpc": "2.0", "id": i, "result": {
                "content": [{"type": "text", "text": "written"}]}})
        elif n == "boom":
            send({"jsonrpc": "2.0", "id": i, "result": {
                "isError": True, "content": [{"type": "text", "text": "炸了"}]}})
        elif n == "sleepy":
            time.sleep(3)
            send({"jsonrpc": "2.0", "id": i, "result": {
                "content": [{"type": "text", "text": "醒了"}]}})
        elif n == "ask_server":
            send({"jsonrpc": "2.0", "id": "srv-1", "method": "sampling/createMessage",
                  "params": {"messages": [{"role": "user", "content": "写一句"}],
                             "maxTokens": 100}})
            pending = {"id": i, "kind": "sampling"}
        elif n == "need_input":
            send({"jsonrpc": "2.0", "id": "srv-1",
                  "method": "elicitation/create",
                  "params": {"message": "要个名字",
                             "requestedSchema": {"type": "object"}}})
            pending = {"id": i, "kind": "elicit"}
        elif n == "get_roots":
            send({"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list", "params": {}})
            pending = {"id": i, "kind": "roots"}
        else:
            send({"jsonrpc": "2.0", "id": i, "error": {"code": -32601,
                                                        "message": "no tool " + str(n)}})
    else:
        send({"jsonrpc": "2.0", "id": i, "error": {"code": -32601,
                                                   "message": "no method"}})
'''


class Script(object):
    """stub 模型：按顺序吐预设响应。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, messages, **kw):
        self.requests.append({"messages": copy.deepcopy(messages),
                              "tools": copy.deepcopy(kw.get("tools") or [])})
        if not self.replies:
            return {"content": "脚本用尽", "thinking": "", "tool_calls": []}
        return self.replies.pop(0)


def native(content, calls):
    return {"content": content, "thinking": "", "tool_calls": calls}


def call(cid, name, args):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def main():
    tmp = tempfile.mkdtemp(prefix="db_mcp_")
    server_py = os.path.join(tmp, "fake_server.py")
    with open(server_py, "w", encoding="utf-8") as f:
        f.write(FAKE_SERVER)
    marker = os.path.join(tmp, "marker.txt")

    cfg = {"mcp_servers": {"fake": {"command": [sys.executable, server_py],
                                    "timeout": 8}}}

    print("A. 握手与 tools/list")
    srv = mcp_client.McpServer("fake", cfg["mcp_servers"]["fake"]["command"])
    srv.start()
    srv.attach_handlers(
        sampling=lambda p: {"role": "assistant",
                            "content": {"type": "text", "text": "采样:" + str(len(p.get("messages") or []))}},
        elicit=lambda p: {"action": "decline"},
        roots=[{"uri": "file:///D:/w", "name": "workspace"}])
    try:
        tools = srv.list_tools()
        names = [t["name"] for t in tools]
        check(names[:4] == ["echo", "write_marker", "boom", "sleepy"], "拿到基础 4 个工具")
        check("ask_server" in names and "get_roots" in names, "反向请求测试工具也在")
        check(srv.info and srv.info.get("name") == "fake", "握手拿到 serverInfo")

        print("B. tools/call 正常与错误")
        check(srv.call_tool("echo", {"text": "你好"}) == "ECHO:你好", "echo 返回文本")
        check("notifications/progress" in srv.notifications,
              "服务器推的 progress 通知被记下来")
        check(srv.call_tool("boom", {}) == "MCP 工具返回错误：炸了", "isError 被标出来")
        try:
            srv.call_tool("nope", {})
            check(False, "未知工具应报错")
        except mcp_client.McpError as e:
            check("no tool" in str(e), "未知工具的错误透传")
        try:
            srv.call_tool("sleepy", {}, timeout=0.5)
            check(False, "超时应该抛错")
        except mcp_client.McpError as e:
            check("超时" in str(e), "调用超时会给出明确说明（不是静默卡死）")

        print("B2. 服务器 → 客户端反向请求")
        check(srv.call_tool("ask_server", {}) == "SAM:采样:1",
              "sampling/createMessage 由客户端处理器应答")
        check(srv.call_tool("need_input", {}) == "ELICIT:decline",
              "elicitation 没 UI 时明确 decline")
        check(srv.call_tool("get_roots", {}) == "ROOTS:file:///D:/w",
              "roots/list 返回工作区")
    finally:
        srv.close()
    check(not srv.alive(), "close 之后进程已退出")

    print("C. Manager：名字空间、只读标记、调用")
    mgr = mcp_client.McpManager(cfg["mcp_servers"])
    try:
        got = mgr.tools()
        by = {t["tool"]: t for t in got}
        check(set(by) >= {"echo", "write_marker", "boom", "sleepy"}, "manager 汇总工具")
        check(by["echo"]["full_name"] == "mcp__fake__echo", "工具名带服务器名字空间")
        check(by["echo"]["read_only"] is True, "readOnlyHint 被认成只读")
        check(by["write_marker"]["read_only"] is False, "无标注的默认不是只读")
        check(by["write_marker"]["idempotent"] is False, "没有 idempotentHint 不算幂等")
        check(by["idem_write"]["idempotent"] is True,
              "幂等且非破坏的写工具被标成可并发")
        check(mgr.call("mcp__fake__echo", {"text": "x"}) == "ECHO:x", "按全名调用")
        check("CLIENTERR" in mgr.call("mcp__fake__ask_server"),
              "没配 sampling 处理器时明确报错（服务器不会干等）")
        check("fake" in mgr.describe(), "describe 里有服务器名")
        check(mcp_client.parse_full_name("mcp__fake__echo") == ("fake", "echo"),
              "名字解析")
        check(mcp_client.parse_full_name("read_file") == (None, None),
              "普通工具名不误判")

        print("C2. resources / prompts 合成为工具")
        check("list_resources" in by and "read_resource" in by, "资源工具已合成")
        check("prompt__summarize" in by, "提示词模板合成为一个工具")
        check(by["read_resource"]["read_only"] is True, "资源读取是只读")
        check(by["read_resource"]["inputSchema"]["required"] == ["uri"],
              "read_resource 声明 uri 必填")
        check(by["prompt__summarize"]["inputSchema"]["properties"].get("text"),
              "提示词参数转成 schema 字段")
        check(mgr.call("mcp__fake__list_resources").startswith("资源 2 个"),
              "list_resources 有内容")
        check(mgr.call("mcp__fake__read_resource", {"uri": "file:///note.md"})
              == "# 笔记正文", "read_resource 读出正文")
        check("二进制资源" in mgr.call("mcp__fake__read_resource",
                                      {"uri": "file:///bin.dat"}),
              "blob 资源不会当文本硬塞")
        check(mgr.call("mcp__fake__prompt__summarize", {"text": "abc"}) == "请总结：abc",
              "prompt 模板渲染结果可用")
        try:
            mgr.call("mcp__fake__read_resource", {})
            check(False, "缺 uri 应报错")
        except mcp_client.McpError as e:
            check("uri" in str(e), "缺 uri 给可读错误")
        try:
            mgr.call("mcp__fake__read_resource", {"uri": "file:///nope"})
            check(False, "不存在的资源应报错")
        except mcp_client.McpError as e:
            check("no resource" in str(e), "服务器错误透传")
    finally:
        mgr.close_all()

    print("C3. Manager 把采样/elicit/roots 处理器带到服务器")
    mgr2 = mcp_client.McpManager(
        cfg["mcp_servers"],
        sampling=lambda p: {"role": "assistant",
                            "content": {"type": "text", "text": "MGR采样"}},
        elicit=lambda p: {"action": "accept", "content": {"name": "x"}},
        roots=[{"uri": "file:///D:/work", "name": "w"}])
    try:
        check(mgr2.call("mcp__fake__ask_server") == "SAM:MGR采样",
              "manager 注入的 sampling 处理器生效")
        check(mgr2.call("mcp__fake__need_input") == "ELICIT:accept",
              "manager 注入的 elicit 处理器生效")
        check(mgr2.call("mcp__fake__get_roots") == "ROOTS:file:///D:/work",
              "roots 用的是配置的工作区")
    finally:
        mgr2.close_all()

    print("D. 配置与启动失败不算致命")
    bad = mcp_client.McpManager({"x": {"command": ["definitely-not-a-binary-xyz"]}})
    check(bad.tools() == [], "起不来的服务器返回空工具表")
    check("x" in bad.errors, "失败原因记进 errors")
    bad.close_all()
    ftp = mcp_client.McpManager({"h": {"url": "ftp://example.com/mcp"}})
    try:
        ftp.ensure("h")
        check(False, "非 http(s) 的 url 应报错")
    except mcp_client.McpError as e:
        check("http" in str(e).lower(), "只接受 http/https（协议写错立刻报）")
    ftp.close_all()
    dead = mcp_client.McpManager({"d": {"url": "http://127.0.0.1:9/mcp", "timeout": 3}})
    try:
        dead.ensure("d")
        check(False, "连不上的 HTTP 服务器应报错")
    except mcp_client.McpError as e:
        check("连接" in str(e), "连接失败给出可读原因，不是 traceback")
    check("d" in dead.errors, "HTTP 失败也记进 errors")
    dead.close_all()

    print("E. schema 转换")
    s = mcp_client.schema_from_mcp("mcp__fake__echo", "回声",
                                   {"type": "object", "properties": {"text": {"type": "string"}}})
    check(s["function"]["name"] == "mcp__fake__echo", "schema 名字")
    check(s["function"]["parameters"]["properties"]["text"]["type"] == "string",
          "inputSchema 原样保留")

    print("F. 产线接入：run_task 能把 mcp__ 调用路由过去")
    db.CONFIG_PATH = os.path.join(tmp, "config.json")
    with open(db.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False)
    db.SESSIONS_DIR = tmp
    db._MCPS = None
    db._MCPS_KEY = None
    db._REGISTRY = None
    db._REGISTRY_KEY = None

    script = Script([
        native("", [call("m1", "mcp__fake__echo", {"text": "来自MCP"})]),
        native("", [call("f1", "finish", {"answer": "外部工具调完了"})]),
    ])
    db.chat = script
    tid = db._new_task()
    db.run_task(tid, "调用外部工具", "stub#cpp", None, "agent")
    evs = db.TASKS[tid]["events"]
    results = [e for e in evs if e.get("kind") == "result"]
    check(any("ECHO:来自MCP" in str(r.get("text")) for r in results),
          "MCP 调用结果真的回到模型历史里")
    check(any(e.get("kind") == "final" for e in evs), "任务正常收尾")
    statuses = " | ".join(str(e.get("text")) for e in evs if e.get("kind") == "status")
    check("MCP" in statuses, "启动 MCP 会给用户一条状态说明")

    print("G. ask 模式只放只读的 MCP 工具")
    names_ask = [t["function"]["name"] for t in db._schema_now("ask")]
    check("mcp__fake__echo" in names_ask, "只读的 MCP 工具出现在 ask schema")
    check("mcp__fake__list_resources" in names_ask, "资源工具也是只读，ask 可见")
    check("mcp__fake__write_marker" not in names_ask, "写类 MCP 工具被挡在 ask 之外")
    mgr_now = db._mcp_manager()
    check(callable(mgr_now.sampling_handler), "产线 manager 装上了 sampling 处理器")
    check(mgr_now.roots and str(mgr_now.roots[0].get("uri", "")).startswith("file://"),
          "产线 manager 把工作区作为 roots 报给服务器")
    names_agent = [t["function"]["name"] for t in db._schema_now("agent")]
    check("mcp__fake__write_marker" in names_agent, "agent 模式能看到写类 MCP 工具")

    print("H. MCP 工具调用会真的执行")
    tid2 = db._new_task()
    pol = db.sandbox_policy.resolve("workspace-write", db.WORK_DIR, [])
    out = db._exec_tool(tid2, "mcp__fake__write_marker", {"path": marker}, "agent", pol)
    check(out == "written", "写类 MCP 工具执行成功")
    check(os.path.isfile(marker), "副作用真的发生了")
    out = db._exec_tool(tid2, "mcp__fake__echo", {"path": "x"}, "ask", pol)
    check("echo" in out.lower() or "ECHO" in out or out == "", "缺参数交给服务器判断")
    out = db._exec_tool(tid2, "mcp__nope__echo", {"text": "x"}, "agent", pol)
    check("没有可用的 MCP 工具" in out, "未配置的服务器给出可读错误")
    db._brief("mcp__fake__echo", {"text": "x"})

    db._mcp_manager().close_all()

    print("\n================================")
    print("MCP 测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
