# -*- coding: utf-8 -*-
"""手机扫码远程控制：内置局域网 HTTP 服务 + 手机控制页 + 二维码。

设计目标：
- 电脑端 DeepBuddy 一键开启，生成带随机令牌的二维码；
- 手机 QQ / 微信「扫一扫」打开局域网地址即可绑定并远程发任务、看进度、停止任务；
- 只监听本机局域网随机端口，令牌可随时刷新，不依赖第三方机器人平台。
"""
import base64
import hmac
import io
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_APP_DIR = os.path.dirname(os.path.abspath(__file__))


def _res_path(name):
    base = getattr(sys, "_MEIPASS", _APP_DIR)
    return os.path.join(base, name)


def _lan_ip():
    """取当前局域网 IPv4；优先 UDP 路由探测，失败再遍历网卡地址。"""
    ip = ""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.6)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = ""
    finally:
        try:
            if s:
                s.close()
        except Exception:
            pass
    if ip and not ip.startswith("127."):
        return ip
    # 回退：主机名解析可能返回多个地址，挑私网段
    cands = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            a = info[4][0]
            if a and not a.startswith("127.") and a not in cands:
                cands.append(a)
    except Exception:
        pass

    def _rank(a):
        if a.startswith("192.168."):
            return 0
        if a.startswith("10."):
            return 1
        if re.match(r"^172\.(1[6-9]|2\d|3[01])\.", a):
            return 2
        return 3

    cands.sort(key=_rank)
    return cands[0] if cands else "127.0.0.1"


