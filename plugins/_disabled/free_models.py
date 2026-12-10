# -*- coding: utf-8 -*-
"""免费模型反代插件：OpenCode Zen 公共免费通道（免 API Key）。

参考 DSH 插件 dsh-our-free-model 的免费车道：直接向 OpenCode Zen 的
OpenAI 兼容端点要模型清单与对话，只保留 *-free 模型。
"""

import json
import time

from .base import (ModelPlugin, PluginError, load_json, request_json,
                   open_stream, iter_sse_lines, save_json, state_path)

BASE = "https://opencode.ai/zen/v1"
MODELS_FILE = state_path("free_models.json")


class FreeModelsPlugin(ModelPlugin):
    name = "free"
    prefix = "free"
    label = "免费模型"

    def __init__(self):
        self._models = []
        self._at = 0.0

    def models(self):
        if self._models and time.time() - self._at < 1800:
            return self._models
        cached = load_json(MODELS_FILE)
        if isinstance(cached, dict) and cached.get("models"):
            self._models = cached["models"]
            self._at = float(cached.get("at") or 0)
            if time.time() - self._at < 86400:
                return self._models
        try:
            out = request_json(BASE + "/models", timeout=30,
                               headers={"User-Agent": "Mozilla/5.0"})
            rows = out.get("data") or []
            models = []
            for m in rows:
                mid = str(m.get("id") or "")
                name = str(m.get("name") or mid)
                if not mid or ("free" not in mid.lower() and "free" not in name.lower()):
                    continue
                models.append({
                    "id": mid,
                    "name": name,
                    "vision": "image" in json.dumps(m.get("modalities") or {}),
                    "tools": True,
                    "reasoning": True,
                    "ctx": int(m.get("context_window") or 131072),
                })
            models.sort(key=lambda x: x["id"])
            if models:
                self._models = models
                self._at = time.time()
                save_json(MODELS_FILE, {"at": self._at, "models": models})
        except PluginError:
            pass
        return self._models

    def chat(self, messages, model, tools=None, num_predict=3000,
             temperature=0.2, timeout=300):
        body = {
            "model": model,
            "messages": messages,
            "stream": True,
            "max_tokens": int(num_predict or 3000),
        }
        if tools:
            body["tools"] = tools
        if temperature is not None:
            body["temperature"] = temperature
        headers = {"User-Agent": "Mozilla/5.0", "Accept": "text/event-stream"}
        try:
            resp = open_stream(BASE + "/chat/completions", body, headers, timeout=timeout)
        except PluginError as e:
            if e.status == 429:
                raise PluginError("免费额度被上游限流（OpenCode Zen 今日额度用完），换一个免费模型或稍后再试", 429, e.body)
            raise
        content, thinking = [], []
        slots = {}
        for line in iter_sse_lines(resp):
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data:
                continue
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            if chunk.get("error"):
                err = chunk["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise PluginError(msg or "免费模型返回错误")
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
        models = self.models()
        return {"name": self.name, "prefix": self.prefix,
                "ok": bool(models), "models": len(models),
                "error": "" if models else "拿不到免费模型清单"}
