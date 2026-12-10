# -*- coding: utf-8 -*-
"""
budget —— host 侧 token / KV 内存预算模型（纯函数）
====================================================

背景：Ternary-Bonsai-2.5-27B（qwen35 混合架构：64 层中 16 层全注意力，
48 层 Mamba 式 SSM，SSM 状态恒定）。本机 -ctk q4_0 -ctv q4_0，实测
KV 约 36KB/token；262K 全量 KV ≈ 9.4GB，进程 Private 19.6GB，深水区
tg 降到 4.3 tok/s。瓶颈是 KV 内存与长上下文速度。

本模块只做「算账」：给定上下文窗口、KV 字节/token、可用内存上限、当前
已用 token，回答：
  - 还能吃多少 token（窗口余量 / 内存余量取小）
  - 当前处于 ok / near_limit / over_budget 哪一档
  - 是否该落盘 checkpoint、是否该重启上下文

纯函数：不读文件、不联网、不依赖 GUI，方便单测与复用。
"""

from dataclasses import dataclass

# 实测：q4_0 k/v 量化下约 36KB/token（262K 全量 KV ≈ 9.4GB）
DEFAULT_KV_BYTES_PER_TOKEN = 36 * 1024

# 留给出力与安全余量的比例：宁可早裁，也不能低估后撞窗口
SAFETY_RATIO = 0.90

# 接近上限的比例：超过该比例就该落盘 checkpoint，避免深水区掉速
NEAR_LIMIT_RATIO = 0.80

# 留给模型输出的 token（不参与 KV 预算）
DEFAULT_OUTPUT_RESERVE = 4096


def kv_bytes(tokens, kv_per_token=DEFAULT_KV_BYTES_PER_TOKEN):
    """估算 N 个 token 占用的 KV 字节数。"""
    return int(tokens) * int(kv_per_token)


def bytes_to_mb(n):
    return n / (1024 * 1024)


@dataclass
class BudgetResult:
    """一次预算评估的完整结论。字段全部为纯数值 + 档位标签。"""

    ctx_size: int
    kv_per_token: int
    mem_limit_bytes: int
    used_tokens: int
    free_ctx_tokens: int          # 窗口还能吃多少（已扣输出余量）
    free_mem_tokens: int          # 内存还能吃多少
    free_tokens: int              # 两者取小
    kv_used_bytes: int
    kv_pressure: float            # 0~1，已用 KV / 内存上限
    action: str                   # ok / near_limit / over_budget
    reason: str

    @property
    def over_budget(self):
        return self.action == "over_budget"

    @property
    def near_limit(self):
        return self.action == "near_limit"

    def describe(self):
        return ("used=%d tokens, KV=%.1fMB, free=%d tokens, action=%s (%s)"
                % (self.used_tokens, bytes_to_mb(self.kv_used_bytes),
                   self.free_tokens, self.action, self.reason))


def evaluate(ctx_size, mem_limit_bytes, used_tokens,
             kv_per_token=DEFAULT_KV_BYTES_PER_TOKEN,
             output_reserve=DEFAULT_OUTPUT_RESERVE,
             safety_ratio=SAFETY_RATIO):
    """评估当前用量，返回 BudgetResult。

    参数：
      ctx_size        : 上下文窗口（token），如 131072 / 262144
      mem_limit_bytes : 可用内存/显存上限（字节），KV 不得超过它
      used_tokens     : 当前已用 token（含前缀 + 增量段）
      kv_per_token    : 每 token 的 KV 字节，默认 36KB
      output_reserve  : 留给输出的 token，不计入 KV 预算
      safety_ratio    : 安全比例，限额乘以该比例后才是真正可用量

    边界约定：用量「刚好等于」可用上限时不算超预算（action=ok），
    只有严格大于才算 over_budget。
    """
    ctx_size = int(ctx_size)
    mem_limit_bytes = int(mem_limit_bytes)
    used_tokens = int(used_tokens)
    kv_per_token = int(kv_per_token)

    usable_ctx = max(0, int((ctx_size - output_reserve) * safety_ratio))
    usable_mem = int(mem_limit_bytes * safety_ratio // kv_per_token)
    free_ctx = max(0, usable_ctx - used_tokens)
    free_mem = max(0, usable_mem - used_tokens)
    free_tokens = min(free_ctx, free_mem)

    kv_used = kv_bytes(used_tokens, kv_per_token)
    pressure = (kv_used / mem_limit_bytes) if mem_limit_bytes > 0 else 1.0

    if used_tokens > usable_ctx or used_tokens > usable_mem:
        action = "over_budget"
        if used_tokens > usable_ctx:
            reason = "超出上下文窗口可用量（%d > %d）" % (used_tokens, usable_ctx)
        else:
            reason = "超出内存可用量（%d > %d token 当量）" % (used_tokens, usable_mem)
    elif used_tokens >= int(min(usable_ctx, usable_mem) * NEAR_LIMIT_RATIO):
        action = "near_limit"
        reason = "用量达到上限 %.0f%%，建议落盘 checkpoint" % (NEAR_LIMIT_RATIO * 100)
    else:
        action = "ok"
        reason = "预算充足"

    return BudgetResult(
        ctx_size=ctx_size, kv_per_token=kv_per_token,
        mem_limit_bytes=mem_limit_bytes, used_tokens=used_tokens,
        free_ctx_tokens=free_ctx, free_mem_tokens=free_mem,
        free_tokens=free_tokens, kv_used_bytes=kv_used,
        kv_pressure=pressure, action=action, reason=reason,
    )


def should_save_checkpoint(result):
    """接近上限时：先把当前上下文落盘，避免深水区掉速 / 被迫全量重建。"""
    return result.near_limit or result.over_budget


def should_restart_context(result):
    """超预算且本地无法截断回收时：重启上下文（从 checkpoint 恢复前缀）。"""
    return result.over_budget
