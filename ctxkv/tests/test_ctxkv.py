# -*- coding: utf-8 -*-
"""
ctxkv 包离线单元测试
====================

直接运行：
    python -m unittest discover -s ctxkv\\tests -v

全部用 FakeTransport / 纯函数，不发起真实网络请求，不连 8080/8099。

覆盖矩阵：
  1. 正常切段（消息边界、system 进前缀）
  2. 超预算截断（system + 摘要位 + 最近 N 轮）
  3. 前缀复用命中（指纹一致 → restore 快路径）
  4. restore 成功（transport 记录 restore_slot）
  5. restore 失败回退（fallback rebuild）
  6. slot 冲突（erase 旧记录后再占用）
  7. checkpoint 老化淘汰
  8. 磁盘上限触发 LRU 清理
  9. 非法/黑名单端口被拒
 10. dry-run 不发真实请求
 11. 预算边界（刚好等于上限不超，+1 即超）
 12. 空会话
 13. 前缀固定不被切断
 14. 内存上限先于窗口成为瓶颈
"""

import os
import sys
import unittest

BASE = os.path.dirname(os.path.abspath(__file__))
PKG_PARENT = os.path.dirname(BASE)
sys.path.insert(0, PKG_PARENT)

from ctxkv import budget, checkpoint, segmenter, transport, engine  # noqa: E402


def sys_msg():
    return {"role": "system", "content": "你是 DeepBuddy，Bonsai 本地助手。"}


def hist(pairs=10, body_len=300):
    msgs = [sys_msg(), {"role": "user", "content": "任务：整理 D 盘报告"}]
    for i in range(pairs):
        msgs.append({"role": "assistant", "content": "第 %d 步执行结果" % i})
        msgs.append({"role": "user", "content": "【工具 检索】" + "甲" * body_len})
    return msgs


class TestSegmenter(unittest.TestCase):
    def test_01_segment_normal(self):
        msgs = hist(pairs=12, body_len=200)
        segs = segmenter.segment_session(msgs, max_tokens=1200)
        self.assertTrue(len(segs) >= 2, "长会话应被切成多段")
        # system 整体在第一段，不被切到后续段
        self.assertTrue(all(m.get("role") == "system" for m in segs[0]))
        for seg in segs[1:]:
            self.assertFalse(any(m.get("role") == "system" for m in seg))

    def test_13_prefix_not_cut(self):
        msgs = hist(pairs=8, body_len=150)
        out = segmenter.split_prefix_incremental(
            msgs, prefix_tokens=300, segment_tokens=800)
        # system 一定在前缀里
        self.assertEqual(out["prefix"][0]["role"], "system")
        # 前缀不含任何工具结果消息被孤立
        for m in out["prefix"]:
            self.assertFalse(str(m.get("content") or "").startswith("【工具 "))
        # 增量段至少一段
        self.assertTrue(out["segments"])


class TestBudget(unittest.TestCase):
    def test_11_boundary_equal_is_not_over(self):
        kv = budget.DEFAULT_KV_BYTES_PER_TOKEN
        # 内存上限恰好支撑 1000 token（乘安全比例后取整）
        usable = 1000
        mem_limit = int(usable * kv / budget.SAFETY_RATIO)
        eq = budget.evaluate(ctx_size=100000, mem_limit_bytes=mem_limit,
                              used_tokens=usable, kv_per_token=kv)
        self.assertNotEqual(eq.action, "over_budget",
                            "刚好等于上限不算超预算（%s）" % eq.reason)
        over = budget.evaluate(ctx_size=100000, mem_limit_bytes=mem_limit,
                               used_tokens=usable + 1, kv_per_token=kv)
        self.assertEqual(over.action, "over_budget", "+1 token 应判超预算")

    def test_14_memory_limit_first(self):
        kv = budget.DEFAULT_KV_BYTES_PER_TOKEN
        # 窗口很大，但内存只够 500 token
        mem_limit = int(500 * kv / budget.SAFETY_RATIO)
        r = budget.evaluate(ctx_size=262144, mem_limit_bytes=mem_limit,
                            used_tokens=480, kv_per_token=kv)
        self.assertTrue(r.free_mem_tokens < r.free_ctx_tokens,
                        "内存先成为瓶颈")
        self.assertEqual(r.action, "near_limit")
        r2 = budget.evaluate(ctx_size=262144, mem_limit_bytes=mem_limit,
                             used_tokens=520, kv_per_token=kv)
        self.assertEqual(r2.action, "over_budget")
        self.assertIn("内存", r2.reason)


