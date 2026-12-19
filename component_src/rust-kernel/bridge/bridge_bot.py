"""DeepBuddy 探索版（Rust）微信 / QQ 机器人桥接。

运行在后台（pythonw，无窗口），复用 D:\\DeepBuddy\\bot_channel.py 的扫码绑定与消息接入，
并把聊天消息通过本机 Rust 版的内置远程控制接口转交给桌面端执行。

仅监听 127.0.0.1:8766，只供本机 Rust 客户端访问。
"""
import json
import os
import sys
import threading
import time
import traceback
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.dirname(BASE)
DATA_DIR = os.environ.get("DB_BOT_DATA_DIR", r"D:\DeepBuddy")
REMOTE_PORT = int(os.environ.get("DB_REMOTE_PORT", "8765"))
HOST_PORT = int(os.environ.get("DB_BRIDGE_PORT", "8766"))

sys.path.insert(0, r"D:\DeepBuddy")
import bot_channel  # noqa: E402

LOG_PATH = os.path.join(APP_ROOT, "data", "bridge.log")


def log(msg):
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


class RustHost:
    """BotChannel 需要的宿主接口，转发给 Rust 桌面端内置远程控制服务。"""

    def __init__(self, port):
        self.base = "http://127.0.0.1:%d" % port
        self.task_id = ""
        self._lock = threading.Lock()

    def _get(self, path, timeout=2.0):
        req = urllib.request.Request(self.base + path, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def _post(self, path, payload=None, timeout=3.0):
        data = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            self.base + path, data=data, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def get_state(self, tid="", since=0):
        try:
            st = self._get("/api/host/get_state")
        except Exception as e:
            return {"ok": False, "busy": False, "total": 0, "events": [], "error": str(e)}
        events = []
        lines = st.get("events") or []
        for line in lines:
            events.append({"kind": "status", "text": str(line)})
        busy = bool(st.get("running"))
        if not busy and (st.get("status") in ("done", "error")):
            events.append({"kind": "final" if st.get("status") == "done" else "error",
                           "text": str(st.get("final_text") or "")})
        return {
            "ok": True,
            "busy": busy,
            "title": str(st.get("text") or "")[:40],
            "task_id": self.task_id,
            "total": len(events),
            "events": events,
            "status": st.get("status"),
        }

    def send_text(self, text, conv_key=""):
        try:
            st = self._get("/api/host/get_state")
            if st.get("running"):
                return {"ok": False, "error": "电脑上已有任务正在运行"}
            res = self._post("/api/host/send_text", {"text": text}, timeout=8.0)
            if res.get("ok"):
                with self._lock:
                    self.task_id = str(res.get("task_id") or "")
            return res
        except Exception as e:
            log("send_text failed: %r" % (e,))
            return {"ok": False, "error": str(e)}

    def stop_task(self, *_args):
        try:
            st = self._get("/api/host/get_state")
            was_busy = bool(st.get("running"))
            self._post("/api/host/stop_task", {})
            return {"ok": True, "stopped": was_busy}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def get_final(self, tid=""):
        try:
            st = self._get("/api/host/get_state")
            fin = self._get("/api/host/get_final")
            kind = "final"
            if st.get("status") == "error":
                kind = "error"
            text = str(fin.get("text") or st.get("final_text") or "")
            if kind == "final" and not text.strip():
                text = "任务已结束。"
            return {"kind": kind, "text": text}
        except Exception as e:
            return {"kind": "error", "text": str(e)}


def _qr_data_url_from_text(text):
    # bot_channel 自己生成 data URL；这里兼容纯文本
    if not text:
        return ""
    if text.startswith("data:"):
        return text
    return ""


_BOT = None


def bot_state():
    try:
        st = _BOT.state()
        for p in ("wechat", "qq"):
            item = st.get(p) or {}
            qr = item.get("qr") or ""
            if qr and not qr.startswith("data:"):
                item["qr"] = _qr_data_url_from_text(qr)
        st["remote_port"] = REMOTE_PORT
        return st
    except Exception as e:
        return {"ok": False, "error": str(e), "wechat": {}, "qq": {}, "machine": {}}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/state":
            self._send(200, bot_state())
        elif path == "/health":
            self._send(200, {"ok": True})
        else:
            self._send(404, {"ok": False})

    def do_POST(self):
        path = self.path.split("?")[0]
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            try:
                self.rfile.read(length)
            except Exception:
                pass
        try:
            if path == "/wechat/qr":
                self._send(200, _BOT.wechat_start_qr())
            elif path == "/wechat/unbind":
                self._send(200, _BOT.wechat_unbind())
            elif path == "/qq/qr":
                self._send(200, _BOT.qq_start_qr())
            elif path == "/qq/unbind":
                self._send(200, _BOT.qq_unbind())
            else:
                self._send(404, {"ok": False})
        except Exception as e:
            log("POST %s failed: %s" % (path, traceback.format_exc()))
            self._send(200, {"ok": False, "error": str(e), **bot_state()})


def main():
    global _BOT
    port = REMOTE_PORT
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except Exception:
            pass
    host = RustHost(port)
    try:
        _BOT = bot_channel.BotChannel(host, DATA_DIR)
    except Exception:
        log("BotChannel init failed: " + traceback.format_exc())
        raise
    log("bridge started: remote=%d host=%d data=%s" % (port, HOST_PORT, DATA_DIR))
    srv = ThreadingHTTPServer(("127.0.0.1", HOST_PORT), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()