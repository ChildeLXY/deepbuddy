# -*- coding: utf-8 -*-
"""豆包反代插件：复刻 dsh-connect-doubao 的网页端协议。

- 登录态：浏览器扫码后由 login_doubao.py 通过 CDP 抓取，落在 state/doubao_cookies.json
- 对话：POST https://www.doubao.com/chat/completion（SSE 帧解析）
"""

import json
import time
import uuid

from .base import (ModelPlugin, PluginError, load_json, request_json,
                   open_stream, save_json, state_path)

CHAT_ENDPOINT = "https://www.doubao.com/chat/completion"
BOT_ID = "7338286299411103781"
COOKIE_FILE = state_path("doubao_cookies.json")

REQUIRED = ["sessionid", "sessionid_ss", "sid_tt", "uid_tt", "sid_guard",
            "ttwid", "odin_tt", "passport_csrf_token", "s_v_web_id"]

CLIENT_PARAMS = {
    "aid": "582478",
    "real_aid": "582478",
    "version_code": "20800",
    "pc_version": "2.31.4",
    "device_id": "2697515174213273",
    "tea_uuid": "2697515174213273",
    "web_id": "7677868049198630415",
    "fp": "verify_2697515174213273",
    "chromium_version": "147.0.7727.149",
    "runtime_version": "3.39.0",
    "channel": "win",
    "language": "zh",
    "region": "CN",
    "sys_region": "CN",
    "tz_name": "Asia/Shanghai",
    "pkg_type": "release_version",
    "client_platform": "pc_client",
    "device_platform": "web",
    "doubao_device_platform": "desktop",
    "web_platform": "desktop",
    "samantha_web": "1",
    "use-olympus-account": "1",
}

MODELS = [
    {"id": "0", "name": "豆包 2.1 Lite", "reasoning": False, "ctx": 32768},
    {"id": "3", "name": "豆包 2.1 Pro", "reasoning": True, "ctx": 131072},
]


def _cookies():
    j = load_json(COOKIE_FILE)
    if not isinstance(j, dict) or not isinstance(j.get("pairs"), dict):
        raise PluginError("豆包尚未登录：请运行 plugins/login_doubao.py 扫码一次")
    pairs = j["pairs"]
    missing = [n for n in REQUIRED if not pairs.get(n)]
    if missing:
        raise PluginError("豆包登录态不完整（缺少 %s），请重新扫码" % ", ".join(missing))
    return pairs


def _cookie_header(pairs):
    return "; ".join("%s=%s" % (k, v) for k, v in pairs.items())


def _headers(pairs):
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36 SamanthaDoubao/2.31.4",
        "Referer": "https://www.doubao.com/chat/",
        "accept": "*/*",
        "accept-language": "zh-CN,zh;q=0.9",
        "sec-ch-ua": '"Chromium";v="147", "Not.A/Brand";v="8"',
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
        "sec-fetch-dest": "empty",
        "sec-fetch-mode": "cors",
        "sec-fetch-site": "same-origin",
        "agw-js-conv": "str",
        "x-flow-trace": uuid.uuid4().hex + "-" + uuid.uuid4().hex + "-01",
        "last-event-id": "undefined",
        "cookie": _cookie_header(pairs),
    }


def _flatten(messages):
    """把 DeepBuddy 的多轮消息压成一个提示词（豆包网页端一次只收一段文本）。"""
    if not messages:
        return ""
    if len(messages) == 1:
        return str(messages[0].get("content") or "")
    parts = []
    for m in messages:
        role = m.get("role") or "user"
        content = m.get("content") or ""
        if role == "system":
            parts.append("[系统设定] " + str(content))
        elif role == "assistant":
            parts.append("[助手] " + str(content))
        elif role == "tool":
            parts.append("[工具结果] " + str(content))
        else:
            parts.append("[用户] " + str(content))
    context = "\n\n".join(parts[:-1])
    return "以下是对话上下文：\n\n" + context + "\n\n请基于以上上下文回答最后一条消息。"


def _build_body(prompt, model_id):
    level = 0
    if model_id == "3":
        level = 0
    msg_id = str(uuid.uuid4())
    return {
        "messages": [{
            "local_message_id": msg_id,
            "message_status": 0,
            "content_block": [{
                "block_type": 10000,
                "block_id": str(uuid.uuid4()),
                "parent_id": "",
                "meta_info": [],
                "append_fields": [],
                "content": {
                    "text_block": {"text": prompt, "icon_url": "", "icon_url_dark": "", "summary": ""},
                    "pc_event_block": "",
                },
            }],
        }],
        "option": {
            "send_message_scene": "",
            "create_time_ms": int(time.time() * 1000),
            "collect_id": "",
            "is_audio": False,
            "answer_with_suggest": False,
            "agent_mode": 2,
            "tts_switch": False,
            "need_deep_think": 0,
            "conversation_init_ext": {
                "model_item_key": model_id,
                "reasoning_effort": str(level),
                "mode_id": "1",
            },
            "regen_query_id": [],
            "edit_query_id": [],
            "regen_instruction": "",
            "no_replace_for_regen": False,
            "message_from": 0,
            "shared_app_name": "",
            "shared_app_id": "",
            "sse_recv_event_options": {"support_chunk_delta": True},
            "support_lazy_fetch_stream": True,
            "is_ai_playground": False,
            "is_old_user": True,
            "general_task_param": {"server_do_compare": True},
            "recovery_option": {
                "is_recovery": False,
                "req_create_time_sec": int(time.time()),
                "append_sse_event_scene": 0,
            },
            "message_storage_type": 0,
            "related_deleted_message_ids": {},
            "connector_info_list": [],
            "model_config": {
                "model_item_key": model_id,
                "model_extra_params": {},
                "reasoning_effort": level,
            },
            "aggregate_params": {
                "mention_skill_list": "[]",
                "mention_plugin_list": "[]",
                "mention_ext": "[{}]",
                "conversation_mode": "",
                "mode_id": "1",
                "model_item_key": model_id,
                "agent_mode": "2",
                "reasoning_effort": str(level),
                "provider_id": "",
            },
        },
        "client_meta": {
            "local_conversation_id": "local_" + str(uuid.uuid4()),
            "conversation_id": "",
            "bot_id": BOT_ID,
            "last_section_id": "",
            "last_message_index": None,
            "local_permissions": [
                {"permission_name": "ACCESS_COARSE_LOCATION", "status": 1},
                {"permission_name": "ACCESS_FINE_LOCATION", "status": 1},
                {"permission_name": "ACCESS_BACKGROUND_LOCATION", "status": 1},
            ],
        },
        "user_context": [],
        "ext": {
            "agent_mode": "2",
            "use_deep_think": "0",
            "sub_conv_firstmet_type": "1",
            "general_task_param": json.dumps({"server_do_compare": True}),
            "collection_id": "",
            "is_finish": "1",
            "conversation_init_option": json.dumps({"need_ack_conversation": True}),
            "commerce_credit_config_enable": "0",
        },
    }


