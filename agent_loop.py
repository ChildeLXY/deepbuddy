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

import itertools
import json

import ctx_budget  # 同目录：token 预算 + 工具对安全裁剪 + 结果剪枝
import tool_args   # 同目录：参数别名归一 + 类型强转 + 缺参报错
import fc_protocol as fc  # 同目录：原生 tools/tool_calls 协议（protocol="native"）

__all__ = ["AgentLoop", "AgentConfig", "extract_json", "LAST_USAGE"]

# 最近一次请求的上下文构成（token）：给「上下文用量」面板用
LAST_USAGE = {}

READ_ONLY = {"list_dir", "read_file", "grep", "glob", "web_search",
             "fetch_url", "poll_process", "finish", "swarm",
             "browser_extract", "browser_tabs",
             "computer_screen", "computer_windows"}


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
    def __init__(self, model, max_steps=0, mode="act",
                 system_prompt="", expert_prompt="", temperature=0.2,
                 protocol="json"):
        self.model = model
        self.max_steps = max_steps
        self.mode = mode if mode in ("act", "plan", "ask") else "act"
        self.system_prompt = system_prompt
        self.expert_prompt = expert_prompt
        self.temperature = temperature
        # json：自造文本协议（老路径）；native：标准 tools/tool_calls（P2 补上）
        self.protocol = protocol if protocol in ("json", "native") else "json"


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
        self.ctxmgr = ctx_budget.ContextManager(self.cfg.model)

    def _emit(self, kind, **kw):
        self.on_event(kind, **kw)

    def _system(self):
        tail = ("\n\n需要工具就调用工具，完成后调用 finish 给出最终答复。"
                if self.cfg.protocol == "native" else
                "\n\n只输出一个 JSON：{\"thought\":\"想法\",\"tool\":\"工具名\",\"args\":{}}，"
                "完成后用 {\"tool\":\"finish\",\"args\":{\"answer\":\"最终答复\"}}。")
        return self.cfg.system_prompt + self.cfg.expert_prompt + tail

    def _chat(self, messages, schema, cancel):
        tools_t = 0
        if schema is not None:
            tools_t = ctx_budget.count_tokens(
                [{"role": "system", "content": json.dumps(schema, ensure_ascii=False)}])
        prepared = self.ctxmgr.prepare(messages, tools_tokens=tools_t)
        try:
            bd = ctx_budget.usage_breakdown(prepared)
            getattr(self, "usage", LAST_USAGE).update(system=bd.get("system", 0),
                              messages=(bd.get("user", 0) + bd.get("assistant", 0)
                                        + bd.get("tool", 0)),
                              tools=tools_t,
                              breakdown=bd,
                              ctx_stats=self.ctxmgr.snapshot())
        except Exception:
            pass
        kw = dict(transport=self.transport,
                  messages=prepared,
                  model=self.cfg.model, temperature=self.cfg.temperature)
        if schema is not None:
            kw["tools"] = schema
        return self.router.chat(**kw)

    def run(self, user_text, cancel=None):
        cancel = cancel or (lambda: False)
        self.ctxmgr = ctx_budget.ContextManager(self.cfg.model)
        native = (self.cfg.protocol == "native")
        mode_key = {"act": "agent", "plan": "plan", "ask": "ask"}.get(self.cfg.mode, "agent")
        schema = getattr(self.cfg, "tool_schema", None) if native else None
        if native and schema is None:
            schema = fc.schema_for(mode_key)
        messages = [{"role": "system", "content": self._system()},
                    {"role": "user", "content": user_text}]
        bad_json = 0
        reps = ctx_budget.RepeatTracker(threshold=2)

        limit = self.cfg.max_steps if self.cfg.max_steps > 0 else 0
        steps = range(1, limit + 1) if limit > 0 else itertools.count(1)
        for step in steps:
            if cancel():
                self._emit("cancel", text="已停止")
                return {"status": "cancelled", "answer": ""}

            try:
                resp = self._chat(messages, schema, cancel)
            except Exception as e:
                # 原来这里没有 try：router 抛一次异常（429/超时）就整条循环崩掉，
                # 上层只看到 traceback，没有任何可重试路径。
                last = e
                for attempt in range(2):
                    if cancel():
                        self._emit("cancel", text="已停止")
                        return {"status": "cancelled", "answer": ""}
                    try:
                        resp = self._chat(messages, schema, cancel)
                        break
                    except Exception as e2:
                        last = e2
                else:
                    self._emit("error", text="模型调用失败：%s" % last)
                    return {"status": "error", "answer": "", "error": str(last)}
            if cancel():
                self._emit("cancel", text="已停止")
                return {"status": "cancelled", "answer": ""}
            if not isinstance(resp, dict):
                resp = {"content": ""}

            if native:
                calls = fc.normalize_calls(resp)
                if calls:
                    bad_json = 0
                    content = resp.get("content") or ""
                    thinking = resp.get("thinking") or ""
                    if content.strip():
                        self._emit("thought", text=content.strip()[:500])
                    messages.append(fc.assistant_turn(content, calls, thinking))
                    fin = None
                    for c in calls:
                        if cancel():
                            self._emit("cancel", text="已停止")
                            return {"status": "cancelled", "answer": ""}
                        name = c["name"]
                        if name == "finish":
                            fin = str((c["args"] or {}).get("answer") or "").strip()
                            self._emit("tool", tool="finish", args="收尾", ok=True)
                            self._emit("result", tool="finish", text="正在核验结果")
                            messages.append(fc.tool_turn(c["id"], "finish", "正在核验结果"))
                            continue
                        if c.get("parse_error"):
                            result = "【参数错误】%s %s" % (name, c["parse_error"])
                            self._emit("tool", tool=name, ok=False)
                            self._emit("result", tool=name, text=result)
                        else:
                            result = self._dispatch(name, c["args"])
                        body, _ = ctx_budget.fit_tool_result(str(result))
                        hint = reps.feed(name, c["args"] if isinstance(c["args"], dict) else {})
                        if hint:
                            body += "\n\n" + hint
                        messages.append(fc.tool_turn(c["id"], name, body))
                    if fin is not None:
                        self._emit("final", text=fin)
                        return {"status": "done", "answer": fin}
                    continue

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

        if limit > 0:
            self._emit("error", text="达到最大步数 %d，任务中止。" % limit)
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
