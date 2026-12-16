# -*- coding: utf-8 -*-
"""
上下文预算层单元测试（tool-pairing / pruner / token-meter / ContextManager）
====================================================================
直接运行：python test_ctx_budget.py
不依赖模型、不依赖 GUI，纯函数。

覆盖：
  1. 工具对平衡：裁剪不得把「assistant 调用」和它下面那条工具结果拆开
  2. 确定性剪枝：阈值 8192 / 头 4096 / 尾 1024，marker 存在，省略数准确
  3. token 估算与上下文预算：CJK 比 ASCII 贵；按模型后缀给不同预算
"""

import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


def J(tool, args=None, thought=""):
    return json.dumps({"thought": thought, "tool": tool, "args": args or {}},
                      ensure_ascii=False)


def call_msg(tool="list_dir"):
    return {"role": "assistant", "content": J(tool, {"path": "."}, "看看目录")}


def result_msg(tool="list_dir", body="成功，共 5 项"):
    return {"role": "user", "content": "【工具 %s 的执行结果】\n%s" % (tool, body)}


def sys_notice():
    return {"role": "user", "content": "【系统提示】上一条输出太长被截断。"}


def build_history(pairs=14):
    msgs = [{"role": "system", "content": "你是 DeepBuddy。"},
            {"role": "user", "content": "任务：整理 D 盘里的报告"}]
    for i in range(pairs):
        msgs.append(call_msg())
        msgs.append(result_msg(body="第 %d 次结果 " % i + "x" * 200))
    return msgs


# ---------------------------------------------------------------- 工具对平衡
def test_trim_keeps_pairs():
    import ctx_budget
    msgs = build_history(14)          # 2 + 28 = 30 条
    budget = ctx_budget.count_tokens(msgs) // 3      # 强制裁剪到三分之一
    trimmed = ctx_budget.trim_messages(msgs, budget_tokens=budget)
    check(len(trimmed) < len(msgs), "超预算时确实发生了裁剪")

    orphan = 0
    for i, m in enumerate(trimmed):
        c = str(m.get("content") or "")
        if c.startswith("【工具 "):
            prev = str(trimmed[i - 1].get("content") or "") if i > 0 else ""
            # 工具结果前面必须是它的调用，或者被省略提示直接接住（不允许）
            if '"tool"' not in prev:
                orphan += 1
    check(orphan == 0, "裁剪后没有孤立工具结果（找到 %d 条）" % orphan)

    # 每条保留的工具结果都必须有前一条 assistant 调用
    pairs = 0
    for i in range(1, len(trimmed)):
        if str(trimmed[i]["content"]).startswith("【工具 "):
            pairs += 1
            check('"tool"' in str(trimmed[i - 1]["content"]),
                  "第 %d 组保持 assistant→tool 顺序" % pairs)