class TestCheckpoint(unittest.TestCase):
    def setUp(self):
        self.clock = [1000.0]
        self.mgr = checkpoint.CheckpointManager(
            max_disk_bytes=10_000_000, max_age_sec=300,
            clock=lambda: self.clock[0])

    def test_07_aging_eviction(self):
        self.clock[0] = 1000.0
        self.mgr.register("0", "slot_0_0001.bin", 28000, 1_000_000,
                          prefix_hash="abc123")
        self.clock[0] = 1000.0 + 301.0
        evicted = self.mgr.evict_age()
        self.assertEqual(len(evicted), 1, "超过 max_age_sec 应被淘汰")
        self.assertEqual(self.mgr.active_slots(), [])

    def test_08_disk_quota_lru(self):
        mgr = checkpoint.CheckpointManager(max_disk_bytes=1_200,
                                           clock=lambda: self.clock[0])
        self.clock[0] = 1000.0
        a = mgr.register("0", "slot_0_0001.bin", 100, 700)
        self.clock[0] = 1010.0
        b = mgr.register("1", "slot_1_0001.bin", 100, 700)
        # A 最久未用 → LRU 先淘汰 A
        evicted = mgr.enforce_quota()
        self.assertEqual(len(evicted), 1)
        self.assertEqual(evicted[0].filename, a.filename)
        self.assertEqual(mgr.active_slots(), [b.slot_id])

    def test_06_slot_conflict(self):
        self.mgr.occupy("0", 28000, 1_000_000, prefix_hash="h1")
        with self.assertRaises(checkpoint.SlotConflictError):
            self.mgr.occupy("0", 28000, 1_000_000, prefix_hash="h2")
        # engine 层冲突处理：erase 旧记录后再占
        tp = transport.FakeTransport()
        eng = engine.ContextEngine(tp, ctx_size=100000,
                                   mem_limit_bytes=10**12,
                                   checkpoint_manager=self.mgr)
        cp1 = self.mgr.find("0")
        cp2 = eng._acquire_slot("0", 30000, 1_100_000, "h3")
        self.assertNotEqual(cp1.filename, cp2.filename)
        self.assertIn({"method": "erase_slot", "slot_id": "0"}, tp.calls)
        self.assertEqual(self.mgr.find("0").filename, cp2.filename)


class TestTransport(unittest.TestCase):
    def test_09_blocked_port_rejected(self):
        tp = transport.HttpTransport()
        with self.assertRaises(transport.PortNotAllowedError):
            tp.enable(host="127.0.0.1", port=8080)
        with self.assertRaises(transport.PortNotAllowedError):
            tp.enable(host="127.0.0.1", port=8099)
        # 白名单显式放行才可通过闸门
        tp2 = transport.HttpTransport()
        tp2.enable(host="127.0.0.1", port=8099, allow_ports=[8099])
        self.assertEqual(tp2.port, 8099)
        # 非法端口号
        with self.assertRaises(transport.PortNotAllowedError):
            transport.assert_port_allowed("abc")

    def test_10_dry_run_no_request(self):
        tp = transport.HttpTransport()  # 默认 disabled + dry_run
        res = tp.save_slot("0", "slot_0_0001.bin", tokens=28000)
        self.assertTrue(res.get("dry_run"))
        self.assertEqual(tp.get_slots(), [])
        # dry_run 路径不触发 enabled 闸门
        self.assertFalse(tp.enabled)
        # 关掉 dry_run 但未 enable → 拒绝发请求
        tp.dry_run = False
        with self.assertRaises(transport.TransportDisabledError):
            tp.save_slot("0", "x.bin")


