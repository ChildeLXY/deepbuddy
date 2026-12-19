# -*- coding: utf-8 -*-
"""DeepBuddy Bot Channel —— 微信 / QQ 机器人扫码绑定，在聊天窗口里远程控制电脑。

- 微信：扫码授权后通过官方 iLink 长轮询收消息、回复消息。
- QQ：扫码创建/绑定 QQ 官方机器人，通过 WebSocket 接收私聊消息并回复。
- 绑定后直接在微信 / QQ 里给机器人发文字，就能让电脑上的 DeepBuddy 执行任务；
  支持发送进度、最终结果，以及「停止」「状态」「新对话」「帮助」指令。
- 只接受绑定者本人（扫码人）的消息，其他来源一律忽略。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_MACHINE_CACHE: Dict[str, str] = {}

HELP_TEXT = (
    "DeepBuddy 手机机器人指令：\n"
    "直接发一句话：让电脑上的 DeepBuddy 执行任务\n"
    "「状态」：查看当前任务进度\n"
    "「停止」：停止正在运行的任务\n"
    "「新对话」：开启一段新对话\n"
    "「帮助」：显示这条说明"
)

WECHAT_BASE = "https://ilinkai.weixin.qq.com"
MAX_CHUNK = 1500
MAX_CHUNKS = 8


def _qr_data_url(text: str) -> str:
    """把扫码内容生成 PNG 二维码 Data URL。"""
    try:
        import qrcode
        img = qrcode.make(str(text or ""))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""


def _mask_id(s: str) -> str:
    s = str(s or "")
    if len(s) <= 8:
        return s[:2] + "***" if s else ""
    return s[:4] + "…" + s[-4:]


# ----------------------------------------------------------------------
# 本机主板绑定身份：每个主板序列号 → 一个稳定的绑定标识与二维码
# ----------------------------------------------------------------------
_BAD_SERIALS = {
    "", "NONE", "N/A", "NA", "NULL", "UNKNOWN", "0", "TO BE FILLED BY O.E.M.",
    "TO BE FILLED BY OEM", "DEFAULT STRING", "DEFAULT", "SYSTEM SERIAL NUMBER",
    "BASE BOARD SERIAL NUMBER", "BASEBOARD SERIAL NUMBER", "123456789",
    "1234567890", "00000000", "FFFFFFFF", "NOT SPECIFIED", "NO SERIAL",
    "STANDARD", "OEM", "NOT APPLICABLE", "NOT AVAILABLE", "BASE BOARD",
}


def _clean_serial(raw: Any) -> str:
    s = re.sub(r"\s+", " ", str(raw or "")).strip().strip('"\'')
    s = "".join(ch for ch in s if ch.isprintable()).strip()
    if not s or len(s) < 4:
        return ""
    if s.upper() in _BAD_SERIALS:
        return ""
    if re.fullmatch(r"[0\-]+", s):
        return ""
    return s


def _read_windows_serial() -> str:
    if os.name != "nt":
        return ""
    queries = [
        "(Get-CimInstance -ClassName Win32_BaseBoard -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 -ExpandProperty SerialNumber)",
        "(Get-WmiObject -Class Win32_BaseBoard -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 -ExpandProperty SerialNumber)",
        "(Get-CimInstance -ClassName Win32_BIOS -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 -ExpandProperty SerialNumber)",
    ]
    for expr in queries:
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", expr],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=8, creationflags=_NO_WINDOW)
            s = _clean_serial((r.stdout or "").strip())
            if s:
                return s
        except Exception:
            continue
    # 注册表 MachineGuid 兜底：读不到主板序列号时也不是所有机器同一个二维码
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as k:
            val, _ = winreg.QueryValueEx(k, "MachineGuid")
            s = _clean_serial(val)
            if s:
                return "GUID-" + s
    except Exception:
        pass
    try:
        return "HOST-%s-%012X" % (socket.gethostname().upper(), uuid.getnode())
    except Exception:
        return "HOST-FALLBACK"


def get_machine_serial(refresh: bool = False) -> str:
    """本机主板序列号（失败时按 MachineGuid / 主机名+网卡地址稳定兜底）。"""
    if not refresh and _MACHINE_CACHE.get("serial"):
        return _MACHINE_CACHE["serial"]
    s = _read_windows_serial()
    if not s:
        s = "HOST-" + socket.gethostname().upper()
    _MACHINE_CACHE["serial"] = s
    return s


def _machine_sign(serial: str) -> str:
    return hashlib.sha256(("DeepBuddy-Motherboard-Bind-v1|" + str(serial)).encode(
        "utf-8")).hexdigest()[:24].upper()


def build_machine_binding(serial: Optional[str] = None) -> Dict[str, Any]:
    """根据主板序列号生成稳定的本机绑定码与二维码（一个板子一个码）。"""
    sn = _clean_serial(serial) if serial is not None else get_machine_serial()
    if not sn:
        sn = get_machine_serial()
    sign = _machine_sign(sn)
    payload = "DEEPBUDDY-BIND|1|%s|%s" % (sn, sign)
    tail = sn[-4:] if len(sn) >= 4 else sn
    if len(sn) <= 6:
        masked = "***" + sn[-2:]
    else:
        masked = sn[:3] + "…" + sn[-4:]
    return {
        "serial": sn,
        "serial_mask": masked,
        "serial_tail": tail,
        "sign": sign,
        "payload": payload,
        "qr": _qr_data_url(payload),
    }


def _clean_machine_for_state(m: Dict[str, Any], bound_platforms) -> Dict[str, Any]:
    # 注意：状态会被前端接收，不放任何名为 token/secret 的字段
    return {
        "serial_mask": m.get("serial_mask", ""),
        "serial_tail": m.get("serial_tail", ""),
        "sign": m.get("sign", ""),
        "qr": m.get("qr", ""),
        "bound": bool(bound_platforms),
        "platforms": list(bound_platforms),
    }


def _split_text(text: str, limit: int = MAX_CHUNK, max_chunks: int = MAX_CHUNKS):
    text = str(text or "").replace("\r\n", "\n").strip()
    if not text:
        return []
    chunks = []
    while text and len(chunks) < max_chunks:
        if len(text) <= limit:
            chunks.append(text)
            break
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text and len(chunks) >= max_chunks:
        chunks[-1] += "\n…（内容较长，完整结果请在电脑上查看）"
    return chunks


def _default_state() -> Dict[str, Any]:
    base = {
        "bound": False, "connected": False, "status": "unbound",
        "qr": "", "message": "", "last_active": 0, "bot_name": "",
    }
    return {"wechat": dict(base), "qq": dict(base)}


class BotChannel:
    """管理微信 / QQ 机器人连接与对话任务。"""

    def __init__(self, host: Any, data_dir: str = "."):
        self._host = host
        self._path = os.path.join(data_dir, "bot_channels.json")
        self._lock = threading.RLock()
        self._state = _default_state()
        self._data: Dict[str, Any] = {"wechat": {}, "qq": {}, "sessions": {}}
        self.machine = build_machine_binding()
        self._load()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._thread_main, name="DeepBuddy-BotChannel", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5)

        # 运行期对象（只在 bot 事件循环线程中访问）
        self._wechat_client = None
        self._wechat_runner = None
        self._wechat_qr_task = None
        self._wechat_user_id = ""
        self._wechat_peer_id = ""
        self._wechat_ctx_token = ""
        self._wechat_expired_flag = False
        self._qq_task = None
        self._qq_qr_task = None
        self._qq_ws = None
        self._qq_api = None
        self._qq_http = None
        self._qq_stop_evt = None
        self._qq_session = (None, None)
        self._watch_tasks = set()
        self._send_lock = asyncio.Lock()
        self._closed = False
        self._submit(self._sync_sessions_from_data())
        self._submit(self._autostart())

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------
    def _load(self):
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self._data["wechat"] = raw.get("wechat") if isinstance(raw.get("wechat"), dict) else {}
                self._data["qq"] = raw.get("qq") if isinstance(raw.get("qq"), dict) else {}
                self._data["sessions"] = raw.get("sessions") if isinstance(raw.get("sessions"), dict) else {}
        except Exception:
            pass

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self._path) or ".", exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self._path)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 线程/事件循环
    # ------------------------------------------------------------------
    def _thread_main(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
        finally:
            try:
                pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                loop.close()
            except Exception:
                pass

    def _submit(self, coro):
        if not self._loop:
            try:
                coro.close()
            except Exception:
                pass
            return None
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _sync_sessions_from_data(self):
        # 预留给会话恢复的钩子（会话映射已在 self._data["sessions"] 中直接持久化）
        return None

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    def _set_state(self, platform: str, **kw):
        with self._lock:
            st = self._state.setdefault(platform, {})
            st.update(kw)

    def state(self) -> Dict[str, Any]:
        with self._lock:
            out = {"ok": True}
            for p in ("wechat", "qq"):
                out[p] = dict(self._state.get(p) or {})
            platforms = [p for p in ("wechat", "qq")
                         if bool((self._state.get(p) or {}).get("bound"))]
            out["machine"] = _clean_machine_for_state(self.machine, platforms)
            return out

    def machine_state(self) -> Dict[str, Any]:
        with self._lock:
            platforms = [p for p in ("wechat", "qq")
                         if bool((self._state.get(p) or {}).get("bound"))]
            return {"ok": True, "machine": _clean_machine_for_state(self.machine, platforms)}

    def _machine_record_ok(self, rec: Dict[str, Any]) -> bool:
        """绑定记录是否属于当前这块主板；旧记录无机器字段时按兼容处理。"""
        if not isinstance(rec, dict):
            return False
        ms = str(rec.get("machine_serial") or "").strip()
        mg = str(rec.get("machine_sign") or "").strip()
        if not ms and not mg:
            return True
        return ms == str(self.machine.get("serial") or "") and (
            not mg or mg == str(self.machine.get("sign") or ""))

    def _initial_state_from_data(self):
        wc = self._data.get("wechat") or {}
        if wc.get("credentials"):
            if self._machine_record_ok(wc):
                self._set_state("wechat", bound=True, connected=False, status="starting",
                                message="正在重新连接微信…")
            else:
                self._set_state("wechat", bound=False, connected=False, status="unbound",
                                message="检测到主板已更换，请点击下方按钮重新扫码绑定微信")
        qq = self._data.get("qq") or {}
        if qq.get("app_id") and qq.get("client_secret"):
            if self._machine_record_ok(qq):
                self._set_state("qq", bound=True, connected=False, status="starting",
                                message="正在重新连接 QQ 机器人…",
                                bot_name=str(qq.get("bot_name") or ""))
            else:
                self._set_state("qq", bound=False, connected=False, status="unbound",
                                message="检测到主板已更换，请重新扫码绑定 QQ 机器人",
                                bot_name=str(qq.get("bot_name") or ""))

    async def _autostart(self):
        self._initial_state_from_data()
        wc = self._data.get("wechat") or {}
        creds = wc.get("credentials")
        if (isinstance(creds, dict) and creds.get("bot_token") and creds.get("account_id")
                and self._machine_record_ok(wc)):
            self._wechat_user_id = str(creds.get("user_id") or "")
            self._wechat_peer_id = ""
            self._start_wechat_connect(creds)
        qq = self._data.get("qq") or {}
        if (qq.get("app_id") and qq.get("client_secret")
                and self._machine_record_ok(qq)):
            self._start_qq_connect(str(qq.get("app_id")), str(qq.get("client_secret")),
                                   str(qq.get("user_openid") or ""))

    # ------------------------------------------------------------------
    # 微信扫码绑定
    # ------------------------------------------------------------------
    def wechat_start_qr(self) -> Dict[str, Any]:
        fut = self._submit(self._wechat_start_qr())
        if fut is not None:
            try:
                fut.result(timeout=30)
            except Exception as e:
                self._set_state("wechat", status="error", message="获取二维码失败：" + str(e))
        return self.state()

    def wechat_unbind(self) -> Dict[str, Any]:
        fut = self._submit(self._wechat_unbind())
        if fut is not None:
            try:
                fut.result(timeout=15)
            except Exception:
                pass
        return self.state()

    async def _wechat_start_qr(self):
        if self._wechat_runner and not self._wechat_runner.done():
            # 已经绑定并连接中：不重复扫码
            return
        await self._cancel_wechat_qr()
        self._set_state("wechat", qr="", connected=False, status="starting",
                        message="正在获取微信绑定二维码…")
        try:
            qrcode_val, img_url = await self._wechat_fetch_qr()
        except Exception as e:
            self._set_state("wechat", status="error", message="获取微信二维码失败：" + str(e))
            return
        self._set_state("wechat", bound=False, connected=False, qr=_qr_data_url(img_url),
                        status="waiting", message="请用手机微信扫码，并在手机上确认连接")
        self._wechat_qr_task = asyncio.create_task(
            self._wechat_wait_login(qrcode_val, refresh_left=2))

    async def _cancel_wechat_qr(self):
        t = self._wechat_qr_task
        self._wechat_qr_task = None
        if t and not t.done():
            t.cancel()
            try:
                await t
            except (Exception, asyncio.CancelledError):
                pass

    async def _wechat_fetch_qr(self):
        import httpx
        async with httpx.AsyncClient(follow_redirects=True, timeout=20) as http:
            resp = await http.get(WECHAT_BASE + "/ilink/bot/get_bot_qrcode",
                                  params={"bot_type": "3"})
            resp.raise_for_status()
            body = resp.json()
        qrcode_val = str(body.get("qrcode") or "")
        img_url = str(body.get("qrcode_img_content") or "")
        if not qrcode_val or not img_url:
            raise RuntimeError("微信接口未返回二维码")
        return qrcode_val, img_url

    async def _wechat_poll_qr(self, http, qrcode_val):
        import httpx
        try:
            resp = await http.get(
                WECHAT_BASE + "/ilink/bot/get_qrcode_status",
                params={"qrcode": qrcode_val},
                headers={"iLink-App-ClientVersion": "1"},
                timeout=35.0)
        except httpx.TimeoutException:
            return {"status": "wait"}
        resp.raise_for_status()
        if not resp.text:
            return {"status": "wait"}
        try:
            return resp.json()
        except ValueError:
            return {"status": "wait"}

    async def _wechat_wait_login(self, qrcode_val, refresh_left=2):
        import httpx
        scaned = False
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=40) as http:
                while True:
                    try:
                        body = await self._wechat_poll_qr(http, qrcode_val)
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        self._set_state("wechat", status="error",
                                        message="微信扫码状态查询失败：" + str(e))
                        return
                    status = str(body.get("status") or "wait")
                    if status == "wait":
                        pass
                    elif status == "scaned":
                        if not scaned:
                            scaned = True
                            self._set_state("wechat", status="scaned",
                                            message="已扫码，请在手机上点击确认连接")
                    elif status == "expired":
                        if refresh_left <= 0:
                            self._set_state("wechat", status="expired",
                                            message="二维码已过期，请重新获取二维码")
                            return
                        refresh_left -= 1
                        try:
                            qrcode_val, img_url = await self._wechat_fetch_qr()
                        except Exception as e:
                            self._set_state("wechat", status="error",
                                            message="刷新二维码失败：" + str(e))
                            return
                        scaned = False
                        self._set_state("wechat", status="waiting", qr=_qr_data_url(img_url),
                                        message="二维码已过期，已自动刷新，请重新扫码")
                    elif status == "confirmed":
                        bot_id = str(body.get("ilink_bot_id") or "")
                        if not bot_id:
                            self._set_state("wechat", status="error",
                                            message="微信返回的绑定信息不完整，请重试")
                            return
                        creds = {
                            "bot_token": str(body.get("bot_token") or ""),
                            "account_id": bot_id,
                            "base_url": str(body.get("baseurl") or ""),
                            "user_id": str(body.get("ilink_user_id") or ""),
                        }
                        self._data["wechat"] = {
                            "credentials": creds,
                            "enabled": True,
                            "bound_at": int(time.time()),
                            "machine_serial": self.machine.get("serial", ""),
                            "machine_sign": self.machine.get("sign", ""),
                        }
                        self._save()
                        self._wechat_user_id = creds["user_id"]
                        self._wechat_peer_id = ""
                        self._wechat_ctx_token = ""
                        self._wechat_expired_flag = False
                        self._set_state("wechat", bound=True, connected=False, qr="",
                                        status="starting", message="绑定成功，正在连接微信…",
                                        last_active=int(time.time()))
                        self._start_wechat_connect(creds)
                        return
                    await asyncio.sleep(1.0)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._set_state("wechat", status="error", message="微信绑定失败：" + str(e))

    async def _wechat_unbind(self):
        await self._cancel_wechat_qr()
        await self._stop_wechat_client()
        self._data["wechat"] = {}
        self._data["sessions"] = {k: v for k, v in (self._data.get("sessions") or {}).items()
                                  if not str(k).startswith("wechat:")}
        self._save()
        self._wechat_user_id = ""
        self._wechat_peer_id = ""
        self._wechat_ctx_token = ""
        self._wechat_expired_flag = False
        self._set_state("wechat", bound=False, connected=False, status="unbound", qr="",
                        message="已解绑微信，可重新扫码绑定", last_active=0)

    # ------------------------------------------------------------------
    # 微信长连接
    # ------------------------------------------------------------------
    def _start_wechat_connect(self, creds: Dict[str, Any]):
        old_runner = self._wechat_runner
        old_client = self._wechat_client
        self._wechat_runner = None
        self._wechat_client = None

        async def _run():
            try:
                if old_client is not None:
                    try:
                        await old_client.stop()
                    except Exception:
                        pass
                if old_runner and not old_runner.done() and old_runner is not asyncio.current_task():
                    old_runner.cancel()
                    try:
                        await old_runner
                    except (Exception, asyncio.CancelledError):
                        pass
                await self._wechat_connect(creds)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._set_state("wechat", connected=False, status="error",
                                message="微信连接失败：" + str(e))
        self._wechat_runner = asyncio.create_task(_run())

    async def _stop_wechat_client(self):
        client = self._wechat_client
        self._wechat_client = None
        if client is not None:
            try:
                await client.stop()
            except Exception:
                pass
        runner = self._wechat_runner
        self._wechat_runner = None
        if runner and not runner.done() and runner is not asyncio.current_task():
            runner.cancel()
            try:
                await runner
            except (Exception, asyncio.CancelledError):
                pass

    async def _wechat_connect(self, creds: Dict[str, Any]):
        try:
            from wechat_openclaw import OpenClawClient, SDKConfig, WeChatCredentials, NoopCoordinator
            from wechat_openclaw.models import WeChatMessageItemType
        except Exception as e:
            self._set_state("wechat", connected=False, status="error",
                            message="微信机器人组件不可用：" + str(e))
            return
        c = WeChatCredentials(
            bot_token=str(creds.get("bot_token") or ""),
            account_id=str(creds.get("account_id") or ""),
            base_url=str(creds.get("base_url") or ""),
            user_id=str(creds.get("user_id") or ""))
        client = OpenClawClient(c, coordinator=NoopCoordinator(),
                                config=SDKConfig(send_thinking_placeholder=False))
        self._wechat_client = client
        self._wechat_expired_flag = False

        async def _on_expired():
            self._wechat_expired_flag = True
            self._wechat_peer_id = ""
            self._wechat_ctx_token = ""
            self._data["wechat"] = {}
            self._data["sessions"] = {k: v for k, v in (self._data.get("sessions") or {}).items()
                                      if not str(k).startswith("wechat:")}
            self._save()
            self._set_state("wechat", bound=False, connected=False, qr="",
                            status="expired", message="微信连接已过期，请重新扫码绑定")

        client.on_session_expired = _on_expired

        async def _on_msg(msg):
            await self._on_wechat_message(msg, client)

        client.connection.on_message(_on_msg)
        self._set_state("wechat", bound=True, connected=False, qr="", status="starting",
                        message="正在连接微信…")
        runner = asyncio.create_task(client.start())
        try:
            for _ in range(15):
                await asyncio.sleep(0.15)
                if runner.done():
                    break
                if client.connection.running:
                    break
            if runner.done():
                exc = None
                try:
                    await runner
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    exc = e
                if not self._wechat_expired_flag and self._wechat_client is client:
                    self._set_state("wechat", connected=False, status="error",
                                    message="微信连接中断：" + (str(exc) if exc else "未知原因"))
                return
            if self._wechat_client is client and not self._wechat_expired_flag:
                self._set_state("wechat", bound=True, connected=True, status="connected",
                                message="微信已连接，直接在微信里发消息就能控制 DeepBuddy")
            await runner
        except asyncio.CancelledError:
            try:
                await client.stop()
            except Exception:
                pass
            raise
        except Exception as e:
            if not self._wechat_expired_flag:
                self._set_state("wechat", connected=False, status="error",
                                message="微信连接异常：" + str(e))
        finally:
            if self._wechat_client is client:
                self._wechat_client = None
                if not self._wechat_expired_flag:
                    st = self._state.get("wechat") or {}
                    if st.get("status") == "connected":
                        self._set_state("wechat", connected=False, status="error",
                                        message="微信连接已断开，请重新扫码绑定")

    async def _on_wechat_message(self, msg, client):
        try:
            from wechat_openclaw.models import WeChatMessageItemType
        except Exception:
            return
        from_user = str(getattr(msg, "from_user_id", "") or "")
        token = str(getattr(msg, "context_token", "") or "")
        owner = str(self._wechat_user_id or "")
        if owner and from_user != owner:
            return
        if not from_user:
            return
        texts = []
        for item in (getattr(msg, "item_list", None) or []):
            if item.type == WeChatMessageItemType.TEXT and item.text_item and item.text_item.text:
                texts.append(item.text_item.text)
            elif item.type == WeChatMessageItemType.VOICE and item.voice_item and item.voice_item.text:
                texts.append(item.voice_item.text)
        text = "".join(texts).strip()
        if token:
            self._wechat_ctx_token = token
        self._wechat_peer_id = from_user
        if not text:
            await self._send_wechat(client, "目前只支持文字消息，直接告诉我要做什么就行。")
            return
        self._set_state("wechat", last_active=int(time.time()))

        async def _send(reply_text: str):
            await self._send_wechat(client, reply_text)

        conv_key = "wechat:" + from_user
        await self._handle_incoming("wechat", conv_key, text, _send)

    async def _send_wechat(self, client, text: str):
        token = self._wechat_ctx_token
        uid = self._wechat_peer_id or self._wechat_user_id
        if not uid or not token:
            return
        for chunk in _split_text(text):
            try:
                await client.send_text(uid, chunk, token)
            except Exception as e:
                self._set_state("wechat", message="微信消息发送失败：" + str(e))
                break
            await asyncio.sleep(0.15)

    # ------------------------------------------------------------------
    # QQ 扫码绑定
    # ------------------------------------------------------------------
    def qq_start_qr(self) -> Dict[str, Any]:
        fut = self._submit(self._qq_start_qr())
        if fut is not None:
            try:
                fut.result(timeout=30)
            except Exception as e:
                self._set_state("qq", status="error", message="获取二维码失败：" + str(e))
        return self.state()

    def qq_bind_manual(self, app_id: str = "", client_secret: str = "") -> Dict[str, Any]:
        """手动填写 QQ 开放平台的 AppID / AppSecret 连接已有机器人。"""
        app_id = str(app_id or "").strip()
        client_secret = str(client_secret or "").strip()
        if not app_id or not client_secret:
            self._set_state("qq", bound=False, connected=False, qr="", status="error",
                            message="请填写 QQ 机器人的 AppID 和 AppSecret")
            return self.state()

        async def _run():
            await self._cancel_qq_qr()
            await self._stop_qq_client()
            old = self._data.get("qq") or {}
            self._data["qq"] = {
                "app_id": app_id, "client_secret": client_secret,
                "user_openid": str(old.get("user_openid") or ""),
                "enabled": True, "bound_at": int(time.time()),
                "bot_name": str(old.get("bot_name") or ""),
                "machine_serial": self.machine.get("serial", ""),
                "machine_sign": self.machine.get("sign", ""),
            }
            self._save()
            self._set_state("qq", bound=True, connected=False, qr="", status="starting",
                            message="已保存机器人凭据，正在连接 QQ 机器人…",
                            last_active=int(time.time()))
            self._start_qq_connect(app_id, client_secret,
                                   str(self._data["qq"].get("user_openid") or ""))

        fut = self._submit(_run())
        if fut is not None:
            try:
                fut.result(timeout=30)
            except Exception as e:
                self._set_state("qq", connected=False, status="error",
                                message="QQ 机器人连接失败：" + str(e))
        return self.state()

    def qq_unbind(self) -> Dict[str, Any]:
        fut = self._submit(self._qq_unbind())
        if fut is not None:
            try:
                fut.result(timeout=15)
            except Exception:
                pass
        return self.state()

    async def _cancel_qq_qr(self):
        t = self._qq_qr_task
        self._qq_qr_task = None
        if t and not t.done():
            t.cancel()
            try:
                await t
            except (Exception, asyncio.CancelledError):
                pass

    async def _qq_start_qr(self):
        await self._cancel_qq_qr()
        if self._qq_task and not self._qq_task.done():
            return
        try:
            from qqbot_agent_sdk import start_onboard
        except Exception as e:
            self._set_state("qq", status="error", message="QQ 机器人组件不可用：" + str(e))
            return
        self._set_state("qq", bound=False, connected=False, qr="", status="starting",
                        message="正在获取 QQ 绑定二维码…")

        def _on_qr(url: str):
            self._set_state("qq", bound=False, connected=False, qr=_qr_data_url(url),
                            status="waiting", message="请用手机 QQ 扫码并确认创建/绑定机器人")

        async def _run():
            try:
                result = await start_onboard(on_qr_ready=_on_qr, poll_interval=2.0,
                                             poll_timeout=300.0, source="deepbuddy")
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                self._set_state("qq", status="expired", qr="",
                                message="二维码已过期，请重新获取二维码；如果 QQ 里已经创建了机器人，也可以在下方填 AppID 和 AppSecret 手动连接")
                return
            except Exception as e:
                name = type(e).__name__
                if "Expired" in name:
                    self._set_state("qq", status="expired", qr="",
                                    message="二维码已过期，请重新获取二维码；如果 QQ 里已经创建了机器人，也可以在下方填 AppID 和 AppSecret 手动连接")
                else:
                    self._set_state("qq", status="error", qr="",
                                    message="QQ 绑定失败：" + str(e) + "；也可以在下方填 AppID / AppSecret 手动连接")
                return
            app_id = str(getattr(result, "app_id", "") or "")
            secret = str(getattr(result, "client_secret", "") or "")
            openid = str(getattr(result, "user_openid", "") or "")
            if not app_id or not secret:
                self._set_state("qq", status="error", qr="",
                                message="QQ 返回的机器人凭据不完整，请重试")
                return
            self._data["qq"] = {
                "app_id": app_id, "client_secret": secret, "user_openid": openid,
                "enabled": True, "bound_at": int(time.time()),
                "bot_name": str((self._data.get("qq") or {}).get("bot_name") or ""),
                "machine_serial": self.machine.get("serial", ""),
                "machine_sign": self.machine.get("sign", ""),
            }
            self._save()
            self._set_state("qq", bound=True, connected=False, qr="", status="starting",
                            message="绑定成功，正在连接 QQ 机器人…",
                            last_active=int(time.time()))
            self._start_qq_connect(app_id, secret, openid)

        self._qq_qr_task = asyncio.create_task(_run())

    async def _qq_unbind(self):
        await self._cancel_qq_qr()
        await self._stop_qq_client()
        self._data["qq"] = {}
        self._data["sessions"] = {k: v for k, v in (self._data.get("sessions") or {}).items()
                                  if not str(k).startswith("qq:")}
        self._save()
        self._set_state("qq", bound=False, connected=False, status="unbound", qr="",
                        message="已解绑 QQ 机器人，可重新扫码绑定", last_active=0, bot_name="")

    # ------------------------------------------------------------------
    # QQ WebSocket
    # ------------------------------------------------------------------
    def _start_qq_connect(self, app_id: str, secret: str, openid: str):
        old_task = self._qq_task
        old_evt = self._qq_stop_evt
        self._qq_task = None

        async def _run():
            try:
                if old_evt is not None:
                    old_evt.set()
                if old_task and not old_task.done() and old_task is not asyncio.current_task():
                    old_task.cancel()
                    try:
                        await old_task
                    except (Exception, asyncio.CancelledError):
                        pass
                await self._qq_connect(app_id, secret, openid)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._set_state("qq", connected=False, status="error",
                                message="QQ 机器人连接失败：" + str(e))
        self._qq_task = asyncio.create_task(_run())

    async def _stop_qq_client(self):
        evt = self._qq_stop_evt
        if evt is not None:
            evt.set()
        t = self._qq_task
        self._qq_task = None
        if t and not t.done() and t is not asyncio.current_task():
            t.cancel()
            try:
                await t
            except (Exception, asyncio.CancelledError):
                pass
        self._qq_stop_evt = None
        self._qq_ws = None
        self._qq_api = None
        self._qq_http = None
        self._qq_session = (None, None)

    async def _qq_connect(self, app_id: str, secret: str, openid: str):
        try:
            import httpx
            from qqbot_agent_sdk import QQApiClient, QQWebSocket, WSCallbacks
        except Exception as e:
            self._set_state("qq", connected=False, status="error",
                            message="QQ 机器人组件不可用：" + str(e))
            return
        stop_evt = asyncio.Event()
        self._qq_stop_evt = stop_evt
        self._qq_session = (None, None)
        api = QQApiClient(app_id, secret, log_tag="DeepBuddy")
        http_client = httpx.AsyncClient(timeout=30.0)
        api.setup(http_client)
        self._qq_api = api
        self._qq_http = http_client
        self._set_state("qq", bound=True, connected=False, qr="", status="starting",
                        message="正在连接 QQ 机器人…")
        try:
            gateway_url = await api.get_gateway_url()
        except Exception as e:
            await http_client.aclose()
            self._set_state("qq", connected=False, status="error",
                            message="获取 QQ 连接地址失败：" + str(e))
            return

        def _get_session():
            return self._qq_session

        def _set_session(sid, seq):
            self._qq_session = (sid, seq)

        def _on_connected():
            self._set_state("qq", bound=True, connected=True, status="connected",
                            message="QQ 机器人已连接，在手机 QQ 里发消息就能控制 DeepBuddy",
                            last_active=int(time.time()))

        def _on_disconnected():
            self._set_state("qq", connected=False,
                            message="QQ 连接中断，正在自动重连…")

        def _on_fatal(code, message):
            self._set_state("qq", connected=False, status="error",
                            message="QQ 连接失败（%s）：%s" % (code, message))
            stop_evt.set()

        async def _on_message(event_type, data):
            await self._on_qq_event(event_type, data, api)

        def _on_ready(ready):
            name = ""
            try:
                user = getattr(ready, "user", None)
                name = str(getattr(user, "username", "") or "")
            except Exception:
                name = ""
            if name:
                self._set_state("qq", bot_name=name)
                qq = self._data.setdefault("qq", {})
                qq["bot_name"] = name
                self._save()

        cb = WSCallbacks(
            on_message_event=_on_message,
            on_connected=_on_connected,
            on_disconnected=_on_disconnected,
            on_fatal_error=_on_fatal,
            get_token=api.ensure_token_sync,
            get_session=_get_session,
            set_session=_set_session,
            set_heartbeat_interval=lambda sec: None,
            clear_token=api.clear_token,
            fail_pending=lambda reason: None,
            get_gateway_url=api.get_gateway_url_sync,
            on_ready=_on_ready,
        )
        ws = QQWebSocket(callbacks=cb, log_tag="DeepBuddy:%s" % app_id)
        self._qq_ws = ws
        try:
            ws.start(gateway_url, asyncio.get_running_loop())
            await stop_evt.wait()
        except asyncio.CancelledError:
            raise
        finally:
            try:
                await ws.async_stop()
            except Exception:
                pass
            try:
                await http_client.aclose()
            except Exception:
                pass
            if self._qq_ws is ws:
                self._qq_ws = None
                self._qq_api = None
                self._qq_http = None
                self._qq_stop_evt = None
                st = self._state.get("qq") or {}
                if st.get("status") == "connected":
                    self._set_state("qq", connected=False, status="error",
                                    message="QQ 连接已断开，请重新扫码绑定")

    async def _on_qq_event(self, event_type, data, api):
        try:
            from qqbot_agent_sdk import EventParser
        except Exception:
            return
        ev = EventParser.parse(event_type, data)
        if ev is None:
            return
        content = str(ev.content or "").strip()
        if not content:
            return
        qq = self._data.get("qq") or {}
        owner = str(qq.get("user_openid") or "")
        if ev.chat_scope != "c2c":
            return
        if not owner:
            # 手动绑定（AppID / AppSecret）时不知道扫码人 openid，
            # 将第一个私聊消息发送者登记为绑定者，之后只认这一位。
            qq["user_openid"] = str(ev.user_id)
            self._data["qq"] = qq
            self._save()
            owner = str(ev.user_id)
        if str(ev.user_id) != owner:
            return
        self._set_state("qq", last_active=int(time.time()))
        scope, chat_id, msg_id = ev.chat_scope, ev.chat_id, ev.message_id

        async def _send(reply_text: str):
            for chunk in _split_text(reply_text):
                try:
                    await api.send_text(scope, chat_id, chunk, reply_to=msg_id,
                                        markdown=False)
                except Exception as e:
                    self._set_state("qq", message="QQ 消息发送失败：" + str(e))
                    break
                await asyncio.sleep(0.15)

        conv_key = "qq:" + str(ev.user_id)
        await self._handle_incoming("qq", conv_key, content, _send)

    # ------------------------------------------------------------------
    # 聊天指令 + 任务执行
    # ------------------------------------------------------------------
    async def _handle_incoming(self, platform: str, conv_key: str, text: str,
                               send_func: Callable[[str], Any]):
        raw = str(text or "").strip()
        if not raw:
            return
        cmd = raw.lower().strip()
        if cmd in ("/help", "help", "帮助", "菜单", "?", "？"):
            await send_func(HELP_TEXT)
            return
        if cmd in ("/stop", "stop", "停止", "取消", "/cancel", "cancel"):
            res = await self._call_host("stop_task", "")
            if isinstance(res, dict) and res.get("stopped"):
                await send_func("已发送停止指令，任务正在停止。")
            else:
                await send_func("当前没有正在运行的任务。")
            return
        if cmd in ("/status", "status", "状态", "进度"):
            await send_func(await self._status_text())
            return
        if cmd in ("/new", "new", "新对话", "重置", "清空对话"):
            sessions = self._data.setdefault("sessions", {})
            sessions.pop(conv_key, None)
            self._save()
            await send_func("已开启新对话，下一条消息会创建新任务。")
            return

        # 已有任务在运行（包括桌面端发起的任务）：提示等待或停止
        st = await self._call_host("get_state", "", 0)
        if isinstance(st, dict) and st.get("busy"):
            title = str(st.get("title") or "")
            tip = "电脑上已有任务正在运行" + ("：「%s」" % title[:24] if title else "")
            await send_func(tip + "。请等它完成，或发送「停止」中断。")
            return

        sessions = self._data.setdefault("sessions", {})
        prev_tid = str(sessions.get(conv_key) or "")
        baseline = 0
        if prev_tid:
            pst = await self._call_host("get_state", prev_tid, 0)
            if isinstance(pst, dict) and pst.get("ok") and str(pst.get("task_id") or "") == prev_tid:
                baseline = int(pst.get("total") or 0)
        res = await self._call_host("send_text", raw, conv_key)
        if not isinstance(res, dict) or not res.get("ok"):
            err = (res or {}).get("error") if isinstance(res, dict) else "未知错误"
            await send_func("任务启动失败：" + str(err or "请稍后再试"))
            return
        tid = str(res.get("task_id") or "")
        if not tid:
            await send_func("任务启动失败：没有拿到任务编号")
            return
        sessions[conv_key] = tid
        self._save()
        short = raw.replace("\n", " ")[:30]
        if prev_tid and prev_tid == tid:
            await send_func("收到，继续执行：「%s」" % short)
        else:
            baseline = 0
            await send_func("收到，开始执行：「%s」\n完成后会把结果发到这里，发「停止」可中断。" % short)
        task = asyncio.create_task(self._watch_task(platform, conv_key, tid, send_func, baseline))
        self._watch_tasks.add(task)
        task.add_done_callback(lambda t: self._watch_tasks.discard(t))

    async def _call_host(self, name: str, *args):
        fn = getattr(self._host, name, None)
        if fn is None:
            if name == "get_final":
                return {}
            if name == "stop_task":
                return {"ok": False, "error": "不支持停止任务"}
            if name == "get_state":
                return {"ok": False, "busy": False}
            return {"ok": False, "error": "宿主未实现 " + name}
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def _status_text(self) -> str:
        st = await self._call_host("get_state", "", 0)
        if isinstance(st, dict) and st.get("busy"):
            title = str(st.get("title") or "未命名任务")
            last = ""
            for ev in reversed(st.get("events") or []):
                if ev.get("kind") == "tool":
                    last = "最近调用工具：" + str(ev.get("tool") or "")
                    break
                if ev.get("kind") == "status" and ev.get("text"):
                    last = str(ev.get("text"))[:120]
                    break
            msg = "正在运行任务：「%s」" % title[:30]
            if last:
                msg += "\n" + last
            msg += "\n发送「停止」可中断。"
            return msg
        return "当前没有正在运行的任务，直接发一句话就能让电脑上的 DeepBuddy 开始执行。"

    async def _watch_task(self, platform: str, conv_key: str, tid: str,
                          send_func: Callable[[str], Any], since: int = 0):
        last_progress = 0.0
        last_tool = ""
        final_kind = ""
        started = time.monotonic()
        try:
            while True:
                await asyncio.sleep(0.8)
                st = await self._call_host("get_state", tid, since)
                if isinstance(st, dict) and st.get("ok"):
                    total = int(st.get("total") or 0)
                    if total > since:
                        since = total
                    for ev in (st.get("events") or []):
                        kind = str(ev.get("kind") or "")
                        if kind == "tool":
                            tool = str(ev.get("tool") or "")
                            if tool and tool != last_tool:
                                last_tool = tool
                                now = time.monotonic()
                                if now - last_progress >= 5.0:
                                    last_progress = now
                                    args = str(ev.get("args") or "")
                                    tip = "正在执行：%s" % tool
                                    if args and args not in ("{}", "None"):
                                        tip += "（%s）" % args.replace("\n", " ")[:60]
                                    await send_func(tip)
                        elif kind in ("final", "error", "cancel"):
                            final_kind = kind
                    if final_kind:
                        break
                    if not st.get("busy"):
                        # 任务已结束，但事件里可能还没拿到最终文本：读一次最终结果
                        break
                if time.monotonic() - started > 3600:
                    await send_func("任务运行超过 1 小时，已停止在手机端跟踪；可发送「状态」查看。")
                    return
            fin = await self._call_host("get_final", tid)
            kind = str((fin or {}).get("kind") or final_kind or "final")
            text = str((fin or {}).get("text") or "").strip()
            if kind == "cancel":
                await send_func("任务已停止。")
            elif kind == "error":
                await send_func("任务执行失败：" + (text[:1500] if text else "未知错误"))
            elif text:
                await send_func("任务完成：\n" + text)
            else:
                await send_func("任务已结束。")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            try:
                await send_func("结果回传失败：" + str(e))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 关闭
    # ------------------------------------------------------------------
    def shutdown(self):
        if self._closed:
            return
        self._closed = True

        async def _shutdown():
            for t in list(self._watch_tasks):
                t.cancel()
            await self._cancel_wechat_qr()
            await self._cancel_qq_qr()
            await self._stop_wechat_client()
            await self._stop_qq_client()

        fut = self._submit(_shutdown())
        if fut is not None:
            try:
                fut.result(timeout=5)
            except Exception:
                pass
        try:
            if self._loop:
                self._loop.call_soon_threadsafe(self._loop.stop)
        except Exception:
            pass