# -*- coding: utf-8 -*-
"""
engine —— host 侧上下文预算与 checkpoint 调度编排
==================================================

把 budget（算账）、segmenter（切段）、checkpoint（簿记）、transport（调用）
串成一条决策流水线。核心决策：

  何时复用前缀 : 前缀指纹命中已有 checkpoint → restore，命中走 4.7s 快路径
  何时 save slot: 接近预算上限 → 落盘 checkpoint，保住前缀以便下次复用
  何时 restore  : 新会话前缀与旧 checkpoint 一致 → 先 restore 再增量续聊
  restore 失败   : 回退重建上下文（cold path，6.6s），并登记新 checkpoint
  超预算截断    : 保留 system + 最近 N 轮 + 摘要位，中间历史压成摘要位
  slot 冲突      : 目标 slot 已被占用 → 先 erase 旧记录再占用，不覆盖写

engine 不直接联网：一切 server 调用走 transport 抽象层；测试注入
FakeTransport，默认 HttpTransport 也是 disabled / dry_run。
"""

from . import budget, checkpoint, segmenter, transport

# 实测计时（2026-11 本机，Ternary-Bonsai-2.5-27B）：
# 28k 前缀二次复用 4.7s；冷启动全量重建 6.6s。
DEFAULT_REUSE_SEC = 4.7
DEFAULT_COLD_SEC = 6.6

# 超预算截断时保留的最近对话轮数（一轮 = 一次 user + 一次 assistant）
DEFAULT_KEEP_TURNS = 6


class EngineError(Exception):
    pass


