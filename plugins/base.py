# -*- coding: utf-8 -*-
"""DeepBuddy 模型插件基类：统一的 HTTP / 流式工具。"""

import json
import os
import ssl
import sys
import urllib.error
import urllib.request

def _state_dir():
    env = os.environ.get("DEEPBUDDY_PLUGIN_STATE")
    if env:
        d = env
    elif getattr(sys, "frozen", False):
        root = os.path.dirname(os.path.dirname(os.path.abspath(sys.executable)))
        d = os.path.join(root, "plugins", "state")
    else:
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state")
    os.makedirs(d, exist_ok=True)
    return d


STATE_DIR = _state_dir()

SSL_CTX = ssl.create_default_context()


class PluginError(Exception):
    """插件侧可读错误（上游拒绝、未登录等），由网关翻译成 Ollama 错误。"""

    def __init__(self, message, status=0, body=""):
        Exception.__init__(self, message)
        self.message = message
        self.status = status
        self.body = body


def state_path(name):
    return os.path.join(STATE_DIR, name)


def load_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def request_json(url, payload=None, headers=None, timeout=60, method=None):
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = dict(headers or {})
    if data is not None and "Content-Type" not in headers:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
            raw = r.read().decode("utf-8", "ignore")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        raise PluginError("HTTP %s" % e.code, e.code, body[:2000])
    except Exception as e:
        raise PluginError("网络错误：%s" % e)


def open_stream(url, payload, headers=None, timeout=300):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = dict(headers or {})
    headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        return urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        raise PluginError("HTTP %s" % e.code, e.code, body[:2000])
    except Exception as e:
        raise PluginError("网络错误：%s" % e)


def iter_sse_lines(resp):
    for raw in resp:
        if isinstance(raw, bytes):
            line = raw.decode("utf-8", "ignore").rstrip("\r\n")
        else:
            line = raw.rstrip("\r\n")
        if line:
            yield line


class ModelPlugin(object):
    """插件协议：name/prefix/models()/chat()。"""

    name = "base"
    prefix = "base"
    label = "Base"

    def models(self):
        return []

    def chat(self, messages, model, tools=None, num_predict=3000,
             temperature=0.2, timeout=300):
        raise NotImplementedError

    def status(self):
        return {"name": self.name, "prefix": self.prefix, "ok": True}