def _qr_data_url(text):
    """生成二维码 PNG 的 data URL。"""
    import qrcode
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                       box_size=8, border=4)
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class RemoteHub:
    """远程控制服务生命周期与设备绑定状态。"""

    def __init__(self, host):
        self.host = host
        self.lock = threading.RLock()
        self.server = None
        self.thread = None
        self.token = ""
        self.port = 0
        self.ip = ""
        self.started_at = 0.0
        self.devices = {}
        self._qr_for = ""
        self._qr_data = ""

    # ---------- 生命周期 ----------
    def start(self):
        with self.lock:
            if self.server is not None:
                return self.info()
            self.token = secrets.token_urlsafe(18)
            try:
                handler = _make_handler(self)
                srv = ThreadingHTTPServer(("0.0.0.0", 0), handler)
            except Exception as e:
                return {"ok": False, "error": "端口监听失败：%s" % e}
            srv.daemon_threads = True
            self.server = srv
            self.port = int(srv.server_address[1])
            self.ip = _lan_ip()
            self.started_at = time.time()
            self.devices = {}
            self._qr_for = ""
            self._qr_data = ""
            self.thread = threading.Thread(
                target=srv.serve_forever, kwargs={"poll_interval": 0.25},
                daemon=True, name="deepbuddy-remote")
            self.thread.start()
            return self.info()

    def stop(self):
        with self.lock:
            srv = self.server
            self.server = None
            self.thread = None
            self.token = ""
            self.port = 0
            self.started_at = 0.0
            self.devices = {}
            self._qr_for = ""
            self._qr_data = ""
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        return {"ok": True, "running": False}

    def rotate(self):
        """刷新令牌：旧二维码/旧链接立即失效，清空已绑定设备。"""
        with self.lock:
            if self.server is None:
                return self.start()
            self.token = secrets.token_urlsafe(18)
            self.devices = {}
            self._qr_for = ""
            self._qr_data = ""
            return self.info()

    # ---------- 状态 ----------
    def running(self):
        return self.server is not None

    def url(self):
        if not self.port or not self.token:
            return ""
        host = self.ip or "127.0.0.1"
        return "http://%s:%d/r/%s" % (host, self.port, self.token)

    def _public_devices(self):
        out = []
        for d in list(self.devices.values()):
            out.append({"id": d.get("id", ""), "name": d.get("name", ""),
                        "ip": d.get("ip", ""),
                        "paired_at": d.get("paired_at", 0),
                        "last_seen": d.get("last_seen", 0)})
        out.sort(key=lambda x: x.get("last_seen") or 0, reverse=True)
        return out[:12]

    def info(self):
        with self.lock:
            if self.server is None:
                return {"ok": True, "running": False, "devices": []}
            u = self.url()
            if self._qr_for != u or not self._qr_data:
                try:
                    self._qr_data = _qr_data_url(u)
                    self._qr_for = u
                except Exception as e:
                    return {"ok": False, "running": True, "error": "二维码生成失败：%s" % e,
                            "url": u, "ip": self.ip, "port": self.port}
            return {"ok": True, "running": True, "url": u, "qr": self._qr_data,
                    "ip": self.ip, "port": self.port,
                    "lan": bool(self.ip and not self.ip.startswith("127.")),
                    "devices": self._public_devices(),
                    "started_at": self.started_at}

    def pair(self, dev_id, name, ip, ua=""):
        dev_id = re.sub(r"[^a-zA-Z0-9_\-]", "", str(dev_id or ""))[:64]
        if not dev_id:
            dev_id = "dev-" + secrets.token_hex(4)
        name = re.sub(r"[\r\n\t]", " ", str(name or ""))[:48].strip() or "手机"
        now = time.time()
        with self.lock:
            old = self.devices.get(dev_id) or {}
            self.devices[dev_id] = {
                "id": dev_id, "name": name, "ip": str(ip or ""),
                "ua": str(ua or "")[:180],
                "paired_at": old.get("paired_at") or now,
                "last_seen": now,
            }
            if len(self.devices) > 30:
                items = sorted(self.devices.items(), key=lambda kv: kv[1].get("last_seen") or 0)
                for k, _ in items[:-30]:
                    self.devices.pop(k, None)
        return {"ok": True, "id": dev_id}

    def touch_device(self, dev_id):
        dev_id = re.sub(r"[^a-zA-Z0-9_\-]", "", str(dev_id or ""))[:64]
        if not dev_id:
            return
        with self.lock:
            d = self.devices.get(dev_id)
            if d:
                d["last_seen"] = time.time()

    def auth(self, token):
        tok = str(token or "")
        cur = self.token
        if not tok or not cur:
            return False
        try:
            return hmac.compare_digest(tok, cur)
        except Exception:
            return tok == cur