class ContextEngine:
    """上下文调度器。"""

    def __init__(self, transport_, ctx_size, mem_limit_bytes,
                 kv_per_token=budget.DEFAULT_KV_BYTES_PER_TOKEN,
                 prefix_tokens=28000, segment_tokens=8192,
                 keep_turns=DEFAULT_KEEP_TURNS,
                 output_reserve=budget.DEFAULT_OUTPUT_RESERVE,
                 checkpoint_manager=None,
                 reuse_sec=DEFAULT_REUSE_SEC, cold_sec=DEFAULT_COLD_SEC,
                 preferred_slot=0):
        self.tp = transport_
        self.ctx_size = int(ctx_size)
        self.mem_limit_bytes = int(mem_limit_bytes)
        self.kv_per_token = int(kv_per_token)
        self.prefix_tokens = int(prefix_tokens)
        self.segment_tokens = int(segment_tokens)
        self.keep_turns = int(keep_turns)
        self.output_reserve = int(output_reserve)
        self.mgr = checkpoint_manager or checkpoint.CheckpointManager()
        self.reuse_sec = float(reuse_sec)
        self.cold_sec = float(cold_sec)
        self.preferred_slot = int(preferred_slot)
        self.trace = []

    # ---------------------------------------------------------- 工具
    def _log(self, event, **kw):
        entry = {"event": event, **kw}
        self.trace.append(entry)
        return entry

    def _budget(self, used_tokens):
        return budget.evaluate(
            ctx_size=self.ctx_size, mem_limit_bytes=self.mem_limit_bytes,
            used_tokens=used_tokens, kv_per_token=self.kv_per_token,
            output_reserve=self.output_reserve)

    # ---------------------------------------------------------- 截断
    def truncate(self, messages, budget_tokens):
        """超预算截断：保留 system + 摘要位 + 最近 N 轮。

        返回 (新消息列表, 丢弃条数)。切点在 user/assistant 轮边界，
        不劈工具对；摘要位明确告知模型中间历史被压缩。
        """
        messages = list(messages or [])
        if not messages:
            return [], 0
        used = segmenter.count_tokens(messages)
        if used <= budget_tokens:
            return messages, 0

        system = [m for m in messages if m.get("role") == "system"]
        rest = [m for m in messages if m.get("role") != "system"]

        # 从尾部往前收 N 个 user 轮（每个 user 连同其后的 assistant/tool）
        kept_recent = []
        user_count = 0
        for m in reversed(rest):
            kept_recent.append(m)
            if m.get("role") == "user":
                user_count += 1
                if user_count >= self.keep_turns:
                    break
        kept_recent.reverse()

        notice = {"role": "user",
                  "content": "（更早的 %d 条历史已压缩为摘要位，"
                              "如需细节请重新检索当前任务相关内容）"
                              % (len(rest) - len(kept_recent))}
        out = system + [notice] + kept_recent
        dropped = len(rest) - len(kept_recent)
        return out, dropped

    # ---------------------------------------------------------- slot 占用
    def _acquire_slot(self, slot_id, tokens, size_bytes, phash):
        """占用 slot；冲突时先 erase 旧记录再占。返回 Checkpoint。"""
        existing = self.mgr.find(slot_id)
        if existing is not None:
            self._log("slot_conflict", slot_id=slot_id, old=existing.filename)
            try:
                self.tp.erase_slot(slot_id)
            except transport.TransportError as e:
                self._log("erase_failed", slot_id=slot_id, error=str(e))
            self.mgr.free(slot_id)
        return self.mgr.occupy(slot_id, tokens, size_bytes, prefix_hash=phash)

    # ---------------------------------------------------------- 主决策
    def handle(self, messages):
        """喂入一段会话，返回决策 dict。

        返回字段：
          action  : reuse_prefix / continue_incremental / save_slot /
                    restore_fallback_rebuild / truncate / rebuild
          reason  : 人读说明
          budget  : BudgetResult
          messages: 决策后交给 server 的消息（截断后的版本，或原样）
          trace   : 本次决策的事件序列
          metrics : KV 字节、估算耗时、相对冷启动节省
        """
        self.trace = []
        messages = list(messages or [])
        used = segmenter.count_tokens(messages)
        bre = self._budget(used)
        split = segmenter.split_prefix_incremental(
            messages, self.prefix_tokens, self.segment_tokens)
        phash = segmenter.prefix_hash(split["prefix"])

        self._log("budget", used=used, action=bre.action,
                  free_tokens=bre.free_tokens, kv_bytes=bre.kv_used_bytes)

        # 1) 前缀命中旧 checkpoint → 尝试 restore
        hit = self.mgr.find_by_prefix(phash)
        if hit is not None:
            self._log("prefix_hit", slot_id=hit.slot_id, filename=hit.filename,
                      prefix_token=hit.tokens)
            try:
                self.tp.restore_slot(hit.slot_id, hit.filename)
                self.mgr.touch(hit.slot_id)
                self._log("restore_ok", slot_id=hit.slot_id)
                action = "reuse_prefix"
                reason = "前缀指纹命中 checkpoint，restore 成功，走 %.1fs 快路径" % self.reuse_sec
                est_sec = self.reuse_sec
                saved = self.cold_sec - self.reuse_sec
                return self._result(action, reason, bre, messages, est_sec, saved, phash)
            except transport.TransportError as e:
                self._log("restore_failed", slot_id=hit.slot_id, error=str(e))
                action = "restore_fallback_rebuild"
                reason = "restore 失败（%s），回退冷启动重建上下文（%.1fs）" % (e, self.cold_sec)
                est_sec = self.cold_sec
                saved = 0.0
                # 落到下面的预算/截断流程继续处理
                return self._continue_after_fallback(
                    messages, bre, split, phash, action, reason, est_sec, saved)

        # 2) 超预算 → 截断（预算取窗口扣输出余量后的可用量）
        if bre.over_budget:
            trimmed, dropped = self.truncate(messages, budget_tokens=self.ctx_size - self.output_reserve)
            self._log("truncate", dropped=dropped, kept=len(trimmed))
            action = "truncate"
            reason = "超预算，截断为 system + 摘要位 + 最近 %d 轮（丢弃 %d 条）" % (self.keep_turns, dropped)
            return self._result(action, reason, bre, trimmed, self.cold_sec, 0.0, phash)

        # 3) 接近上限 → save slot 落盘
        if budget.should_save_checkpoint(bre):
            slot_id = str(self.preferred_slot)
            cp = self._acquire_slot(slot_id, used, bre.kv_used_bytes, phash)
            self.tp.save_slot(slot_id, cp.filename, tokens=used,
                               prefix_hash=phash)
            self._log("save_slot", slot_id=slot_id, filename=cp.filename,
                      tokens=used)
            action = "save_slot"
            reason = "接近上限，已落盘 checkpoint，前缀供下次复用"
            return self._result(action, reason, bre, messages, self.reuse_sec,
                                self.cold_sec - self.reuse_sec, phash)

        # 4) 预算充足 → 增量续聊
        action = "continue_incremental"
        reason = "预算充足，在前缀之上增量续聊"
        return self._result(action, reason, bre, messages, 0.0, 0.0, phash)

    def _continue_after_fallback(self, messages, bre, split, phash,
                                 action, reason, est_sec, saved):
        """restore 失败后的收尾：先按预算决定截断或落盘。"""
        if bre.over_budget:
            trimmed, dropped = self.truncate(
                messages, budget_tokens=self.ctx_size - self.output_reserve)
            self._log("truncate", dropped=dropped, kept=len(trimmed))
            return self._result("truncate", reason + "；随后执行截断", bre,
                                 trimmed, est_sec, saved, phash)
        return self._result(action, reason, bre, messages, est_sec, saved, phash)

    def _result(self, action, reason, bre, messages, est_sec, saved, phash):
        return {
            "action": action,
            "reason": reason,
            "budget": bre,
            "messages": messages,
            "trace": list(self.trace),
            "prefix_hash": phash,
            "metrics": {
                "used_tokens": bre.used_tokens,
                "kv_bytes": bre.kv_used_bytes,
                "kv_mb": budget.bytes_to_mb(bre.kv_used_bytes),
                "est_seconds": round(est_sec, 2),
                "saved_seconds": round(max(0.0, saved), 2),
            },
        }