class TestEngine(unittest.TestCase):
    def _engine(self, tp, **kw):
        defaults = dict(ctx_size=100000, mem_limit_bytes=10**12,
                        kv_per_token=budget.DEFAULT_KV_BYTES_PER_TOKEN,
                        prefix_tokens=300, segment_tokens=800,
                        keep_turns=6)
        defaults.update(kw)
        return engine.ContextEngine(tp, checkpoint_manager=checkpoint.CheckpointManager(),
                                    **defaults)

    def test_02_truncate_over_budget(self):
        eng = self._engine(transport.FakeTransport(), ctx_size=4000)
        msgs = hist(pairs=12, body_len=200)
        trimmed, dropped = eng.truncate(msgs, budget_tokens=1500)
        self.assertGreater(dropped, 0, "超预算应丢弃部分消息")
        self.assertEqual(trimmed[0]["role"], "system", "system 永远保留")
        self.assertTrue(any("摘要位" in str(m.get("content") or "")
                             for m in trimmed), "插入摘要位提示")
        # 尾部最近消息保留
        self.assertEqual(trimmed[-1]["role"], "user")

    def test_03_prefix_reuse_hit(self):
        tp = transport.FakeTransport()
        eng = self._engine(tp)
        msgs = hist(pairs=6, body_len=120)
        phash = segmenter.prefix_hash([msgs[0]])
        # 预登记一条前缀一致的 checkpoint
        eng.mgr.register("0", "slot_0_0001.bin", 28000, 1_000_000,
                         prefix_hash=phash)
        res = eng.handle(msgs)
        self.assertEqual(res["action"], "reuse_prefix")
        self.assertTrue(any(c["method"] == "restore_slot" for c in tp.calls))
        self.assertEqual(res["metrics"]["saved_seconds"],
                         round(engine.DEFAULT_COLD_SEC - engine.DEFAULT_REUSE_SEC, 2))

    def test_04_restore_success(self):
        tp = transport.FakeTransport()
        eng = self._engine(tp)
        msgs = hist(pairs=4, body_len=100)
        phash = segmenter.prefix_hash([msgs[0]])
        eng.mgr.register("0", "slot_0_0001.bin", 28000, 1_000_000,
                         prefix_hash=phash)
        res = eng.handle(msgs)
        self.assertEqual(res["action"], "reuse_prefix")
        self.assertIn({"method": "restore_slot", "slot_id": "0",
                       "filename": "slot_0_0001.bin"}, tp.calls)
        self.assertTrue(any(e["event"] == "restore_ok" for e in res["trace"]))

    def test_05_restore_fail_fallback(self):
        tp = transport.FakeTransport(restore_fail={"0"})
        eng = self._engine(tp)
        msgs = hist(pairs=4, body_len=100)
        phash = segmenter.prefix_hash([msgs[0]])
        eng.mgr.register("0", "slot_0_0001.bin", 28000, 1_000_000,
                         prefix_hash=phash)
        res = eng.handle(msgs)
        self.assertEqual(res["action"], "restore_fallback_rebuild")
        self.assertTrue(any(e["event"] == "restore_failed" for e in res["trace"]))
        self.assertEqual(res["metrics"]["saved_seconds"], 0.0)
        self.assertEqual(res["metrics"]["est_seconds"], engine.DEFAULT_COLD_SEC)

    def test_12_empty_session(self):
        eng = self._engine(transport.FakeTransport())
        res = eng.handle([])
        self.assertEqual(res["messages"], [])
        self.assertIn(res["action"], ("continue_incremental", "ok"))
        trimmed, dropped = eng.truncate([], budget_tokens=1000)
        self.assertEqual(trimmed, [])
        self.assertEqual(dropped, 0)

    def test_save_slot_when_near_limit(self):
        # 窗口压小，迫使接近上限 → save_slot（866 token 落在 0.8U~U 区间）
        tp = transport.FakeTransport()
        eng = self._engine(tp, ctx_size=1400, output_reserve=200)
        msgs = hist(pairs=6, body_len=120)
        res = eng.handle(msgs)
        self.assertEqual(res["action"], "save_slot")
        self.assertTrue(any(c["method"] == "save_slot" for c in tp.calls))


if __name__ == "__main__":
    unittest.main(verbosity=2)