def _make_handler(hub):
    class Handler(BaseHTTPRequestHandler):
        server_version = "DeepBuddyRemote/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
            return

        # ---------- 工具 ----------
        def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if extra:
                    for k, v in extra.items():
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)
            except Exception:
                pass

        def _json(self, code, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False))

        def _read_json(self, limit=1048576):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except Exception:
                n = 0
            if n <= 0:
                return {}
            if n > limit:
                return {}
            try:
                raw = self.rfile.read(n)
                data = json.loads(raw.decode("utf-8", "replace"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        def _query(self):
            try:
                u = urllib.parse.urlsplit(self.path)
                q = urllib.parse.parse_qs(u.query)
                return u.path, q
            except Exception:
                return "", {}

        def _token(self, q):
            tok = ""
            if q.get("t"):
                tok = q.get("t", [""])[0]
            if not tok:
                tok = self.headers.get("X-Remote-Token") or ""
            if tok.startswith("Bearer "):
                tok = tok[7:]
            return tok

        def _device_id(self):
            return self.headers.get("X-Device-Id") or ""

        def _check_auth(self, q):
            if hub.auth(self._token(q)):
                hub.touch_device(self._device_id())
                return True
            self._json(401, {"ok": False, "error": "二维码已失效，请在电脑端重新扫码"})
            return False

        # ---------- GET ----------
        def do_GET(self):  # noqa: N802 - stdlib signature
            path, q = self._query()
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if path.startswith("/r/"):
                tok = urllib.parse.unquote(path[3:])
                if not hub.auth(tok):
                    self._send(403, _INVALID_PAGE, "text/html; charset=utf-8")
                    return
                try:
                    with open(_res_path("remote.html"), "r", encoding="utf-8") as f:
                        html = f.read()
                except Exception as e:
                    self._json(500, {"ok": False, "error": "远程控制页缺失：%s" % e})
                    return
                self._send(200, html, "text/html; charset=utf-8",
                           {"Content-Security-Policy":
                            "default-src 'self'; img-src 'self' data:; "
                            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                            "connect-src 'self'"})
                return
            if path == "/api/state":
                if not self._check_auth(q):
                    return
                try:
                    since = int((q.get("since") or ["0"])[0] or 0)
                except Exception:
                    since = 0
                tid = (q.get("tid") or [""])[0]
                try:
                    st = hub.host.get_state(tid=tid, since=since)
                    self._json(200, st if isinstance(st, dict) else {"ok": False})
                except Exception as e:
                    self._json(200, {"ok": False, "error": "读取状态失败：%s" % e})
                return
            if path == "/":
                self._send(200,
                           "<!doctype html><meta charset='utf-8'>"
                           "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                           "<body style='background:#111;color:#ddd;font-family:sans-serif;padding:28px'>"
                           "<h3>DeepBuddy 手机控制</h3><p>请使用手机 QQ / 微信扫描电脑端二维码进入。</p>",
                           "text/html; charset=utf-8")
                return
            self._json(404, {"ok": False, "error": "not found"})

        # ---------- POST ----------
        def do_POST(self):  # noqa: N802 - stdlib signature
            path, q = self._query()
            if not self._check_auth(q):
                # 可能带 body，尽量读掉避免连接重置
                try:
                    self._read_json()
                except Exception:
                    pass
                return
            data = self._read_json()
            ip = self.client_address[0] if self.client_address else ""
            ua = self.headers.get("User-Agent") or ""
            if path == "/api/pair":
                r = hub.pair(data.get("id"), data.get("name"), ip, ua)
                self._json(200, r)
                return
            if path == "/api/send":
                text = str(data.get("text") or "").strip()
                if not text:
                    self._json(200, {"ok": False, "error": "内容为空"})
                    return
                if len(text) > 6000:
                    self._json(200, {"ok": False, "error": "内容过长（最多 6000 字）"})
                    return
                try:
                    r = hub.host.send_text(text)
                except Exception as e:
                    r = {"ok": False, "error": "发送失败：%s" % e}
                if isinstance(r, dict) and r.get("task_id") and r.get("ok", True):
                    hub.pair(data.get("device_id"), data.get("device_name"), ip, ua)
                self._json(200, r if isinstance(r, dict) else {"ok": False, "error": "发送失败"})
                return
            if path == "/api/stop":
                tid = str(data.get("tid") or "")
                try:
                    r = hub.host.stop_task(tid)
                except Exception as e:
                    r = {"ok": False, "error": "停止失败：%s" % e}
                self._json(200, r if isinstance(r, dict) else {"ok": True})
                return
            self._json(404, {"ok": False, "error": "not found"})

    return Handler


_INVALID_PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>二维码已失效 · DeepBuddy</title>
<style>body{margin:0;background:#111318;color:#eef1f6;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;
display:flex;align-items:center;justify-content:center;min-height:100vh;padding:24px;text-align:center}
.card{max-width:340px;padding:28px 22px;border:1px solid rgba(255,255,255,.1);border-radius:18px;background:#191c23}
h1{font-size:18px;margin:0 0 10px}p{font-size:13px;line-height:1.7;color:#9aa3b2;margin:0}</style>
<body><div class="card"><h1>二维码已失效</h1>
<p>请回到电脑上的 DeepBuddy，打开「手机扫码控制」并重新扫描最新二维码。</p></div></body></html>"""