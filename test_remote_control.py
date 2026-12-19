# -*- coding: utf-8 -*-
"""手机扫码远程控制：后端服务、二维码与接口回归测试。"""
import base64
import io
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import remote_control as rc

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


class FakeHost:
    def __init__(self):
        self.sent = []
        self.stopped = []
        self.busy = False

    def get_state(self, tid="", since=0):
        events = [{"kind": "user", "text": "你好"}, {"kind": "final", "text": "完成"}]
        return {"ok": True, "app": "DeepBuddy", "version": "1.3.0", "busy": self.busy,
                "task_id": "abcdef123456", "title": "测试任务", "model": "demo",
                "events": events[since:], "total": len(events)}

    def send_text(self, text):
        if self.busy:
            return {"ok": False, "error": "忙"}
        self.busy = True
        self.sent.append(text)
        tid = "abcdef123456"
        return {"ok": True, "task_id": tid}

    def stop_task(self, tid=""):
        self.stopped.append(tid)
        self.busy = False
        return {"ok": True, "stopped": True}


def req(url, data=None, headers=None):
    h = headers or {}
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=body, headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


host = FakeHost()
hub = rc.RemoteHub(host)
info = hub.start()
check("服务启动成功", info.get("ok") and info.get("running"), info)
check("返回二维码图片", str(info.get("qr", "")).startswith("data:image/png;base64,"))
check("返回控制链接", "/r/" in str(info.get("url", "")), info.get("url"))
check("链接包含端口", (":%d/" % info.get("port", 0)) in info.get("url", ""))
qr_raw = base64.b64decode(info["qr"].split(",", 1)[1])
try:
    from PIL import Image
    im = Image.open(io.BytesIO(qr_raw))
    check("二维码是有效 PNG", im.size[0] > 100 and im.size[1] > 100, im.size)
except Exception as e:
    check("二维码是有效 PNG", False, e)

base = "http://127.0.0.1:%d" % info["port"]
token = info["url"].rsplit("/r/", 1)[1]

code, html = req(base + "/r/" + token)
check("扫码页面可打开", code == 200 and "DeepBuddy 手机控制" in html, code)
code, _ = req(base + "/r/not-a-token")
check("错误令牌被拒绝", code == 403, code)
code, _ = req(base + "/api/state")
check("状态接口必须带令牌", code == 401, code)
code, txt = req(base + "/api/state?t=" + token + "&since=0")
d = json.loads(txt)
check("状态接口返回事件", code == 200 and d.get("ok") and len(d.get("events", [])) == 2, txt[:120])

code, txt = req(base + "/api/pair?t=" + token, {"id": "dev1", "name": "iPhone · 微信"})
check("扫码后可绑定设备", code == 200 and json.loads(txt).get("ok"), txt)
st = hub.info()
check("设备列表出现已绑定手机", len(st.get("devices", [])) == 1 and "iPhone" in st["devices"][0]["name"], st.get("devices"))

code, txt = req(base + "/api/send?t=" + token, {"text": "帮我整理文件", "device_id": "dev1", "device_name": "iPhone · 微信"})
d = json.loads(txt)
check("手机端可发送任务", code == 200 and d.get("ok") and d.get("task_id") == "abcdef123456", txt)
check("任务文本传到后端", host.sent == ["帮我整理文件"], host.sent)

code, txt = req(base + "/api/stop?t=" + token, {"tid": "abcdef123456"})
d = json.loads(txt)
check("手机端可停止任务", code == 200 and d.get("stopped") and host.stopped == ["abcdef123456"], txt)

old_token = token
newinfo = hub.rotate()
new_token = newinfo["url"].rsplit("/r/", 1)[1]
check("刷新二维码后令牌改变", new_token != old_token)
check("刷新后清空已绑定设备", not newinfo.get("devices"))
code, _ = req(base + "/api/state?t=" + old_token)
check("旧二维码立即失效", code == 401, code)
code, _ = req(base + "/api/state?t=" + new_token)
check("新令牌可用", code == 200, code)

hub.stop()
check("服务可关闭", hub.running() is False and hub.info().get("running") is False)

# 版本与接口接线
_out, _err = sys.stdout, sys.stderr
import deepbuddy as db
sys.stdout, sys.stderr = _out, _err
check("版本号升级为 1.5.0-preview", db.APP_VERSION == "1.5.0-preview", db.APP_VERSION)
for n in ("remote_start", "remote_status", "remote_refresh", "remote_stop", "remote_take_pending"):
    check("Api 含 " + n, hasattr(db.Api, n))
html_ui = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui.html"), encoding="utf-8").read()
for tok in ('id="btnRemote"', 'id="remoteModal"', "openRemoteModal", "remote_take_pending",
            "attachRemoteTask", 'id="rmQr"', "手机扫码控制"):
    check("UI 含 " + tok, tok in html_ui)
for tok in ("QQ", "微信", "扫一扫"):
    check("界面提示 " + tok, tok in html_ui)

print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)