def _query_url():
    params = dict(CLIENT_PARAMS)
    params["web_tab_id"] = str(uuid.uuid4())
    return CHAT_ENDPOINT + "?" + "&".join("%s=%s" % (k, v) for k, v in params.items())


def _walk_content_blocks(obj, out, seen=None):
    """递归收集所有 content_block 列表里的块（按出现顺序）。"""
    if seen is None:
        seen = set()
    if isinstance(obj, list):
        for item in obj:
            _walk_content_blocks(item, out, seen)
        return
    if not isinstance(obj, dict):
        return
    cb = obj.get("content_block")
    if isinstance(cb, list) and id(cb) not in seen:
        seen.add(id(cb))
        for b in cb:
            if isinstance(b, dict):
                out.append(b)
    for v in obj.values():
        _walk_content_blocks(v, out, seen)


def _merge_piece(buf, piece):
    """兼容增量与累计两种 patch：相同跳过、累计替换、增量追加。"""
    if not piece:
        return buf
    if buf.endswith(piece):
        return buf
    if piece.startswith(buf):
        return piece
    return buf + piece


def _apply_blocks(blocks, state):
    for b in blocks:
        bid = b.get("block_id") or "_"
        bt = b.get("block_type")
        parent = b.get("parent_id") or ""
        content = b.get("content") or {}
        tb = content.get("text_block") if isinstance(content, dict) else None
        text = tb.get("text") if isinstance(tb, dict) else None
        if bt == 10040 and bid != "_":
            state["thinking_ids"].add(bid)
        is_think = bt == 10040 or (parent and parent in state["thinking_ids"])
        kind = "thinking" if is_think else "content"
        if text:
            state[kind + "_buf"][bid] = _merge_piece(state[kind + "_buf"].get(bid, ""), str(text))


def _frame_event(frame):
    ev = ""
    datas = []
    for line in frame.split("\n"):
        line = line.rstrip("\r")
        if line.startswith("event:"):
            ev = line[6:].strip()
        elif line.startswith("data:"):
            datas.append(line[5:].strip())
    return ev, "\n".join(datas)


class DoubaoPlugin(ModelPlugin):
    name = "doubao"
    prefix = "db"
    label = "豆包"

    def models(self):
        return [dict(m, vision=False, tools=False) for m in MODELS]

    def chat(self, messages, model, tools=None, num_predict=3000,
             temperature=0.2, timeout=300):
        pairs = _cookies()
        prompt = _flatten(messages)
        if not prompt.strip():
            raise PluginError("消息为空")
        model_id = model if model in ("0", "3") else "0"
        body = _build_body(prompt, model_id)
        resp = open_stream(_query_url(), body, _headers(pairs), timeout=timeout)
        state = {"content_buf": {}, "thinking_buf": {}, "thinking_ids": set()}
        buf = b""
        got_error = None
        for raw in resp:
            buf += raw if isinstance(raw, bytes) else raw.encode("utf-8")
            while True:
                sep = buf.find(b"\n\n")
                if sep < 0:
                    break
                frame = buf[:sep].decode("utf-8", "ignore")
                buf = buf[sep + 2:]
                event, data = _frame_event(frame)
                if not data or data == "[DONE]":
                    continue
                if event not in ("STREAM_MSG_NOTIFY", "STREAM_CHUNK"):
                    continue
                try:
                    obj = json.loads(data)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    if obj.get("code") not in (None, 0):
                        got_error = obj.get("message") or str(obj)[:200]
                    blocks = []
                    _walk_content_blocks(obj, blocks)
                    _apply_blocks(blocks, state)
        content = "".join(state["content_buf"].values()).strip()
        thinking = "".join(state["thinking_buf"].values()).strip()
        if not content and not thinking:
            raise PluginError(got_error or "豆包没有返回内容（登录态可能失效，请重新扫码）")
        return {"content": content, "thinking": thinking, "tool_calls": []}

    def status(self):
        st = {"name": self.name, "prefix": self.prefix, "ok": True, "models": len(MODELS)}
        try:
            _cookies()
        except PluginError as e:
            st["ok"] = False
            st["error"] = e.message
        return st
