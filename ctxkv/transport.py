# -*- coding: utf-8 -*-
"""
transport —— server 调用抽象层（接口 + Fake + Http）
=====================================================

为什么要抽象：所有测试必须离线可跑，不能发起真实网络请求。engine 只依赖
Transport 接口；测试注入 FakeTransport 记录调用序列，生产再换 HttpTransport。

安全约束（硬约束 1）：
  - 禁止占用 8080 / 8099 端口；主线程正在 8080 上做 200k 深度计时，任何
    请求都可能污染结果。
  - HttpTransport 默认 disabled + dry_run：只有显式 enable、显式传 host/port，
    且端口不在黑名单（或被 allow_ports 白名单显式放行）时才真正发请求。
  - 黑名单端口即使 enable 也直接拒绝，除非白名单显式放行。
"""

import json
import urllib.parse
import urllib.request


class TransportError(Exception):
    pass


class TransportDisabledError(TransportError):
    """transport 未显式 enable 就尝试发请求。"""


class PortNotAllowedError(TransportError):
    """端口在黑名单内且未被白名单放行。"""


# 硬约束：这两个端口默认禁止连接
BLOCKED_PORTS = frozenset({8080, 8099})


def assert_port_allowed(port, allow_ports=()):
    """端口安全闸门：黑名单端口必须被 allow_ports 显式放行才允许通过。"""
    try:
        p = int(port)
    except (TypeError, ValueError):
        raise PortNotAllowedError("非法端口号: %r" % (port,))
    allowed = {int(x) for x in (allow_ports or ())}
    if p in BLOCKED_PORTS and p not in allowed:
        raise PortNotAllowedError(
            "端口 %d 在默认黑名单内（8080/8099 正在被计时任务占用），"
            "如需连接必须显式传入 allow_ports 白名单放行" % p)
    return p


class Transport:
    """server 调用接口。engine 只面向这一层编程。"""

    def get_slots(self):
        raise NotImplementedError

    def save_slot(self, slot_id, filename, **meta):
        raise NotImplementedError

    def restore_slot(self, slot_id, filename):
        raise NotImplementedError

    def erase_slot(self, slot_id):
        raise NotImplementedError


# ---------------------------------------------------------------- Fake
class FakeTransport(Transport):
    """测试用 transport：记录调用序列，不碰网络。

    restore_fail: 集合，里面的 slot_id restore 会抛 TransportError，
                  用来测「restore 失败回退重建」。
    """

    def __init__(self, restore_fail=()):
        self.calls = []
        self.slots = {}
        self.restore_fail = set(restore_fail)

    def _record(self, method, **kw):
        self.calls.append({"method": method, **kw})

    def get_slots(self):
        self._record("get_slots")
        return list(self.slots.values())

    def save_slot(self, slot_id, filename, **meta):
        self._record("save_slot", slot_id=slot_id, filename=filename, **meta)
        self.slots[str(slot_id)] = {"slot_id": str(slot_id), "filename": filename, **meta}
        return {"ok": True, "saved": filename}

    def restore_slot(self, slot_id, filename):
        self._record("restore_slot", slot_id=slot_id, filename=filename)
        if str(slot_id) in self.restore_fail:
            raise TransportError("fake: restore slot %s 失败" % slot_id)
        return {"ok": True, "restored": filename}

    def erase_slot(self, slot_id):
        self._record("erase_slot", slot_id=slot_id)
        self.slots.pop(str(slot_id), None)
        return {"ok": True, "erased": str(slot_id)}


# ---------------------------------------------------------------- Http
class HttpTransport(Transport):
    """urllib 实现。默认 disabled / dry_run，绝不默认发请求。

    参数：
      host        : server 主机，默认 127.0.0.1
      port        : server 端口，默认 None（未配置）
      enabled     : 默认 False；只有 True 才允许真正联网
      dry_run     : 默认 True；True 时只记录/打印，不发 HTTP
      allow_ports : 端口白名单，放行 8080/8099 必须显式列出
      timeout_sec : 请求超时
    """

    def __init__(self, host="127.0.0.1", port=None, enabled=False,
                 dry_run=True, allow_ports=(), timeout_sec=5):
        self.host = str(host or "127.0.0.1")
        self.port = port
        self.enabled = bool(enabled)
        self.dry_run = bool(dry_run)
        self.allow_ports = tuple(allow_ports or ())
        self.timeout_sec = float(timeout_sec)
        self.calls = []

    def enable(self, host=None, port=None, allow_ports=None):
        """显式启用真实连接。启用前做端口闸门校验。"""
        if host is not None:
            self.host = str(host)
        if port is not None:
            self.port = port
        if allow_ports is not None:
            self.allow_ports = tuple(allow_ports)
        assert_port_allowed(self.port, self.allow_ports)
        self.enabled = True
        self.dry_run = False
        return self

    # ---------------------------------------------------------- 内部
    def _guard(self):
        if not self.enabled:
            raise TransportDisabledError(
                "HttpTransport 未 enable：拒绝发请求（默认离线 / dry-run）")
        assert_port_allowed(self.port, self.allow_ports)

    def _url(self, action):
        q = urllib.parse.urlencode({"action": action})
        return "http://%s:%s/slots?%s" % (self.host, self.port, q)

    def _request(self, method, action, payload=None):
        self.calls.append({"method": method, "action": action, "payload": payload})
        if self.dry_run:
            return {"ok": True, "dry_run": True, "action": action}
        self._guard()
        body = json.dumps(payload or {}).encode("utf-8")
        req = urllib.request.Request(
            self._url(action), data=body, method="POST",
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return json.loads(raw)

    # ---------------------------------------------------------- 接口
    def get_slots(self):
        self.calls.append({"method": "get_slots"})
        if self.dry_run:
            return []
        self._guard()
        req = urllib.request.Request(self._url("list"), method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            raw = resp.read().decode("utf-8") or "{}"
            return json.loads(raw)

    def save_slot(self, slot_id, filename, **meta):
        return self._request("save_slot", "save",
                             {"slot_id": str(slot_id), "filename": filename, **meta})

    def restore_slot(self, slot_id, filename):
        return self._request("restore_slot", "restore",
                             {"slot_id": str(slot_id), "filename": filename})

    def erase_slot(self, slot_id):
        return self._request("erase_slot", "erase", {"slot_id": str(slot_id)})
