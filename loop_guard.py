# -*- coding: utf-8 -*-
"""loop_guard.py —— Agent 循环监控与终止逻辑
=================================================
解决两类问题：
  1. 死循环：模型反复执行同一个动作、或反复拿到同一个结果、或反复撞同一个错误，
     没有终止条件，任务一直空转。
  2. 没有预算：任务跑到天荒地老，用户不知道还要多久、也没法收尾。

策略分三档，逐级升级：
  ok    放行
  warn  放行，但在工具结果里追加纠偏提示（换方法/别重复读）
  block 不执行，直接回一条「已被循环监控拦截」，并要求换方法或 finish
  stop  终止任务，回填剩余 tool_calls（保证历史合法），报出原因和已完成的进度

阈值保守可调：重复 3 次提醒、5 次拦截、7 次终止；同结果连续 4 次提醒、8 次终止；
同错误 3 次提醒、6 次终止。正常任务几乎碰不到。
"""

import hashlib
import json
import re

WARN_REPEAT = 3
BLOCK_REPEAT = 5
STOP_REPEAT = 7
SAME_RESULT_WARN = 4
SAME_RESULT_STOP = 8
ERR_WARN = 3
ERR_STOP = 6

WRITE_TOOLS = {"write_file", "append_file", "edit_file", "bulk_replace",
               "write_docx", "append_docx", "write_pptx", "make_video"}
_ERROR_RE = re.compile(r"^(错误|执行失败|失败|工具执行异常|已被安全策略拦截|"
                       r"【参数错误】|打开浏览器失败|浏览器点击失败|浏览器操作失败)")


def _digest(text, limit=400):
    t = str(text or "")[:limit]
    return hashlib.sha1(t.encode("utf-8", "replace")).hexdigest()[:16]


def _canon(args):
    try:
        return json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)[:1200]
    except Exception:
        return str(args)[:1200]


class LoopGuard(object):
    def __init__(self, max_steps=0, soft_ratio=0.75, long_mode=False):
        self.max_steps = int(max_steps or 0)
        self.soft_at = int(self.max_steps * soft_ratio) if self.max_steps > 0 else 0
        self.long_mode = bool(long_mode)
        # 长任务会合法地反复跑测试/轮询构建；阈值放宽，靠时间和“无产出”兜底。
        self.warn_repeat = 10 if self.long_mode else WARN_REPEAT
        self.block_repeat = 20 if self.long_mode else BLOCK_REPEAT
        self.stop_repeat = 40 if self.long_mode else STOP_REPEAT
        self.same_warn = 8 if self.long_mode else SAME_RESULT_WARN
        self.same_stop = 20 if self.long_mode else SAME_RESULT_STOP
        self.err_warn = 6 if self.long_mode else ERR_WARN
        self.err_stop = 12 if self.long_mode else ERR_STOP
        self.repeats = {}          # key -> count
        self.same_sig = None
        self.same_count = 0
        self.err_sig = None
        self.err_count = 0
        self.done_steps = 0
        self.blocked_once = False
        self.soft_noticed = False
        self.last_tool = ""

    # ------------------------------------------------------------ 预算
    def budget_note(self, step):
        """软预算提醒：只发一次，逼模型开始收尾而不是继续探索。"""
        if not self.soft_at or self.soft_noticed or step < self.soft_at:
            return ""
        self.soft_noticed = True
        return ("【预算提醒】已用 %d/%d 步，进入收尾阶段。先保证核心产物完整可用，"
                "再调用 finish 说明做完了什么、还剩什么没做。不要再开新方向、"
                "不要重复读已经读过的文件。" % (step, self.max_steps))

    # ------------------------------------------------------------ 执行前
    def before(self, tool, args):
        """返回 (verdict, message)。verdict: ok/warn/block/stop"""
        key = tool + "|" + _canon(args)
        n = self.repeats.get(key, 0) + 1
        self.repeats[key] = n
        self.done_steps += 1
        self.last_tool = tool
        if n >= self.stop_repeat:
            return "stop", ("同一个动作（%s，参数完全相同）已经执行了 %d 次，"
                            "判定为死循环，任务已自动终止。" % (tool, n))
        if n >= self.block_repeat:
            return "block", ("【循环监控】这个动作（%s）已经重复 %d 次且参数一模一样，"
                            "结果不会变。不要再发它：换一种做法，或者直接 finish "
                            "把当前进度和卡点说清楚。" % (tool, n))
        if n == self.warn_repeat:
            return "warn", ("【循环监控】这个动作已经重复 %d 次，请确认是不是在原地打转；"
                            "如果结果没变化，换方法或收尾。" % n)
        return "ok", ""

    def peek(self, tool, args):
        key = tool + "|" + _canon(args)
        return self.repeats.get(key, 0) + 1

    # ------------------------------------------------------------ 执行后
    def after(self, tool, args, result):
        """返回 (verdict, note)。note 会拼进工具结果一起回灌给模型。"""
        text = str(result or "")
        notes = []
        if tool in WRITE_TOOLS and not text.startswith(("错误", "执行失败", "失败")):
            # 真的改了文件，算有效进展：清空「原地打转」计数
            self.same_sig, self.same_count = None, 0
            self.err_sig, self.err_count = None, 0
            self.repeats.clear()   # 有产出就不算打转，允许后续再读同一文件
        sig = _digest(text)
        if sig == self.same_sig and tool not in WRITE_TOOLS:
            self.same_count += 1
        else:
            self.same_sig, self.same_count = sig, 1
        if self.same_count >= self.same_stop:
            return "stop", ("连续 %d 次拿到完全一样的工具结果，任务已自动终止。"
                            % self.same_count)
        if self.same_count >= self.same_warn:
            notes.append("【循环监控】这已经是第 %d 次拿到一模一样的返回，说明这条路走不通，"
                         "别再重复；换方法或 finish 说明卡点。" % self.same_count)

        if _ERROR_RE.match(text):
            esig = tool + "|" + text[:120]
            if esig == self.err_sig:
                self.err_count += 1
            else:
                self.err_sig, self.err_count = esig, 1
            if self.err_count >= self.err_stop:
                return "stop", ("同一个错误连续出现 %d 次，任务已自动终止，避免继续空转。"
                                % self.err_count)
            if self.err_count >= self.err_warn:
                notes.append("【循环监控】同一个错误已经出现 %d 次，说明当前做法不对，"
                             "停下来换方案，不要原样重试。" % self.err_count)
        else:
            self.err_sig, self.err_count = None, 0

        if notes:
            return "warn", "\n\n".join(notes)
        return "ok", ""

    def hot(self):
        """是否已经处在「疑似打转」状态：此时关闭并发/批量，逐条盯。"""
        if self.same_count >= self.same_warn - 1 or self.err_count >= self.err_warn - 1:
            return True
        return any(v >= self.warn_repeat - 1 for v in self.repeats.values())

    def summary(self):
        return "共执行 %d 个动作，%d 个不同动作" % (self.done_steps, len(self.repeats))