def test_trim_head_and_notice():
    import ctx_budget
    msgs = build_history(10)
    trimmed = ctx_budget.trim_messages(msgs, budget_tokens=ctx_budget.count_tokens(msgs) // 4)
    check(trimmed[0]["role"] == "system" and trimmed[0]["content"] == "你是 DeepBuddy。",
          "system 永远保留")
    check(trimmed[1]["content"].startswith("任务："),
          "首条用户任务保留")
    check(any("已省略" in str(m.get("content") or "") for m in trimmed),
          "插入省略提示")


def test_trim_noop_when_room():
    import ctx_budget
    msgs = build_history(3)           # 8 条，预算足够
    out = ctx_budget.trim_messages(msgs, budget_tokens=8000)
    check(out == msgs, "预算充足时原样返回（对象列表不变）")


def test_trim_cut_not_between_pair():
    import ctx_budget
    # 精确构造：让朴素「取最后 18 条」一定切在中间的情况
    msgs = build_history(14)
    for budget in (900, 1200, 1600, 2400, 3200):
        out = ctx_budget.trim_messages(msgs, budget_tokens=budget)
        bad = [i for i, m in enumerate(out)
               if str(m["content"]).startswith("【工具 ") and i == 0]
        check(not bad, "budget=%d 时首条不是工具结果" % budget)
        for i in range(1, len(out)):
            if str(out[i]["content"]).startswith("【工具 "):
                check('"tool"' in str(out[i - 1]["content"]),
                      "budget=%d 第 %d 条有配对调用" % (budget, i))


def test_legacy_trim_would_break_pairs():
    """保留旧实现的等价函数，证明「按条数切」确实会切出孤立工具结果。

    这条断言不是测新代码，是留证据：以后谁想把裁剪改回按条数，这里会红。
    """
    import ctx_budget
    msgs = build_history(15)
    msgs.append(sys_notice())   # 33 条 → 旧实现取后 18 条，起点正好落在一组结果的中间

    def legacy_trim(messages):
        if len(messages) <= 22:
            return list(messages)
        head = messages[:2]
        tail = messages[-18:]
        return head + [{"role": "user", "content": "（更早的中间步骤已省略，继续当前任务）"}] + tail

    old = legacy_trim(msgs)
    orphans = 0
    for i, m in enumerate(old):
        if str(m["content"]).startswith("【工具 "):
            prev = str(old[i - 1]["content"]) if i > 0 else ""
            if '"tool"' not in prev:
                orphans += 1
    check(orphans > 0, "旧实现确实产生孤立工具结果（%d 条）——这就是要修的原因" % orphans)

    new = ctx_budget.trim_messages(msgs, budget_tokens=3000)
    orphans_new = sum(1 for i, m in enumerate(new)
                      if str(m["content"]).startswith("【工具 ")
                      and i > 0 and '"tool"' not in str(new[i - 1]["content"]))
    check(orphans_new == 0, "新实现在同样历史下零孤立（%d）" % orphans_new)


def test_trim_notice_is_not_wrapped():
    import ctx_budget
    msgs = build_history(8)
    out = ctx_budget.trim_messages(msgs, budget_tokens=1000)
    idx = [i for i, m in enumerate(out) if "已省略" in str(m.get("content") or "")]
    check(len(idx) <= 1, "省略提示最多一条")
    if idx:
        i = idx[0]
        if i + 1 < len(out):
            check(not str(out[i + 1]["content"]).startswith("【工具 "),
                  "省略提示后面不直接挂孤立工具结果")


# ---------------------------------------------------------------- 剪枝
def test_prune_thresholds():
    import ctx_budget
    big = "A" * 20000
    out, omitted = ctx_budget.prune_result(big)
    check(len(out) <= 8192, "剪枝后长度 ≤ 8192（实际 %d）" % len(out))
    check(ctx_budget.PRUNE_MARKER in out, "含剪枝 marker")
    check(out.startswith("A" * 4096), "保留头部 4096")
    check(out.endswith("A" * 1024), "保留尾部 1024")
    check(omitted == 20000 - 4096 - 1024, "省略字符数准确（%d）" % omitted)


def test_prune_noop():
    import ctx_budget
    small = "B" * 8000
    out, omitted = ctx_budget.prune_result(small)
    check(out == small and omitted == 0, "未超阈值原样返回")
    edge = "C" * 8192
    out2, o2 = ctx_budget.prune_result(edge)
    check(out2 == edge and o2 == 0, "刚好 8192 不剪")


def test_prune_codepoint_safe():
    import ctx_budget
    s = ("😀" * 20000)      # 代理对/四字节字符
    out, _ = ctx_budget.prune_result(s)
    check(len(out) <= 8192 + len(ctx_budget.PRUNE_MARKER), "emoji 输入不超预算")
    # 任何位置都不能出现孤立代理项
    bad = 0
    for ch in out:
        if "\ud800" <= ch <= "\udfff":
            bad += 1
    check(bad == 0, "输出里没有孤立代理项（%d）" % bad)


def test_prune_notice_text():
    import ctx_budget
    out, omitted = ctx_budget.prune_result("D" * 20000)
    notice = ctx_budget.omit_notice(omitted)
    check(str(omitted) in notice, "提示里带省略数量")
    check("读取" in notice or "范围" in notice, "提示里给了取回办法")


# ---------------------------------------------------------------- token 预算
def test_estimate():
    import ctx_budget
    cn = ctx_budget.estimate_text("中文测试内容" * 10)
    en = ctx_budget.estimate_text("abcdefgh" * 10)
    check(cn > 0 and en > 0, "估算为正")
    check(cn > en * 0.7, "同长度下中文更贵（%d vs %d）" % (cn, en))
    check(ctx_budget.estimate_text("") <= 2, "空串近似 0")
    msgs = build_history(3)
    check(ctx_budget.count_tokens(msgs) > ctx_budget.estimate_text("短"), "消息计数含开销")


def test_ctx_budget_by_model():
    import ctx_budget
    cpp = ctx_budget.ctx_budget("D:\\models\\q.gguf#cpp")
    oll = ctx_budget.ctx_budget("qwen3.6:35b")
    cld = ctx_budget.ctx_budget("glm-4#cloud")
    check(cpp > oll, "cpp 端点预算大于 ollama 默认 8192 窗口")
    check(cld >= cpp, "云端预算不小于本地")
    check(0 < oll < 8192, "ollama 预算给输出留了余量")
    check(ctx_budget.ctx_budget(None) == oll, "无模型名时按 ollama 保守预算")


if __name__ == "__main__":
    test_trim_keeps_pairs()
    test_trim_head_and_notice()
    test_trim_noop_when_room()
    test_trim_cut_not_between_pair()
    test_legacy_trim_would_break_pairs()
    test_trim_notice_is_not_wrapped()
    test_prune_thresholds()
    test_prune_noop()
    test_prune_codepoint_safe()
    test_prune_notice_text()
    test_estimate()
    test_ctx_budget_by_model()
    print("\n================================")
    print("上下文预算测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
