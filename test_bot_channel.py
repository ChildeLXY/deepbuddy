# -*- coding: utf-8 -*-
"""手机机器人通道（微信 / QQ 扫码绑定 + 聊天式远程控制）测试。

覆盖：
- 状态与持久化、二维码生成（真实调用微信 / QQ 官方绑定接口，只生成不确认）
- 聊天指令：帮助 / 状态 / 新对话 / 停止
- 任务生命周期：启动 -> 进度 -> 最终结果；同一会话继续；忙碌拒绝；停止
- 微信 / QQ 消息来源鉴权（仅绑定者本人有效）
- DeepBuddy Api 接入与会话续聊
- 界面静态检查（弹窗、按钮、版本号、无外部产品名称）
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db
import bot_channel

sys.stdout, sys.stderr = _out, _err

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def run_coro(bc, coro, timeout=15):
    fut = asyncio.run_coroutine_threadsafe(coro, bc._loop)
    return fut.result(timeout=timeout)


def wait_for(fn, timeout=6.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(interval)
    return False


class FakeHost:
    """模拟 DeepBuddy 任务宿主：支持多轮续聊、工具事件、最终结果、停止。"""

    def __init__(self, delay=0.15):
        self.delay = delay
        self.lock = threading.RLock()
        self.tasks = {}
        self.sessions = {}
        self.calls = []

    def _running(self):
        return [(k, t) for k, t in self.tasks.items() if not t.get("done")]

    def send_text(self, text, conv_key=""):
        text = str(text or "").strip()
        with self.lock:
            self.calls.append((text, conv_key))
            if self._running():
                return {"ok": False, "error": "电脑上已有任务正在运行"}
            if not text:
                return {"ok": False, "error": "内容为空"}
            prev = self.sessions.get(conv_key) if conv_key else None
            continued = bool(prev and prev in self.tasks)
            tid = prev if continued else uuid.uuid4().hex[:12]
            if not continued:
                self.tasks[tid] = {"events": [], "done": False, "title": text[:24],
                                   "cancel": threading.Event(), "turn": 0}
            t = self.tasks[tid]
            t["done"] = False
            t["turn"] = int(t.get("turn") or 0) + 1
            turn = t["turn"]
            t["title"] = text[:24]
            t["cancel"] = threading.Event()
            t["events"].append({"kind": "user", "text": text})
            t["events"].append({"kind": "status", "text": "正在思考…"})
            if conv_key:
                self.sessions[conv_key] = tid

        def _work():
            time.sleep(self.delay)
            with self.lock:
                if t["done"]:
                    return
                t["events"].append({"kind": "tool", "tool": "read_file", "args": "{\"path\":\"a.txt\"}"})
            time.sleep(self.delay)
            with self.lock:
                if t["done"]:
                    return
                t["events"].append({"kind": "status", "text": "整理结果中…"})
            time.sleep(self.delay)
            with self.lock:
                if t["done"]:
                    return
                t["events"].append({"kind": "final", "text": "第%d轮完成：文件已经整理好。" % turn})
                t["done"] = True

        threading.Thread(target=_work, daemon=True).start()
        return {"ok": True, "task_id": tid, "model": "fake", "continued": continued}

    def get_state(self, tid="", since=0):
        with self.lock:
            running = self._running()
            if tid and tid in self.tasks:
                k, t = tid, self.tasks[tid]
            elif running:
                k, t = running[-1]
            else:
                k = next(reversed(self.tasks), "") if self.tasks else ""
                t = self.tasks.get(k) or {}
            raw = list(t.get("events") or [])
            total = len(raw)
            try:
                since = max(0, min(int(since or 0), total))
            except Exception:
                since = 0
            events = []
            for ev in raw[since:]:
                kind = str(ev.get("kind") or "")
                if kind not in ("user", "status", "final", "error", "cancel", "tool"):
                    continue
                item = {"kind": kind, "t": ""}
                if kind == "tool":
                    item["tool"] = ev.get("tool") or ""
                    item["args"] = ev.get("args") or ""
                else:
                    item["text"] = str(ev.get("text") or "")[:4000]
                events.append(item)
            busy = bool(t and not t.get("done"))
            return {"ok": True, "app": "DeepBuddy", "version": db.APP_VERSION,
                    "busy": busy, "task_id": k, "title": t.get("title") or "",
                    "events": events, "total": total}

    def get_final(self, tid):
        with self.lock:
            t = self.tasks.get(tid) or {}
            for ev in reversed(list(t.get("events") or [])):
                kind = str(ev.get("kind") or "")
                if kind in ("final", "error", "cancel"):
                    return {"kind": kind, "text": str(ev.get("text") or "")}
        return {}

    def stop_task(self, tid=""):
        with self.lock:
            running = self._running()
            if not running:
                return {"ok": True, "stopped": False}
            k, t = running[-1]
            t["done"] = True
            t["events"].append({"kind": "cancel", "text": "已停止"})
            return {"ok": True, "stopped": True, "task_id": k}


def make_bc(delay=0.15):
    tmp = tempfile.mkdtemp(prefix="db_bot_")
    host = FakeHost(delay=delay)
    bc = bot_channel.BotChannel(host, tmp)
    return bc, host, tmp


def cleanup(bc, tmp):
    try:
        bc.shutdown()
    except Exception:
        pass
    time.sleep(0.15)
    shutil.rmtree(tmp, ignore_errors=True)


# ================= 1. 初始状态与凭据隔离 =================
bc, host, tmp = make_bc()
try:
    st = bc.state()
    check("初始状态 ok", st.get("ok") is True, st)
    check("微信初始未绑定", st["wechat"]["bound"] is False and st["wechat"]["status"] == "unbound", st["wechat"])
    check("QQ 初始未绑定", st["qq"]["bound"] is False and st["qq"]["status"] == "unbound", st["qq"])
    dump = json.dumps(st, ensure_ascii=False)
    check("状态不含敏感字段", all(k not in dump for k in ("token", "secret", "client_secret")), dump[:200])

    # 帮助
    sent = []
    async def _send(t):
        sent.append(t)
    run_coro(bc, bc._handle_incoming("wechat", "wechat:owner1", "帮助", _send))
    check("帮助指令返回说明", any("DeepBuddy 手机机器人指令" in x and "停止" in x for x in sent), sent)
    # 状态（空闲）
    sent.clear()
    run_coro(bc, bc._handle_incoming("wechat", "wechat:owner1", "状态", _send))
    check("空闲状态提示", any("没有正在运行的任务" in x for x in sent), sent)

    # ================= 2. 任务完整流程 =================
    sent.clear()
    def send_msg(t):
        return run_coro(bc, bc._handle_incoming("wechat", "wechat:owner1", t, _send))
    send_msg("帮我整理下载文件夹")
    check("收到任务立即回执", any("收到，开始执行" in x for x in sent), sent)
    check("进度/最终结果回传", wait_for(lambda: any("任务完成" in x and "第1轮完成" in x for x in sent), 8), sent)
    check("进度包含工具提示", any("正在执行：read_file" in x for x in sent), sent)
    with host.lock:
        tid1 = host.sessions.get("wechat:owner1")
    check("会话映射已记录", bool(tid1) and tid1 in host.tasks, host.sessions)
    saved = json.load(open(os.path.join(tmp, "bot_channels.json"), encoding="utf-8"))
    check("会话映射已持久化", saved.get("sessions", {}).get("wechat:owner1") == tid1, saved.get("sessions"))

    # 同一会话继续：复用 tid，且不会把上一轮 final 当成本轮结果
    sent.clear()
    host.delay = 0.12
    send_msg("再按日期分一下")
    check("继续任务提示", any("继续执行" in x for x in sent), sent)
    check("第二轮结果回传", wait_for(lambda: any("任务完成" in x and "第2轮完成" in x for x in sent), 8), sent)
    time.sleep(1.2)
    finals = [x for x in sent if "任务完成" in x]
    check("续聊只回传本轮最终结果", len(finals) == 1 and "第1轮完成" not in "".join(finals), finals)
    with host.lock:
        tid2 = host.sessions.get("wechat:owner1")
    check("续聊复用同一个 task_id", tid2 == tid1, (tid1, tid2))

    # 新对话
    sent.clear()
    run_coro(bc, bc._handle_incoming("wechat", "wechat:owner1", "新对话", _send))
    check("新对话提示", any("已开启新对话" in x for x in sent), sent)
    saved = json.load(open(os.path.join(tmp, "bot_channels.json"), encoding="utf-8"))
    check("新对话清掉会话映射", "wechat:owner1" not in (saved.get("sessions") or {}), saved.get("sessions"))

    # 忙碌拒绝 + 状态 + 停止
    host.delay = 0.8
    sent.clear()
    send_msg("跑到一半的任务")
    check("新任务启动回执", any("收到，开始执行" in x for x in sent), sent)
    time.sleep(0.1)
    sent.clear()
    send_msg("再发一条")
    check("运行中拒绝新任务", any("已有任务正在运行" in x and "停止" in x for x in sent), sent)
    sent.clear()
    send_msg("状态")
    check("运行中状态显示标题", any("正在运行任务" in x and "跑到一半的任务" in x for x in sent), sent)
    sent.clear()
    send_msg("停止")
    check("停止指令回执", any("已发送停止指令" in x for x in sent), sent)
    check("停止后结果提示", wait_for(lambda: any("任务已停止" in x for x in sent), 5), sent)
    with host.lock:
        check("停止后没有运行中任务", not host._running(), host._running())
finally:
    cleanup(bc, tmp)

# ================= 3. 来源鉴权 =================
bc, host, tmp = make_bc(delay=0.1)
try:
    # --- 微信 ---
    from wechat_openclaw.models import (WeChatMessage, MessageItem, TextItem,
                                        WeChatMessageItemType, WeChatMessageType)
    wc_sent = []
    class FakeWxClient:
        async def send_text(self, to_user_id, text, context_token=None):
            wc_sent.append((to_user_id, text, context_token))
            return "cid"
    bc._wechat_user_id = "owner_wx"
    def _wx_msg(uid, text, token):
        return WeChatMessage(
            from_user_id=uid, to_user_id="bot", message_type=WeChatMessageType.USER,
            context_token=token,
            item_list=[MessageItem(type=WeChatMessageItemType.TEXT, text_item=TextItem(text=text))])
    fake_client = FakeWxClient()
    run_coro(bc, bc._on_wechat_message(_wx_msg("stranger", "帮我删文件", "tok-x"), fake_client))
    time.sleep(0.2)
    check("微信陌生人消息被忽略", len(wc_sent) == 0 and len(host.calls) == 0, wc_sent)
    run_coro(bc, bc._on_wechat_message(_wx_msg("owner_wx", "帮我整理文件", "tok-1"), fake_client))
    check("微信本人消息被处理", wait_for(lambda: any("收到，开始执行" in x[1] for x in wc_sent), 5), wc_sent)
    check("微信回复携带 context_token", all(x[2] == "tok-1" for x in wc_sent) and len(wc_sent) > 0, wc_sent)
    check("微信最终结果回传", wait_for(lambda: any("任务完成" in x[1] for x in wc_sent), 6), wc_sent)

    # --- QQ ---
    qq_sent = []
    class FakeQQApi:
        async def send_text(self, scope, chat_id, content, *, reply_to=None, markdown=True, **kw):
            qq_sent.append({"scope": scope, "chat_id": chat_id, "content": content,
                            "reply_to": reply_to, "markdown": markdown})
            return {"id": "ok"}
    bc._data["qq"] = {"app_id": "appid", "client_secret": "secret", "user_openid": "owner_qq"}
    fake_api = FakeQQApi()
    raw_other = {"id": "m-other", "content": "帮我删文件", "author": {"user_openid": "stranger"},
                 "timestamp": "2026-12-16T12:00:00+08:00"}
    run_coro(bc, bc._on_qq_event("C2C_MESSAGE_CREATE", raw_other, fake_api))
    time.sleep(0.2)
    check("QQ 陌生人消息被忽略", len(qq_sent) == 0, qq_sent)
    raw_group = {"id": "m-group", "content": "帮我整理", "author": {"member_openid": "owner_qq"},
                 "group_openid": "g1", "timestamp": "2026-12-16T12:00:00+08:00"}
    run_coro(bc, bc._on_qq_event("GROUP_AT_MESSAGE_CREATE", raw_group, fake_api))
    time.sleep(0.2)
    check("QQ 群聊消息不开放控制", len(qq_sent) == 0, qq_sent)
    raw_owner = {"id": "m-1", "content": "帮我整理文件", "author": {"user_openid": "owner_qq"},
                 "timestamp": "2026-12-16T12:00:00+08:00"}
    run_coro(bc, bc._on_qq_event("C2C_MESSAGE_CREATE", raw_owner, fake_api))
    check("QQ 本人消息被处理", wait_for(lambda: any("收到，开始执行" in x["content"] for x in qq_sent), 5), qq_sent)
    check("QQ 回复为纯文本并引用原消息",
          all(x["markdown"] is False and x["reply_to"] == "m-1" and x["scope"] == "c2c" for x in qq_sent),
          qq_sent)
    check("QQ 最终结果回传", wait_for(lambda: any("任务完成" in x["content"] for x in qq_sent), 6), qq_sent)
finally:
    cleanup(bc, tmp)

# ================= 4. 二维码真实生成（不确认绑定） =================
bc, host, tmp = make_bc()
try:
    r = bc.wechat_start_qr()
    ws = r.get("wechat") or {}
    check("微信二维码生成", ws.get("status") in ("waiting", "starting") and
          str(ws.get("qr") or "").startswith("data:image/png;base64,") and len(str(ws.get("qr") or "")) > 500,
          {k: (str(v)[:50] if k == "qr" else v) for k, v in ws.items()})
    check("微信二维码提示文案", "微信" in str(ws.get("message") or ""), ws.get("message"))
    r = bc.wechat_unbind()
    check("微信解绑恢复未绑定", r["wechat"]["bound"] is False and r["wechat"]["status"] == "unbound", r["wechat"])

    r = bc.qq_start_qr()
    ok_qr = wait_for(lambda: str((bc.state().get("qq") or {}).get("qr") or "").startswith("data:image/png;base64,"), 8)
    qs = bc.state().get("qq") or {}
    check("QQ 二维码生成", ok_qr and qs.get("status") == "waiting", {k: (str(v)[:50] if k == "qr" else v) for k, v in qs.items()})
    check("QQ 二维码提示文案", "QQ" in str(qs.get("message") or ""), qs.get("message"))
    r = bc.qq_unbind()
    check("QQ 解绑恢复未绑定", r["qq"]["bound"] is False and r["qq"]["status"] == "unbound", r["qq"])
finally:
    cleanup(bc, tmp)

# ================= 4b. 绑定确认与重启自动重连（模拟 SDK 连接） =================
bc, host, tmp = make_bc()
orig_connect = bot_channel.BotChannel._wechat_connect
try:
    captured = {}

    calls = {"n": 0}

    async def fake_fetch():
        return "qr-value-1", "https://liteapp.weixin.qq.com/q/test"

    async def fake_poll(http, qr):
        calls["n"] += 1
        if calls["n"] == 1:
            await asyncio.sleep(0.4)
            return {"status": "scaned"}
        return {"status": "confirmed", "ilink_bot_id": "bot-001", "bot_token": "tok-001",
                "baseurl": "https://ilinkai.weixin.qq.com", "ilink_user_id": "owner_wx"}

    async def fake_connect(self, creds):
        captured.update(creds)
        self._set_state("wechat", bound=True, connected=True, status="connected",
                        qr="", message="已连接")

    bc._wechat_fetch_qr = fake_fetch
    bc._wechat_poll_qr = fake_poll
    bot_channel.BotChannel._wechat_connect = fake_connect
    r = bc.wechat_start_qr()
    check("微信扫码后进入等待确认", r["wechat"]["status"] in ("waiting", "starting"), r["wechat"]["status"])
    ok_scan = wait_for(lambda: bc.state()["wechat"].get("status") == "scaned", 4)
    check("微信已扫码状态提示", ok_scan and "已扫码" in bc.state()["wechat"].get("message", ""), bc.state()["wechat"])
    ok = wait_for(lambda: bc.state()["wechat"].get("connected") is True, 6)
    check("微信确认后自动连接", ok, bc.state()["wechat"])
    check("微信确认凭据保存", captured.get("bot_token") == "tok-001" and captured.get("account_id") == "bot-001", captured)
    saved = json.load(open(os.path.join(tmp, "bot_channels.json"), encoding="utf-8"))
    check("微信凭据写入本地配置", (saved.get("wechat") or {}).get("credentials", {}).get("bot_token") == "tok-001", saved.get("wechat"))
    check("确认后状态清除二维码", not bc.state()["wechat"].get("qr") and bc.state()["wechat"].get("bound") is True)
    r = bc.wechat_unbind()
    check("确认后解绑恢复未绑定", r["wechat"]["status"] == "unbound", r["wechat"])
finally:
    bot_channel.BotChannel._wechat_connect = orig_connect
    cleanup(bc, tmp)

# 重启自动恢复：带凭据启动时自动调用连接
bc, host, tmp = make_bc()
cleanup(bc, tmp)
tmp2 = tempfile.mkdtemp(prefix="db_bot_resume_")
data = {
    "wechat": {"credentials": {"bot_token": "t", "account_id": "a", "base_url": "", "user_id": "u"},
               "enabled": True},
    "qq": {"app_id": "app", "client_secret": "sec", "user_openid": "openid", "enabled": True},
    "sessions": {},
}
json.dump(data, open(os.path.join(tmp2, "bot_channels.json"), "w", encoding="utf-8"))
got = {}


async def fake_connect_wc(self, creds):
    got["wechat"] = dict(creds)
    self._set_state("wechat", bound=True, connected=True, status="connected", qr="", message="ok")


async def fake_connect_qq(self, app_id, secret, openid):
    got["qq"] = (app_id, secret, openid)
    self._set_state("qq", bound=True, connected=True, status="connected", qr="", message="ok")


old_wc_c, old_qq_c = bot_channel.BotChannel._wechat_connect, bot_channel.BotChannel._qq_connect
try:
    bot_channel.BotChannel._wechat_connect = fake_connect_wc
    bot_channel.BotChannel._qq_connect = fake_connect_qq
    bc2 = bot_channel.BotChannel(FakeHost(), tmp2)
    ok = wait_for(lambda: got.get("wechat") and got.get("qq"), 5)
    check("重启后自动重连微信与 QQ", ok and bc2.state()["wechat"]["connected"] and bc2.state()["qq"]["connected"], got)
    bc2.shutdown()
finally:
    bot_channel.BotChannel._wechat_connect = old_wc_c
    bot_channel.BotChannel._qq_connect = old_qq_c
    shutil.rmtree(tmp2, ignore_errors=True)

# ================= 5. DeepBuddy 接入 =================
old_base = db._DATA_BASE
old_bc = db._BOT_CHANNEL
old_host = db._bot_channel
tmpdb = tempfile.mkdtemp(prefix="db_bot_int_")
try:
    # _bot_channel 用全局 _DATA_BASE 构造；临时指到隔离目录，避免碰真实配置
    db._DATA_BASE = tmpdb
    db._BOT_CHANNEL = None
    st = db.Api().bot_state()
    check("Api.bot_state 可用", st.get("ok") is True and "wechat" in st and "qq" in st, st)
    for meth in ("bot_wechat_qr", "bot_wechat_unbind", "bot_qq_qr", "bot_qq_unbind"):
        check("Api 含方法 " + meth, callable(getattr(db.Api(), meth, None)))
    if db._BOT_CHANNEL is not None:
        db._BOT_CHANNEL.shutdown()
finally:
    db._DATA_BASE = old_base
    if db._BOT_CHANNEL is not None and db._BOT_CHANNEL is not old_bc:
        try:
            db._BOT_CHANNEL.shutdown()
        except Exception:
            pass
    db._BOT_CHANNEL = old_bc
    shutil.rmtree(tmpdb, ignore_errors=True)

# 会话续聊：_remote_host_send 用同一个 conv_key 复用 tid；_bot_host_get_final 返回全文
orig_send = db.Api.send
orig_tasks = dict(db.TASKS)
orig_sessions = dict(db._BOT_SESSIONS)
calls = []
try:
    db.TASKS.clear()
    db._BOT_SESSIONS.clear()
    fake_tid = "abcdef123456"

    def fake_send(self, tid, text, model, atts=None, mode="agent", expert="general"):
        calls.append((tid, text))
        if not tid:
            tid = fake_tid
        with db._LOCK:
            if tid not in db.TASKS:
                db.TASKS[tid] = {"events": [], "done": True, "cursor": 0, "cancel": threading.Event()}
            db.TASKS[tid]["done"] = True
            db.TASKS[tid].setdefault("events", []).append({"kind": "final", "text": "结果全文-" + text})
        return {"task_id": tid}

    db.Api.send = fake_send
    r1 = db._remote_host_send("第一轮", "qq:owner")
    r2 = db._remote_host_send("第二轮", "qq:owner")
    check("首轮会话新建任务", r1.get("ok") and r1.get("task_id") == fake_tid, r1)
    check("续聊传入同一个 tid", calls and calls[0][0] == "" and calls[1][0] == fake_tid, calls)
    check("续聊返回同一个 task_id", r2.get("task_id") == fake_tid, r2)
    fin = db._bot_host_get_final(fake_tid)
    check("get_final 读取最终结果", fin.get("kind") == "final" and fin.get("text") == "结果全文-第二轮", fin)
finally:
    db.Api.send = orig_send
    db.TASKS.clear()
    db.TASKS.update(orig_tasks)
    db._BOT_SESSIONS.clear()
    db._BOT_SESSIONS.update(orig_sessions)

# ================= 6. 界面静态检查 =================
html = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
for token in ("id=\"botModal\"", "openBotModal", "botWechatAction", "botQqAction",
              "bot_state", "bot_wechat_qr", "bot_qq_qr", "bot_wechat_unbind", "bot_qq_unbind",
              "微信机器人", "QQ 机器人", "手机远程控制", "v1.3.1"):
    check("UI 含 " + token, token in html)
seg = html[html.find("id=\"botModal\""):html.find("id=\"remoteMask\"")]
for bad in ("ZCode", "zcode", "ClawBot", "OpenClaw", "openclaw", "WorkBuddy", "Codex"):
    check("机器人弹窗不含外部名称 " + bad, bad not in seg)
check("页面默认入口打开机器人弹窗", "onclick=\"openBotModal()\"" in html)

# ================= 汇总 =================
print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
if FAIL:
    print("FAILED:", "; ".join(FAIL))
    sys.exit(1)