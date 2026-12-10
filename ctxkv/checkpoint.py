# -*- coding: utf-8 -*-
"""
checkpoint —— slot checkpoint 生命周期管理
==========================================

对接 llama-server 的 /slots 语义（slot_id + filename）：
  GET  /slots              列出已保存 slot
  POST /slots?action=save  保存 slot 到文件
  POST /slots?action=restore 从文件恢复 slot
  POST /slots?action=erase  擦除 slot

本模块只管 host 侧的簿记：命名编号、老化淘汰、磁盘占用上限、slot 冲突；
真正的网络调用走 transport 抽象层（transport.py），这里不联网。

淘汰策略：
  - 老化：超过 max_age_sec 的 checkpoint 优先淘汰
  - 磁盘上限：超过 max_disk_bytes 时按 LRU（last_used_at 最旧）逐个淘汰，
    直到占用回落上限以内
"""

import os
import time


class CheckpointError(Exception):
    pass


class SlotConflictError(CheckpointError):
    """目标 slot 已被另一份活跃上下文占用。"""


class Checkpoint:
    """一条 checkpoint 记录。"""

    __slots__ = ("slot_id", "filename", "created_at", "last_used_at",
                 "tokens", "bytes", "prefix_hash", "note")

    def __init__(self, slot_id, filename, created_at, tokens, size_bytes,
                 prefix_hash="", last_used_at=None, note=""):
        self.slot_id = str(slot_id)
        self.filename = str(filename)
        self.created_at = float(created_at)
        self.last_used_at = float(last_used_at or created_at)
        self.tokens = int(tokens)
        self.bytes = int(size_bytes)
        self.prefix_hash = str(prefix_hash)
        self.note = str(note)

    def touch(self, now):
        self.last_used_at = float(now)

    def as_dict(self):
        return {"slot_id": self.slot_id, "filename": self.filename,
                "created_at": self.created_at, "last_used_at": self.last_used_at,
                "tokens": self.tokens, "bytes": self.bytes,
                "prefix_hash": self.prefix_hash, "note": self.note}


class CheckpointManager:
    """checkpoint 登记表 + 淘汰器。clock 可注入，方便离线测时间老化。"""

    def __init__(self, slot_save_dir="", max_disk_bytes=0, max_age_sec=0,
                 clock=time.time):
        self.slot_save_dir = str(slot_save_dir or "")
        self.max_disk_bytes = int(max_disk_bytes)
        self.max_age_sec = int(max_age_sec)
        self._clock = clock
        self._items = []          # list[Checkpoint]
        self._seq = 0

    # ------------------------------------------------------------ 命名/编号
    def next_filename(self, slot_id):
        """生成单调递增的 checkpoint 文件名：slot_<id>_<n>.bin。"""
        self._seq += 1
        return "slot_%s_%04d.bin" % (str(slot_id), self._seq)

    def path_of(self, filename):
        if self.slot_save_dir:
            return os.path.join(self.slot_save_dir, filename)
        return filename

    # ------------------------------------------------------------ 登记/查找
    def register(self, slot_id, filename, tokens, size_bytes,
                 prefix_hash="", note=""):
        now = self._clock()
        cp = Checkpoint(slot_id, filename, now, tokens, size_bytes,
                        prefix_hash=prefix_hash, note=note)
        self._items.append(cp)
        return cp

    def find(self, slot_id):
        for cp in self._items:
            if cp.slot_id == str(slot_id):
                return cp
        return None

    def find_by_prefix(self, prefix_hash):
        """按前缀指纹找可复用的 checkpoint（前缀没变才能 restore）。"""
        for cp in self._items:
            if cp.prefix_hash and cp.prefix_hash == prefix_hash:
                return cp
        return None

    def active_slots(self):
        return [cp.slot_id for cp in self._items]

    def occupy(self, slot_id, tokens, size_bytes, prefix_hash="", note=""):
        """占用一个 slot；冲突时抛 SlotConflictError（由 engine 决定换槽/擦除）。"""
        existing = self.find(slot_id)
        if existing is not None:
            raise SlotConflictError("slot %s 已被 %s 占用" % (slot_id, existing.filename))
        filename = self.next_filename(slot_id)
        return self.register(slot_id, filename, tokens, size_bytes,
                             prefix_hash=prefix_hash, note=note)

    def free(self, slot_id):
        """擦除某 slot 的登记记录，返回被移除的 checkpoint（没有则 None）。"""
        for i, cp in enumerate(self._items):
            if cp.slot_id == str(slot_id):
                return self._items.pop(i)
        return None

    # ------------------------------------------------------------ 占用统计
    def total_bytes(self):
        return sum(cp.bytes for cp in self._items)

    def total_tokens(self):
        return sum(cp.tokens for cp in self._items)

    # ------------------------------------------------------------ 淘汰
    def evict_age(self, now=None):
        """淘汰超过 max_age_sec 的 checkpoint，返回被淘汰列表。"""
        if self.max_age_sec <= 0:
            return []
        now = self._clock() if now is None else float(now)
        keep, evicted = [], []
        for cp in self._items:
            if now - cp.created_at > self.max_age_sec:
                evicted.append(cp)
            else:
                keep.append(cp)
        self._items = keep
        return evicted

    def enforce_quota(self, now=None):
        """磁盘超限时按 LRU（last_used_at 最旧）淘汰，直到回落上限内。

        返回被淘汰列表。max_disk_bytes=0 表示不限磁盘。
        """
        if self.max_disk_bytes <= 0:
            return []
        now = self._clock() if now is None else float(now)
        evicted = []
        ordered = sorted(self._items, key=lambda c: c.last_used_at)
        for cp in ordered:
            if self.total_bytes() <= self.max_disk_bytes:
                break
            self._items.remove(cp)
            evicted.append(cp)
        return evicted

    def touch(self, slot_id, now=None):
        cp = self.find(slot_id)
        if cp:
            cp.touch(self._clock() if now is None else float(now))
        return cp
