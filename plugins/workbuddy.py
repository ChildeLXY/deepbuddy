# -*- coding: utf-8 -*-
"""WorkBuddy 反代插件：复用本机 WorkBuddy 登录态，直连官方对话接口。

参考 DSH 插件 dsh-connect-workbuddy 的行为：
- 认领本机 WorkBuddy 桌面端留下的凭据（DSH 已刷新过的 vault 明文凭据）
- /v3/config 拉模型清单，/v2/chat/completions 走流式对话
- access token 过期时用 refresh token 续期
"""

import base64
import glob
import json
import os
import time

from .base import (ModelPlugin, PluginError, load_json, request_json,
                   open_stream, iter_sse_lines, save_json, state_path)

CONFIG_URL = "https://copilot.tencent.com/v3/config"
CHAT_URL = "https://copilot.tencent.com/v2/chat/completions"
REFRESH_URL = "https://copilot.tencent.com/v2/plugin/auth/token/refresh"

VAULT_DIRS = [
    r"E:\DSH-home\workbuddy-vault\cn",
    r"E:\DSH-home\workbuddy-vault\global",
]
LEGACY_FILES = [
    r"E:\DSH-home\.workbuddy-auth.cn.json",
    r"E:\DSH-home\.workbuddy-auth.json",
]
CACHE_FILE = state_path("workbuddy_cred.json")
MODELS_FILE = state_path("workbuddy_models.json")

KEEP_MODELS = [
    ("fast-model", "快速"),
    ("balanced-model", "均衡"),
    ("deep-model", "极致"),
    ("hy4std", "Hy4"),
    ("hy4flash-free", "Hy4 flash"),
    ("deepseek-v4.1-flash", "DeepSeek-V4.1-Flash"),
    ("glm-5.4", "GLM-5.4"),
    ("glm-5.3", "GLM-5.3"),
    ("glm-5.3-flash", "GLM-5.3-Flash"),
]

PRODUCT_UA = "WorkBuddy/5.8.3 WorkBuddy/5.8.3 CLI/2.161.0"
CHAT_UA = "CLI/2.63.2 CodeBuddy/2.63.2"


def _jwt_payload(token):
    try:
        part = token.split(".")[1]
        part += "=" * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part).decode("utf-8"))
    except Exception:
        return {}


def _read_vault():
    best = None
    for d in VAULT_DIRS:
        for p in glob.glob(os.path.join(d, "*.json")):
            try:
                j = json.load(open(p, "r", encoding="utf-8"))
                auth = j.get("auth") or {}
                if not auth.get("accessToken"):
                    continue
                row = {
                    "accessToken": auth.get("accessToken"),
                    "refreshToken": auth.get("refreshToken") or "",
                    "expiresAt": int(auth.get("expiresAt") or 0),
                    "domain": auth.get("domain") or "www.workbuddy.cn",
                    "source": "vault:" + p,
                }
                if best is None or row["expiresAt"] > best["expiresAt"]:
                    best = row
            except Exception:
                continue
    return best


def _read_legacy():
    for p in LEGACY_FILES:
        j = load_json(p)
        if not isinstance(j, dict):
            continue
        auth = j.get("auth") if isinstance(j.get("auth"), dict) else j
        if auth.get("accessToken"):
            return {
                "accessToken": auth.get("accessToken"),
                "refreshToken": auth.get("refreshToken") or "",
                "expiresAt": int(auth.get("expiresAt") or 0),
                "domain": auth.get("domain") or "www.workbuddy.cn",
                "source": "legacy:" + p,
            }
    return None


def _load_cred():
    cred = _read_vault()
    if cred is None:
        cred = _read_legacy()
    if cred is None:
        cred = load_json(CACHE_FILE)
    if not isinstance(cred, dict) or not cred.get("accessToken"):
        raise PluginError("未找到 WorkBuddy 登录态：请先在本机登录 WorkBuddy 桌面端")
    exp = int(cred.get("expiresAt") or 0)
    if exp and exp - time.time() < 300 and cred.get("refreshToken"):
        cred = _refresh(cred)
    return cred


