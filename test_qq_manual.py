# -*- coding: utf-8 -*-
"""QQ 机器人手动 AppID / AppSecret 绑定测试。"""
import json
import os
import shutil
import sys
import tempfile
import time

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import bot_channel
import deepbuddy as db
sys.stdout, sys.stderr = _out, _err

passed = failed = 0


def check(ok, name, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, detail)


class FakeHost:
    def get_state(self, *a, **k):
        return {"ok": True, "busy": False, "events": [], "total": 0}

    def send_text(self, *a, **k):
        return {"ok": True, "task_id": "t1"}

    def stop_task(self, *a, **k):
        return {"ok": True, "stopped": False}

    def get_final(self, *a, **k):
        return {}

    def get_state(self, *a, **k):
        return {"ok": True, "busy": False, "events": [], "total": 0}


tmp = tempfile.mkdtemp(prefix="db_qq_manual_")
seen = {}
old_qq = bot_channel.BotChannel._qq_connect


async def fake_connect(self, app_id, secret, openid):
    seen["args"] = (app_id, secret, openid)
    self._set_state("qq", bound=True, connected=True, status="connected",
                    message="QQ 机器人已连接", last_active=int(time.time()))


try:
    bot_channel.BotChannel._qq_connect = fake_connect
    bc = bot_channel.BotChannel(FakeHost(), tmp)
    r = bc.qq_bind_manual("", "")
    check(r["qq"]["status"] == "error" and "AppID" in r["qq"]["message"], "空凭据给出错误提示", r)
    r = bc.qq_bind_manual("102345678", "sec-value-xyz")
    ok = False
    for _ in range(50):
        r = bc.state()
        if r["qq"].get("connected"):
            ok = True
            break
        time.sleep(0.05)
    check(ok and r["qq"]["bound"], "手动填写后连接成功", r)
    check(r["qq"].get("message") == "QQ 机器人已连接", "状态文案更新", r)
    saved = json.load(open(os.path.join(tmp, "bot_channels.json"), encoding="utf-8"))
    qq = saved.get("qq") or {}
    check(qq.get("app_id") == "102345678" and qq.get("client_secret") == "sec-value-xyz", "凭据已落盘", qq.keys())
    check(seen.get("args") == ("102345678", "sec-value-xyz", ""), "连接参数正确", seen)
    bc.shutdown()

    txt = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
    for tok in ("qqAppId", "qqSecret", "botQqManual", "bot_qq_manual", "连接已有 QQ 机器人"):
        check(tok in txt, "UI 含 " + tok)
    check("bot_qq_manual" in dir(db.Api), "Api 提供 bot_qq_manual")
finally:
    bot_channel.BotChannel._qq_connect = old_qq
    shutil.rmtree(tmp, ignore_errors=True)

print("\n==== %d passed, %d failed ====" % (passed, failed))
sys.exit(1 if failed else 0)