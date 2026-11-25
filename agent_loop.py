# -*- coding: utf-8 -*-
"""
DeepBuddy · 统一 agent 循环（架构 P4）
======================================
把 run_task 的核心循环独立为不依赖全局状态、可注入、可观测的 :class:`AgentLoop`：

- 模型统一走 :class:`ProviderRouter`，工具统一走 :class:`ToolRegistry`（自动过安全门）；
- 三种模式 act / plan / ask，专家人格注入，计划分解（propose_plan/check）；
- 每步通过 on_event 回调上报 thought/tool/result/error，可中断（cancel）。

模型与工具全部可注入，测试用 mock，不依赖真实后端。
"""

import json

import ctx_budget  # 同目录：token 预算 + 工具对安全裁剪 + 结果剪枝
import tool_args   # 同目录：参数别名归一 + 类型强转 + 缺参报错

__all__ = ["AgentLoop", "AgentConfig", "extract_json"]

READ_ONLY = {"list_dir", "read_file", "grep", "glob", "web_search",
             "fetch_url", "poll_process", "finish"}


def extract_json(text):
    """从可能含解释/代码块的输出里容错提取第一个 JSON 对象。"""
    if not text:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            return None
    return None


class AgentConfig(object):
    def __init__(self, model, max_steps=15, mode="act",
                 system_prompt="", expert_prompt="", temperature=0.2):
        self.model = model
        self.max_steps = max_steps
        self.mode = mode if mode in ("act", "plan", "ask") else "act"
        self.system_prompt = system_prompt
        self.expert_prompt = expert_prompt
        self.temperature = temperature


class AgentLoop(object):
    def __init__(self, registry, router, config, on_event=None,
                 confirm=None, transport=None):
        self.registry = registry
        self.router = router
        self.cfg = config
        self.on_event = on_event or (lambda kind, **kw: None)
        # 计划确认回调：返回 bool；默认自动批准
        self.confirm = confirm or (lambda summary, steps: True)
        self.transport = transport
        self.plan = None

    def _emit(self, kind, **kw):
        self.on_event(kind, **kw)

    def _system(self):
        return (self.cfg.system_prompt + self.cfg.expert_prompt +
                "\n\n只输出一个 JSON：{\"thought\":\"想法\",\"tool\":\"工具名\",\"args\":{}}，"
                "完成后用 {\"tool\":\"finish\",\"args\":{\"answer\":\"最终答复\"}}。")

    def run(self, user_text, cancel=None):
        cancel = cancel or (lambda: False)
        messages = [{"role": "system", "content": self._system()},
                    {"role": "user", "content": user_text}]
        bad_json = 0
        reps = ctx_budget.RepeatTracker(threshold=2)

        for step in range(1, self.cfg.max_steps + 1):
            if cancel():
                self._emit("cancel", text="已停止")
                return {"status": "cancelled", "answer": ""}

            try:
                resp = self.router.chat(
                    transport=self.transport,
                    messages=ctx_budget.trim_messages(messages, model=self.cfg.model),
                    model=self.cfg.model, temperature=self.cfg.temperature)
            except Exception as e:
                # 原来这里没有 try：router 抛一次异常（429/超时）就整条循环崩掉，
                # 上层只看到 traceback，没有任何可重试路径。
                last = e
                for attempt in range(2):
                    if cancel():
                        self._emit("cancel", text="已停止")
                        return {"status": "cancelled", "answer": ""}
                    try:
                        resp = self.router.chat(
                            transport=self.transport,
                            messages=ctx_budget.trim_messages(messages, model=self.cfg.model),
                            model=self.cfg.model, temperature=self.cfg.temperature)
                        break
                    except Exception as e2:
                        last = e2
                else:
                    self._emit("error", text="模型调用失败：%s" % last)
                    return {"status": "error", "answer": "", "error": str(last)}
            if not isinstance(resp, dict):
                resp = {"content": ""}
            obj = extract_json(resp.get("content"))
            if obj is None:
                bad_json += 1
                if bad_json >= 3:
                    self._emit("error", text="连续 3 次输出非法 JSON，任务中止。")
                    return {"status": "error", "answer": ""}
                messages.append({"role": "user", "content":
                    "格式错误：请严格只输出一个 JSON 对象，不要任何解释。"})
                continue
            bad_json = 0

            tool = str(obj.get("tool") or "")
            args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
            if obj.get("thought"):
                self._emit("thought", text=obj["thought"])

            if tool == "finish":
                answer = str(args.get("answer") or "").strip()
                self._emit("final", text=answer)
                return {"status": "done", "answer": answer}

            result = self._dispatch(tool, args)
            messages.append({"role": "assistant",
                             "content": json.dumps(obj, ensure_ascii=False)})
            note_body, _ = ctx_budget.fit_tool_result(result)
            hint = reps.feed(tool, args)
            if hint:
                note_body += "\n\n" + hint
            messages.append({"role": "user",
                             "content": "【工具 %s 的执行结果】\n%s" % (tool, note_body)})

        self._emit("error", text="达到最大步数 %d，任务中止。" % self.cfg.max_steps)
        return {"status": "error", "answer": ""}

    def _dispatch(self, tool, args):
        """统一出口：无论走正常路径还是被拦下，都保证有且只有一条 result 事件。"""
        result = self._dispatch_impl(tool, args)
        self._emit("result", tool=tool, text=str(result))
        return result

    def _dispatch_impl(self, tool, args):
        # 计划协议
        if tool in ("propose_plan", "plan"):
            return self._handle_plan(tool, args)
        if tool == "check":
            return self._handle_check(args)

        if not self.registry.has(tool):
            self._emit("tool", tool=tool, ok=False)
            return "错误：不存在工具 %r" % tool

        # 参数层：别名归一 + 类型强转 + 缺参/未知参数报错（安全门之前）
        args, arg_err = tool_args.normalize(tool, args)
        if arg_err:
            self._emit("tool", tool=tool, ok=False)
            return arg_err

        # ask 模式：只读白名单
        if self.cfg.mode == "ask" and tool not in READ_ONLY:
            self._emit("tool", tool=tool, ok=False)
            return "咨询模式（ask）只允许只读工具，请改用只读方式或 finish。"

        self._emit("tool", tool=tool, args=args, ok=True)
        try:
            result = self.registry.call(tool, args)
        except Exception as e:
            # 工具自己抛异常不该炸掉整个循环：把它变成一条可读的工具结果，
            # 模型下一步能看到失败原因并自行改路线。
            result = "工具执行异常：%s" % e
        return str(result)

    def _handle_plan(self, tool, args):
        steps = [str(s) for s in (args.get("steps") or [])][:8]
        summary = str(args.get("summary") or "执行计划")
        approved = True
        if self.cfg.mode == "plan" and tool == "propose_plan":
            approved = bool(self.confirm(summary, steps))
            self._emit("plan_propose", summary=summary,
                       steps=steps, approved=approved)
        if approved:
            self.plan = {"steps": steps, "done": [False] * len(steps)}
            return "已建立 %d 步计划，逐步执行并用 check 更新进度。" % len(steps)
        return "计划未获批准，请调整后重新提交。"

    def _handle_check(self, args):
        if not self.plan:
            return "当前没有进行中的计划。"
        idx = args.get("index")
        try:
            i = int(idx) - 1
            if 0 <= i < len(self.plan["steps"]):
                self.plan["done"][i] = True
        except (TypeError, ValueError):
            pass
        done = sum(self.plan["done"])
        return "进度 %d/%d" % (done, len(self.plan["steps"]))
