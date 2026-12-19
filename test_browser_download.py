# -*- coding: utf-8 -*-
"""browser_download 测试：直链下载、点击按钮/文字下载、路径保存、超时与错误提示。"""
import http.server
import os
import socketserver
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import browser_tools

_out, _err = sys.stdout, sys.stderr
import deepbuddy as db
import fc_protocol
import tool_args
sys.stdout, sys.stderr = _out, _err

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


PAYLOAD = b"DeepBuddy-browser-download-test-" * 300
HTML = """<!doctype html><html><body>
<a id="dlsel" href="/file?id=1">按选择器下载</a><br>
<a href="/file?id=2">点文字下载</a><br>
<a id="dataDl" href="data:text/plain;charset=utf-8,hello-data-download" download="data-dl.txt">数据链接</a>
</body></html>""".encode("utf-8")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/file"):
            data = PAYLOAD
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="test-file.bin"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path.startswith("/named"):
            data = b"named-file-content"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="report 2026.txt"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(HTML)))
        self.end_headers()
        self.wfile.write(HTML)

    def log_message(self, *a):
        pass


srv = socketserver.TCPServer(("127.0.0.1", 0), Handler)
PORT = srv.server_address[1]
BASE = "http://127.0.0.1:%d" % PORT
threading.Thread(target=srv.serve_forever, daemon=True).start()
tmp = tempfile.mkdtemp(prefix="db_browser_dl_")
bc = None
try:
    bc = browser_tools.BrowserSession(tmp, headless=True)

    # 1) 直链下载，默认保存到工作目录、沿用服务器文件名
    r = bc.call(bc.download, url=BASE + "/file", wait_timeout=20, timeout=40)
    p1 = os.path.join(tmp, "test-file.bin")
    check("直链下载返回已下载", "已下载：" in r and p1 in r, r[:200])
    check("直链下载文件已落盘", os.path.isfile(p1), p1)
    check("直链下载内容完整", os.path.isfile(p1) and open(p1, "rb").read() == PAYLOAD)

    # 2) 同名再下一次自动加序号，不覆盖
    r2 = bc.call(bc.download, url=BASE + "/named", wait_timeout=20, timeout=40)
    check("服务器文件名含空格正常保存", os.path.isfile(os.path.join(tmp, "report 2026.txt")), r2[:160])
    r3 = bc.call(bc.download, url=BASE + "/named", wait_timeout=20, timeout=40)
    check("同名下载不覆盖已有文件", os.path.isfile(os.path.join(tmp, "report 2026_1.txt")), r3[:160])

    # 3) 指定相对路径与子目录
    r4 = bc.call(bc.download, url=BASE + "/file", path="sub/dir/custom.bin",
                 wait_timeout=20, timeout=40)
    p4 = os.path.join(tmp, "sub", "dir", "custom.bin")
    check("指定相对路径保存", os.path.isfile(p4) and "custom.bin" in r4, r4[:180])
    check("指定路径内容正确", os.path.isfile(p4) and open(p4, "rb").read() == PAYLOAD)

    # 4) 指定目录保存
    os.makedirs(os.path.join(tmp, "mydir"), exist_ok=True)
    r5 = bc.call(bc.download, url=BASE + "/named", path=os.path.join(tmp, "mydir"),
                 wait_timeout=20, timeout=40)
    check("path 为目录时保存到目录内", os.path.isfile(os.path.join(tmp, "mydir", "report 2026.txt")), r5[:180])

    # 5) 打开页面后按 CSS 选择器点击下载
    r6 = bc.call(bc.download, url=BASE + "/page", selector="#dlsel", path="sel.bin",
                 wait_timeout=20, timeout=40)
    p6 = os.path.join(tmp, "sel.bin")
    check("点击 CSS 选择器捕获下载", os.path.isfile(p6) and open(p6, "rb").read() == PAYLOAD, r6[:180])

    # 6) 按可见文字点击下载
    r7 = bc.call(bc.download, url=BASE + "/page", text="点文字下载", path="txt.bin",
                 wait_timeout=20, timeout=40)
    p7 = os.path.join(tmp, "txt.bin")
    check("按可见文字点击捕获下载", os.path.isfile(p7) and open(p7, "rb").read() == PAYLOAD, r7[:180])

    # 7) 页面内 data: 链接下载
    r8 = bc.call(bc.download, url=BASE + "/page", selector="#dataDl", path="data.txt",
                 wait_timeout=20, timeout=40)
    p8 = os.path.join(tmp, "data.txt")
    check("data 链接下载保存", os.path.isfile(p8) and "hello-data-download" in open(p8, "r", encoding="utf-8").read(), r8[:180])

    # 8) 直接打开普通网页不触发下载：快速给出明确提示，不傻等超时
    t0 = time.time()
    try:
        bc.call(bc.download, url=BASE + "/page", wait_timeout=20, timeout=40)
        ok_html = False
        msg_html = ""
    except Exception as e:
        msg_html = str(e)
        ok_html = ("网页" in msg_html or "没有触发" in msg_html) and (time.time() - t0) < 5
    check("直接打开网页不触发下载时给出明确提示", ok_html, msg_html[:180])

    # 9) 点击一个不触发下载的元素：超时报错可读
    try:
        bc.call(bc.download, url=BASE + "/page", selector="#no-such-button", wait_timeout=3, timeout=20)
        msg_to = ""
    except Exception as e:
        msg_to = str(e)
    check("点击无下载元素时返回错误提示", ("失败" in msg_to or "超时" in msg_to), msg_to[:180])

    # 10) 工具入口与参数层
    r_tool = browser_tools.tool_browser_download({"url": BASE + "/file"}, base_dir=tmp)
    check("工具入口可调用并返回保存路径", "已下载：" in r_tool and "test-file" in r_tool, r_tool[:180])
    r_bad = browser_tools.tool_browser_download({}, base_dir=tmp)
    check("工具入口空参数返回可读错误", "至少需要" in r_bad, r_bad[:120])
    clean, err = tool_args.normalize("browser_download", {"link": BASE + "/file", "save_path": "a.bin", "seconds": 15})
    check("参数别名映射 link/save_path/seconds", err is None and clean.get("url", "").endswith("/file")
          and clean.get("path") == "a.bin" and clean.get("timeout") == 15, (clean, err))
    clean2, err2 = tool_args.normalize("browser_download", {"path": "a.bin"})
    check("参数层拦截缺少 url/selector/text", err2 is not None and "缺少必填参数" in str(err2), err2)
    check("工具已注册到 deepbuddy.TOOLS", "browser_download" in db.TOOLS)
    check("工具不在只读白名单", "browser_download" not in db.READ_ONLY_TOOLS)
    sch = fc_protocol.schema_of("browser_download")
    props = (sch or {}).get("function", {}).get("parameters", {}).get("properties", {})
    check("协议 schema 含 url/selector/text/path/timeout",
          all(k in props for k in ("url", "selector", "text", "path", "timeout")), list(props))
    _safe = browser_tools._safe_filename('a/b:"c"?*.txt')
    check("文件名清洗去掉非法字符", _safe.startswith("b") and _safe.endswith(".txt")
          and not any(c in _safe for c in '<>:"/\\|?*'), _safe)
finally:
    if bc:
        try:
            bc.close()
        except Exception:
            pass
    srv.shutdown()

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)