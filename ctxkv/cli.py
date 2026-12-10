# -*- coding: utf-8 -*-
"""
cli —— dry-run 决策轨迹演示
===========================

用法（默认离线 dry-run，不发任何真实请求）：

    python -m ctxkv.cli --dry-run --tokens 12000,28000,46000,70000,96000

输入一段会话长度序列（每步累计 token 数），逐步跑调度器决策，打印：
  - 每步预算档位、剩余 token、KV 占用（MB）
  - 决策动作（复用前缀 / 增量续聊 / 落盘 / 截断 / 回退重建）
  - 预估耗时与相对冷启动的时间收益（4.7s 复用 vs 6.6s 冷重建，可参数化）

真实 server 对接默认不执行；只有显式 `--live --host ... --port ...` 且端口
通过白名单闸门后才会换 HttpTransport（见 README 第 6 节）。
"""

import argparse
import sys

from . import budget, checkpoint, engine, segmenter, transport


def make_messages(target_tokens, system_text="你是 DeepBuddy，Bonsai 本地助手。"):
    """构造估算 token 数 ≈ target_tokens 的会话（仅用于 dry-run 演示）。"""
    msgs = [{"role": "system", "content": system_text}]
    rest = max(0, target_tokens - segmenter.msg_tokens(msgs[0]))
    # 中文约 1.05 字符/token，每条消息固定 6 token 开销
    pair_tokens = 400
    i = 0
    while rest > 0:
        body = "任务步骤 %d，" % i + "甲" * int(min(rest, pair_tokens) * 1.05)
        msgs.append({"role": "user", "content": body})
        msgs.append({"role": "assistant", "content": "已完成步骤 %d。" % i})
        rest -= pair_tokens
        i += 1
    return msgs


def parse_tokens(text):
    out = []
    for part in str(text or "").split(","):
        part = part.strip()
        if part:
            out.append(int(part))
    return out or [12000, 28000, 46000, 70000, 96000]


def build_parser():
    p = argparse.ArgumentParser(description="ctxkv dry-run 决策轨迹演示")
    p.add_argument("--tokens", default="12000,28000,46000,70000,96000",
                   help="逗号分隔的各步累计 token 数")
    p.add_argument("--ctx-size", type=int, default=262144, help="上下文窗口")
    p.add_argument("--mem-mb", type=float, default=12288,
                   help="KV 内存上限（MB）")
    p.add_argument("--kv-kb", type=float, default=36, help="每 token KV（KB）")
    p.add_argument("--prefix-tokens", type=int, default=28000, help="前缀预算")
    p.add_argument("--reuse-sec", type=float, default=4.7, help="前缀复用耗时 s")
    p.add_argument("--cold-sec", type=float, default=6.6, help="冷重建耗时 s")
    p.add_argument("--keep-turns", type=int, default=6, help="截断保留轮数")
    p.add_argument("--dry-run", action="store_true", default=True,
                   help="离线 dry-run（默认）")
    p.add_argument("--live", action="store_true",
                   help="允许真实 transport（仍受端口闸门约束）")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--allow-ports", default="", help="逗号分隔端口白名单")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    kv_per_token = int(args.kv_kb * 1024)
    mem_limit = int(args.mem_mb * 1024 * 1024)
    seq = parse_tokens(args.tokens)

    allow = [int(x) for x in args.allow_ports.split(",") if x.strip()]

    if args.live and args.port is not None:
        tp = transport.HttpTransport(host=args.host, port=args.port,
                                     enabled=False, dry_run=True,
                                     allow_ports=allow)
        # 显式启用才真正联网；这里默认仍保持 dry_run，仅演示闸门不报错
        print("[cli] live 模式已声明，但未显式 enable；本次仍按 dry-run 执行。")
    else:
        tp = transport.FakeTransport()

    mgr = checkpoint.CheckpointManager(max_disk_bytes=0, max_age_sec=0)
    eng = engine.ContextEngine(
        tp, ctx_size=args.ctx_size, mem_limit_bytes=mem_limit,
        kv_per_token=kv_per_token, prefix_tokens=args.prefix_tokens,
        keep_turns=args.keep_turns, checkpoint_manager=mgr,
        reuse_sec=args.reuse_sec, cold_sec=args.cold_sec)

    print("=" * 72)
    print("ctxkv dry-run 决策轨迹")
    print("ctx_size=%d  mem_limit=%.0fMB  KV=%.1fKB/token  "
          "reuse=%.1fs  cold=%.1fs"
          % (args.ctx_size, args.mem_mb, args.kv_kb, args.reuse_sec, args.cold_sec))
    print("=" * 72)

    total_saved = 0.0
    total_kv_peak = 0
    for step, n in enumerate(seq, 1):
        msgs = make_messages(n)
        res = eng.handle(msgs)
        b = res["budget"]
        m = res["metrics"]
        total_saved += m["saved_seconds"]
        total_kv_peak = max(total_kv_peak, m["kv_bytes"])
        print("\n[step %d] 目标 token ≈ %d" % (step, n))
        print("  估算 token : %d" % b.used_tokens)
        print("  KV 占用    : %.1f MB（%d 字节）" % (m["kv_mb"], m["kv_bytes"]))
        print("  剩余 token : %d（窗口余 %d / 内存余 %d）"
              % (b.free_tokens, b.free_ctx_tokens, b.free_mem_tokens))
        print("  决策动作   : %s" % res["action"])
        print("  说明       : %s" % res["reason"])
        print("  预估耗时   : %.2fs   相对冷启动节省: %.2fs"
              % (m["est_seconds"], m["saved_seconds"]))
        for ev in res["trace"]:
            print("    - trace: %s" % ev)

    print("\n" + "=" * 72)
    print("汇总：步数 %d，KV 峰值 %.1f MB，累计节省 %.2fs（冷启动 %.1fs/次）"
          % (len(seq), budget.bytes_to_mb(total_kv_peak), total_saved,
             args.cold_sec))
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