def _base_headers(cred, chat=False):
    token = cred["accessToken"]
    uid = _jwt_payload(token).get("sub") or ""
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/json, text/plain, */*",
        "User-Agent": CHAT_UA if chat else PRODUCT_UA,
        "Origin": "https://www.codebuddy.cn",
        "Referer": "https://www.codebuddy.cn/",
        "X-Requested-With": "XMLHttpRequest",
        "X-User-Id": uid,
    }
    domain = (cred.get("domain") or "").lower()
    if "workbuddy" in domain:
        headers["X-Domain"] = "www.workbuddy.cn"
    return headers


def _refresh(cred):
    headers = {
        "User-Agent": PRODUCT_UA,
        "Accept": "application/json, text/plain, */*",
        "X-Refresh-Token": cred.get("refreshToken") or "",
        "X-Auth-Refresh-Source": "workbuddy",
        "Origin": "https://www.codebuddy.cn",
        "Referer": "https://www.codebuddy.cn/",
    }
    try:
        out = request_json(REFRESH_URL, {}, headers, timeout=30, method="POST")
    except PluginError:
        return cred
    data = out.get("data") if isinstance(out, dict) else None
    if not isinstance(data, dict):
        return cred
    token = data.get("accessToken") or data.get("access_token")
    if not token:
        return cred
    new = dict(cred)
    new["accessToken"] = token
    new["refreshToken"] = data.get("refreshToken") or data.get("refresh_token") or cred.get("refreshToken")
    new["expiresAt"] = int(data.get("expiresAt") or data.get("expires_at") or 0)
    if not new["expiresAt"]:
        new["expiresAt"] = int(time.time()) + 7200
    try:
        save_json(CACHE_FILE, new)
    except Exception:
        pass
    return new


class WorkBuddyPlugin(ModelPlugin):
    name = "workbuddy"
    prefix = "wb"
    label = "WorkBuddy"

    def __init__(self):
        self._models = []
        self._models_at = 0.0

    def models(self):
        kept = []
        by_id = {}
        cached = load_json(MODELS_FILE)
        source = []
        if isinstance(cached, dict) and cached.get("models"):
            source = cached["models"]
        if not source or time.time() - self._models_at > 1800:
            try:
                cred = _load_cred()
                out = request_json(CONFIG_URL, headers=_base_headers(cred), timeout=30)
                rows = ((out or {}).get("data") or {}).get("models") or []
                source = []
                for m in rows:
                    mid = str(m.get("id") or "")
                    if not mid:
                        continue
                    source.append({
                        "id": mid,
                        "name": m.get("name") or mid,
                        "vision": bool(m.get("supportsImages")),
                        "tools": bool(m.get("supportsToolCall")),
                        "reasoning": bool(m.get("supportsReasoning")),
                        "ctx": int(m.get("maxInputTokens") or 0) or 128000,
                    })
                if source:
                    save_json(MODELS_FILE, {"at": time.time(), "models": source})
            except PluginError:
                pass
        self._models_at = time.time()
        for row in source:
            by_id[row["id"]] = row
        for mid, name in KEEP_MODELS:
            row = by_id.get(mid) or {"id": mid, "name": name, "vision": False,
                                     "tools": True, "reasoning": False, "ctx": 128000}
            row = dict(row)
            row["name"] = name
            kept.append(row)
        self._models = kept
        return kept

    def chat(self, messages, model, tools=None, num_predict=3000,
             temperature=0.2, timeout=300):
        cred = _load_cred()
        body = {
            "model": model,
            "messages": messages,
            "stream": True,
            "max_tokens": int(num_predict or 3000),
        }
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if temperature is not None:
            body["temperature"] = temperature
        headers = _base_headers(cred, chat=True)
        headers["Accept"] = "text/event-stream"
        try:
            resp = open_stream(CHAT_URL, body, headers, timeout=timeout)
        except PluginError as e:
            if e.status in (401, 403):
                cred = _refresh(cred)
                headers = _base_headers(cred, chat=True)
                headers["Accept"] = "text/event-stream"
                resp = open_stream(CHAT_URL, body, headers, timeout=timeout)
            else:
                raise
        content, thinking = [], []
        slots = {}
        for line in iter_sse_lines(resp):
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data or data == "[DONE]":
                if data == "[DONE]":
                    break
                continue
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            if isinstance(chunk, dict) and chunk.get("error"):
                err = chunk["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise PluginError(msg or "WorkBuddy 返回错误")
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            if delta.get("content"):
                content.append(delta["content"])
            rc = delta.get("reasoning_content") or delta.get("reasoning")
            if rc:
                thinking.append(rc)
            for tc in delta.get("tool_calls") or []:
                idx = tc.get("index", len(slots))
                slot = slots.setdefault(idx, {"id": "", "type": "function",
                                              "function": {"name": "", "arguments": ""}})
                if tc.get("id"):
                    slot["id"] = tc["id"]
                fn = tc.get("function") or {}
                if fn.get("name"):
                    slot["function"]["name"] = fn["name"]
                if fn.get("arguments"):
                    slot["function"]["arguments"] += fn["arguments"]
        return {
            "content": "".join(content).strip(),
            "thinking": "".join(thinking).strip(),
            "tool_calls": [slots[k] for k in sorted(slots)],
        }

    def status(self):
        st = {"name": self.name, "prefix": self.prefix, "ok": True}
        try:
            cred = _load_cred()
            st["account"] = _jwt_payload(cred["accessToken"]).get("sub", "")[:8] + "…"
            st["expiresAt"] = cred.get("expiresAt")
        except PluginError as e:
            st["ok"] = False
            st["error"] = e.message
        st["models"] = len(self.models())
        return st
