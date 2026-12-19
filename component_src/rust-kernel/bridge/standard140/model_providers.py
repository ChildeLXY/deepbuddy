# -*- coding: utf-8 -*-
"""
DeepBuddy · 模型 provider 统一层（架构 P3）
===========================================
把本地 Ollama（/api/chat）与云端 OpenAI 兼容（/v1/chat/completions）统一为同一接口，
agent 不感知后端；重试/限流/计量/故障转移全部独立于业务逻辑。

HTTP 传输可注入（默认 urllib，测试用 mock），不依赖第三方库。
"""

import os
import time
import json
import urllib.request
import urllib.error

__all__ = ["ModelProvider", "ProviderRouter", "UsageMeter",
           "ProviderError", "RateLimitError", "default_transport"]


class ProviderError(Exception):
    pass


class RateLimitError(ProviderError):
    pass


# ============================================================ HTTP 传输
def default_transport(url, payload, headers, timeout=300):
    """urllib 实现：返回响应 dict；429/5xx 抛带状态码的异常。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        retry_after = e.headers.get("Retry-After") if e.headers else None
        if e.code == 429:
            raise RateLimitError("429 限流，retry_after=%s" % retry_after)
        if 500 <= e.code < 600:
            raise ProviderError("服务端错误 %d: %s" % (e.code, body[:200]))
        raise ProviderError("请求失败 %d: %s" % (e.code, body[:200]))


# ============================================================ 计量
class UsageMeter(object):
    def __init__(self):
        self.calls = 0
        self.errors = 0
        self.retries = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self._lock = __import__("threading").RLock()

    def record(self, usage=None, error=False, retried=0):
        with self._lock:
            self.calls += 1
            self.errors += 1 if error else 0
            self.retries += retried
            u = usage or {}
            self.prompt_tokens += u.get("prompt_tokens", 0)
            self.completion_tokens += u.get("completion_tokens", 0)

    def snapshot(self):
        return {"calls": self.calls, "errors": self.errors,
                "retries": self.retries,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens}


# ============================================================ Provider
class ModelProvider(object):
    def __init__(self, name, base_url, kind="ollama", api_key=None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.kind = kind                      # ollama | openai
        self.api_key = api_key

    def _url(self):
        if self.kind == "openai":
            return self.base_url + "/v1/chat/completions"
        return self.base_url + "/api/chat"

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.kind == "openai" and self.api_key:
            h["Authorization"] = "Bearer " + self.api_key
        return h

    def _payload(self, messages, model, max_tokens, temperature, json_mode):
        if self.kind == "openai":
            p = {"model": model, "messages": messages,
                 "temperature": temperature, "max_tokens": max_tokens,
                 "stream": False}
            if json_mode:
                p["response_format"] = {"type": "json_object"}
            return p
        p = {"model": model, "messages": messages, "stream": False,
             "options": {"temperature": temperature,
                         "num_predict": max_tokens}}
        if json_mode:
            p["format"] = "json"
        return p

    def parse(self, out):
        if self.kind == "openai":
            ch = (out.get("choices") or [{}])[0]
            msg = ch.get("message") or {}
            content = (msg.get("content") or "").strip()
            thinking = (msg.get("reasoning_content") or
                        msg.get("reasoning") or "").strip()
        else:
            msg = out.get("message") or {}
            content = (msg.get("content") or "").strip()
            thinking = (msg.get("thinking") or "").strip()
        return {"content": content, "thinking": thinking,
                "usage": out.get("usage") or {}}

    def chat(self, messages, model, max_tokens=3000, temperature=0.2,
             json_mode=False, transport=None, timeout=300):
        transport = transport or default_transport
        out = transport(self._url(),
                        self._payload(messages, model, max_tokens,
                                      temperature, json_mode),
                        self._headers(), timeout)
        return self.parse(out)


# ============================================================ 路由
class ProviderRouter(object):
    def __init__(self, meter=None, max_retries=3, base_delay=1.0):
        self.providers = []
        self.meter = meter or UsageMeter()
        self.max_retries = max_retries
        self.base_delay = base_delay

    def add(self, provider):
        self.providers.append(provider)
        return self

    def _attempt(self, provider, kwargs, transport):
        retries = 0
        for attempt in range(self.max_retries + 1):
            try:
                result = provider.chat(transport=transport, **kwargs)
                self.meter.record(result.get("usage"), retried=retries)
                return result
            except RateLimitError:
                retries += 1
                if attempt >= self.max_retries:
                    raise
                time.sleep(self.base_delay * (2 ** attempt))
            except ProviderError:
                # 非限流错误不重试，直接交给故障转移
                break
        self.meter.record(error=True, retried=retries)
        raise ProviderError("provider %s 调用失败" % provider.name)

    def chat(self, transport=None, **kwargs):
        """重试 + 故障转移：依次尝试已注册 provider，全部失败才报错。"""
        if not self.providers:
            raise ProviderError("未注册任何 provider")
        last = None
        for provider in self.providers:
            try:
                return self._attempt(provider, kwargs, transport)
            except ProviderError as e:
                last = e
                continue
        raise ProviderError("所有 provider 均失败: %r" % last)
