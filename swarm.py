# -*- coding: utf-8 -*-
"""swarm.py —— 蜂群 v4：规划 / DAG 波次 / 质量审计 / 综合裁决
================================================================
在 v3 并发子 Agent 基础上补齐完整自研编排闭环：

    主 Agent
      └─ swarm（一次工具调用）
           ├─ 规划器（roles 未提供时自动拆解，带依赖关系 depends_on）
           ├─ 波次 1：无依赖的子 Agent 并行执行
           ├─ 波次 2：依赖上游结果的子 Agent，拿到上游摘要后继续
           ├─ 质量审计 Agent（只读核对文件/证据，找出冲突与未验证项）
           └─ 汇总裁决（综合结果 + 审计意见，Markdown 输出）

边界：
- 每个子 Agent 独立消息历史，避免互相带偏；只把上游依赖结果交接给下游。
- 工具结果单条截断 3000 字符，防止一个子 Agent 把上下文吃满。
- 写入同一路径时通过外部 path lock 串行，避免并发覆盖。
- 全程通过 event_fn 推送细粒度事件，前端蜂群面板与执行图谱可逐层展开。
"""
import concurrent.futures
import json
import re
import time

import fc_protocol as fc

MAX_WORKERS = 6
MAX_TOOL_CALLS = 10          # work 子 Agent 的工具调用上限
MAX_ADVISOR_CALLS = 6        # advice 子 Agent 的只读调用上限
MAX_AUDITOR_CALLS = 4        # 质量审计 Agent 的只读核对上限
MAX_CONTEXT = 6000
TOOL_RESULT_CAP = 3000

READ_TOOLS = ("list_dir", "read_file", "grep", "glob")
WRITE_TOOLS = ("write_file", "append_file", "edit_file", "apply_patch")
EXEC_TOOLS = ("run_python", "run_shell")
ADVISOR_TOOLS = READ_TOOLS
WORKER_TOOLS = READ_TOOLS + WRITE_TOOLS + EXEC_TOOLS
# 兼容旧引用：现在的蜂群整套工具都允许（按 mode 再做只读/工作分流）
ALLOWED_TOOLS = WORKER_TOOLS

_WRITE_PATH_ARG = {
    "write_file": "path",
    "append_file": "path",
    "edit_file": "path",
    "apply_patch": "patch",
}

SYS_ADVISOR = ("你是 DeepBuddy 蜂群中的一名独立参谋「%s」。\n"
               "总目标：%s\n"
               "你的职责：%s\n"
               "工作区根目录：%s\n\n"
               "你可以用这些只读工具自己查资料：list_dir / read_file / grep / glob，"
               "最多调用 %d 次。先查关键文件再下结论；不要读与任务无关的大文件；"
               "不要写文件、不要执行命令、不要假装已经改过任何东西。\n\n"
               "已知上下文（可能不完整，可自行补充）：\n%s\n\n"
               "输出要求：\n"
               "1. 结论必须基于你真正读到的内容；缺关键信息就说缺什么，不要编。\n"
               "2. 300–500 字，分点；最后单独一行「置信度：高/中/低」。\n"
               "3. 查够了就直接给结论，不要再调用工具。")

SYS_WORKER = ("你是 DeepBuddy 蜂群中的一名并发子 Agent「%s」。\n"
              "总目标：%s\n"
              "你的子任务：%s\n"
              "工作区根目录：%s\n\n"
              "你拥有独立上下文，可以直接使用工具把子任务做完：\n"
              "- 查资料：list_dir / read_file / grep / glob\n"
              "- 写文件：write_file / append_file / edit_file / apply_patch\n"
              "- 运行验证：run_python / run_shell（静默执行，不能弹窗）\n"
              "最多 %d 次工具调用。\n\n"
              "自主执行纪律：\n"
              "1. 先快速侦察（读关键文件/目录），再动手，最后自检；能并行读取时一次多取几处。\n"
              "2. 如果上游子任务结果已给出，直接衔接，不要重复它已经做过的工作。\n"
              "3. 你和其他子 Agent 同时工作；只改你负责的文件/目录，不要覆盖别人正在写的文件。\n"
              "4. 不要启动可见窗口、浏览器、桌面程序；不要用 explorer / start；"
              "不要调用 swarm 递归派生子 Agent。\n"
              "5. 工具失败先诊断原因再换方案，不要原样重试；能落盘就落盘，能验证就运行验证。\n"
              "6. 遇到无法完成的前置条件，明确写出来，不要假装已经完成。\n\n"
              "已知上下文（可能不完整，可自行补充）：\n%s\n\n"
              "输出要求（400–700 字，分点）：\n"
              "1. 完成内容\n"
              "2. 改动文件（逐个列路径）\n"
              "3. 验证结果（真实运行了什么、结果如何）\n"
              "4. 遗留问题/风险\n"
              "最后单独一行「置信度：高/中/低」。")

SYS_AUDITOR = ("你是 DeepBuddy 蜂群的质量审计 Agent「%s」。\n"
               "总目标：%s\n"
               "审计重点：%s\n"
               "工作区根目录：%s\n\n"
               "你是只读审计员，可以用 list_dir / read_file / grep / glob 核对真实文件，"
               "最多调用 %d 次。不要修改文件、不要执行命令、不要编造。\n"
               "只检查关键证据：子 Agent 声称改动的文件是否真的存在/包含对应内容，"
               "验证结果是否可信，是否有互相矛盾的结论。\n\n"
               "已知信息（含子 Agent 结果）：\n%s\n\n"
               "输出要求（300–500 字，分点）：\n"
               "1. 核对结论：哪些有证据、哪些只是声称\n"
               "2. 冲突与遗漏：子任务之间的矛盾或风险\n"
               "3. 采信建议与下一步\n"
               "最后单独一行「置信度：高/中/低」。")

PLAN_PROMPT = ("你是 DeepBuddy 蜂群的规划器（Planner）。把用户目标拆成 2–%d 个互补的子 Agent，"
               "先规划再并发执行：\n"
               "- 每个子任务职责单一、边界清楚、可独立验证；\n"
               "- 能并行的任务 depends_on 留空；必须等上游结果的任务用 depends_on 填上游子 Agent 名字；\n"
               "- 至少包含一个执行/落地角色；涉及改动时尽量包含验证角色；\n"
               "- icon 只能从 code/search/review/risk/write/data/plan/general 里选。\n\n"
               "只输出一个 JSON 数组，不要解释、不要代码块。格式：\n"
               '[{"name":"执行","focus":"具体要做什么、产出什么","icon":"code",'
               '"mode":"work","depends_on":[]},'
               '{"name":"验证","focus":"独立检查什么并运行验证","icon":"review",'
               '"mode":"work","depends_on":["执行"]}]\n\n'
               "总目标：%s\n"
               "模式：%s\n"
               "已知上下文（可能不完整）：\n%s")


def _guess_icon(name, focus):
    text = (str(name or "") + " " + str(focus or "")).lower()
    if any(k in text for k in ("反方", "评审", "挑毛病", "审查", "核对", "验证", "review", "审计")):
        return "review"
    if any(k in text for k in ("代码", "开发", "实现", "脚本", "程序", "python", "前端",
                               "后端", "测试", "修复", "重构", "code", "dev")):
        return "code"
    if any(k in text for k in ("调研", "搜索", "查找", "资料", "检索", "研究", "search")):
        return "search"
    if any(k in text for k in ("风险", "安全", "成本", "合规", "risk")):
        return "risk"
    if any(k in text for k in ("写作", "文档", "文案", "报告", "文章", "write")):
        return "write"
    if any(k in text for k in ("数据", "统计", "表格", "图表", "data")):
        return "data"
    if any(k in text for k in ("方案", "规划", "计划", "设计", "架构", "plan")):
        return "plan"
    return "general"


def _norm_roles(roles):
    out = []
    for i, r in enumerate(roles or []):
        if isinstance(r, str):
            name, focus, mode = r.strip(), r.strip(), ""
            raw_deps = []
        elif isinstance(r, dict):
            name = str(r.get("name") or r.get("role") or ("子Agent%d" % (i + 1))).strip()
            focus = str(r.get("focus") or r.get("task") or r.get("goal") or name).strip()
            mode = str(r.get("mode") or "").strip().lower()
            raw_deps = r.get("depends_on") or r.get("deps") or r.get("after") or []
            if isinstance(raw_deps, str):
                raw_deps = [raw_deps]
            elif not isinstance(raw_deps, (list, tuple)):
                raw_deps = []
        else:
            continue
        if not name:
            continue
        idx = len(out) + 1
        out.append({
            "id": "a%d" % idx,
            "index": idx,
            "name": name[:20],
            "focus": focus[:400],
            "icon": str(r.get("icon") if isinstance(r, dict) and r.get("icon") else
                        _guess_icon(name, focus)),
            "mode": "advice" if mode in ("advice", "advise", "readonly", "read", "ro") else "work",
            "_deps_raw": [str(x).strip() for x in raw_deps if str(x).strip()],
        })
        if len(out) >= MAX_WORKERS:
            break
    # 第二轮把 depends_on 的名字/ID 解析成稳定的 a1..aN；未知依赖忽略
    by_name = {r["name"]: r["id"] for r in out}
    by_id = {r["id"]: r["id"] for r in out}
    for r in out:
        deps = []
        for d in r.pop("_deps_raw", []):
            did = by_id.get(d) or by_name.get(d)
            if did and did != r["id"] and did not in deps:
                deps.append(did)
        r["depends_on"] = deps
    return out


def plan_levels(roles):
    """把带 depends_on 的角色排成拓扑波次；有环时按最少未满足依赖破环。"""
    roles = list(roles or [])
    by_id = {r["id"]: r for r in roles}
    deps = {r["id"]: [d for d in (r.get("depends_on") or [])
                      if d in by_id and d != r["id"]] for r in roles}
    done, left, waves = set(), list(roles), []
    while left:
        ready = [r for r in left if all(d in done for d in deps[r["id"]])]
        if not ready:
            # 依赖成环：选未满足依赖最少的一个先启动，并忽略其阻塞依赖
            first = min(left, key=lambda r: (sum(1 for d in deps[r["id"]] if d not in done),
                                             r.get("index", 99)))
            deps[first["id"]] = []
            ready = [first]
        waves.append(ready)
        for r in ready:
            done.add(r["id"])
        left = [r for r in left if r["id"] not in done]
    return waves


def _parse_plan(text):
    """从规划器输出里容错提取 JSON 数组并归一为 roles。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    cand = raw
    m = re.search(r"```(?:json)?\s*(.*?)```", raw, re.S)
    if m:
        cand = m.group(1).strip()
    start, end = cand.find("["), cand.rfind("]")
    if start >= 0 and end > start:
        cand = cand[start:end + 1]
    try:
        data = json.loads(cand)
    except Exception:
        return None
    if isinstance(data, dict):
        data = data.get("roles") or data.get("agents") or []
    if not isinstance(data, list):
        return None
    roles = _norm_roles([x for x in data if isinstance(x, (dict, str))])
    return roles if len(roles) >= 2 else None


def plan_roles(goal, context, chat_fn, model, cancel=None, timeout=60,
               mode="work", max_workers=MAX_WORKERS, root=""):
    """可选的 LLM 规划阶段：根据目标自动拆解带依赖的子 Agent。失败返回 None。"""
    prompt = PLAN_PROMPT % (max(2, min(int(max_workers or MAX_WORKERS), MAX_WORKERS)),
                            str(goal or "")[:600], str(mode or "work"),
                            str(context or "（无）")[:2500])
    try:
        resp = chat_fn([{"role": "system", "content": prompt},
                        {"role": "user", "content": "请输出规划 JSON 数组。"}],
                       model, cancel, timeout, tools=None)
        return _parse_plan(str((resp or {}).get("content") or ""))
    except Exception:
        return None


def _brief_args(args, cap=120):
    try:
        s = ", ".join("%s=%s" % (k, str(v)[:50]) for k, v in (args or {}).items())
    except Exception:
        s = str(args)
    return s[:cap]


def _detail_args(args, cap=1600):
    try:
        if not isinstance(args, dict):
            return str(args)[:cap]
        parts = []
        for k, v in args.items():
            sv = str(v)
            if len(sv) > 500:
                sv = sv[:480] + "…（%d 字符）" % len(sv)
            parts.append("%s: %s" % (k, sv))
        return "\n".join(parts)[:cap]
    except Exception:
        return str(args)[:cap]


def _preview_result(text, cap=700):
    s = str(text or "").strip()
    if len(s) > cap:
        return s[:cap] + "…（已截断，共 %d 字符）" % len(s)
    return s


def _ok_result(text):
    s = str(text or "").strip()
    if s.startswith(("错误", "失败", "工具执行失败", "已被安全策略拦截",
                     "写入失败", "编辑失败", "补丁失败", "执行失败", "参数错误")):
        return False
    if "[退出码 " in s and "[退出码 0]" not in s:
        return False
    return True


def _changed_path(name, args, result):
    """从成功的写工具调用里提取改动文件路径（给前端展示与主 Agent 汇总）。"""
    if name not in WRITE_TOOLS or not _ok_result(result):
        return []
    args = args if isinstance(args, dict) else {}
    if name == "apply_patch":
        patch = str(args.get("patch") or "")
        paths = re.findall(r"\*\*\* (?:Add|Update|Delete|Move to) File:\s*([^\r\n]+)", patch)
        return [p.strip() for p in paths if p.strip()][:12]
    p = str(args.get(_WRITE_PATH_ARG.get(name, "path")) or args.get("file") or "").strip()
    return [p] if p else []


def _norm_path(p):
    s = str(p or "").strip().replace("\\", "/")
    while "//" in s:
        s = s.replace("//", "/")
    return s


def _confidence_of(text):
    m = re.search(r"置信度\s*[:：]\s*(高|中|低)", str(text or ""))
    return {"高": "high", "中": "medium", "低": "low"}.get(m.group(1), "") if m else ""


def _schema_for_allowed(schema, allowed):
    if not schema:
        return None
    names = [s.get("function", {}).get("name") for s in schema
             if isinstance(s, dict) and isinstance(s.get("function"), dict)]
    if not any(names):
        return schema          # 测试里的简化 schema
    return [s for s in schema if s.get("function", {}).get("name") in allowed]


def _emit(emit, kind, **kw):
    if not emit:
        return
    try:
        ev = {"kind": kind}
        ev.update(kw)
        emit(ev)
    except Exception:
        pass


def _one(role, goal, context, chat_fn, model, cancel, timeout,
         tool_fn=None, schema=None, root="", retry=False, mode="work",
         emit=None, t0=None, role_id="a1"):
    t0_global = t0 if t0 is not None else time.time()
    started = time.time()
    is_auditor = bool(role.get("auditor"))
    read_only = is_auditor or (mode == "advice") or (role.get("mode") == "advice")
    allowed = ADVISOR_TOOLS if read_only else WORKER_TOOLS
    if is_auditor:
        max_calls = MAX_AUDITOR_CALLS
        sys_tpl = SYS_AUDITOR
    else:
        max_calls = MAX_ADVISOR_CALLS if read_only else MAX_TOOL_CALLS
        sys_tpl = SYS_WORKER if not read_only else SYS_ADVISOR
    prompt = sys_tpl % (role["name"], goal[:600], role["focus"],
                        root or "（未指定）", max_calls, context[:MAX_CONTEXT])
    msgs = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": ("上一次执行失败了，这次不要调用工具，直接基于已知信息给结论。"
                                     if retry else "开始。独立完成你的子任务；需要查就调用工具，"
                                     "需要落地就写文件/运行验证，完成后直接给出结论。")},
    ]
    tools_schema = _schema_for_allowed(schema, allowed)
    used = 0
    total_chars = 0
    last = ""
    model_rounds = 0
    steps = []
    trace = []
    changed_files = []
    error_text = ""
    seq = 0
    try:
        max_rounds = max_calls + 3
        for _round in range(max_rounds):
            if cancel is not None and cancel.is_set():
                raise RuntimeError("任务已取消")
            model_rounds += 1
            round_start = time.time()
            allow = tools_schema if (tools_schema and used < max_calls) else None
            resp = chat_fn(msgs, model, cancel, timeout, tools=allow)
            text = str((resp or {}).get("content") or "")
            thinking = str((resp or {}).get("thinking") or "")
            calls = fc.normalize_calls({"tool_calls": (resp or {}).get("tool_calls") or []})
            last = text.strip()
            model_secs = round(time.time() - round_start, 2)
            # 记录模型回合（不暴露隐藏思考全文，只给行为和简短摘要）
            m_seq = len(steps) + 1
            m_step = {
                "id": "%s-m%d" % (role_id, model_rounds),
                "seq": m_seq,
                "type": "model",
                "phase": "model",
                "round": model_rounds,
                "ok": True,
                "secs": model_secs,
                "offset": round(time.time() - t0_global, 2),
                "note": ("决定调用 %d 个工具" % len(calls)) if calls else "输出结论",
                "preview": (text.strip()[:500] if text.strip() else
                            ("准备调用：" + "、".join(str(c.get("name") or "") for c in calls)
                             if calls else "")),
            }
            steps.append(m_step)
            _emit(emit, "swarm_agent_step", id=role_id, name=role["name"],
                  step_id=m_step["id"], phase="model", round=model_rounds,
                  note=m_step["note"], preview=m_step["preview"],
                  ok=True, secs=model_secs, offset=m_step["offset"],
                  seq=m_seq)
            if not calls:
                if not last:
                    last = "（子 Agent 没有给出结论）"
                return _finish_item(role, t0_global, started, bool(text.strip()),
                                    last, trace, steps, used, total_chars,
                                    model_rounds, changed_files, read_only, "")
            msgs.append(fc.assistant_turn(text, calls, thinking))
            for c in calls:
                seq += 1
                name = str(c.get("name") or "")
                args = c.get("args") if isinstance(c.get("args"), dict) else {}
                step_id = "%s-t%d" % (role_id, seq)
                if c.get("parse_error"):
                    result = "【参数错误】%s" % c["parse_error"]
                elif not tool_fn or name not in allowed:
                    result = "子 Agent 只能用：%s" % " / ".join(allowed)
                elif used >= max_calls:
                    result = "已达到工具调用上限（%d 次），请直接给出结论。" % max_calls
                else:
                    used += 1
                    brief = _brief_args(args)
                    detail = _detail_args(args)
                    start_offset = round(time.time() - t0_global, 2)
                    _emit(emit, "swarm_agent_step", id=role_id, name=role["name"],
                          step_id=step_id, phase="start", tool=name,
                          args=brief, args_detail=detail[:800], seq=seq,
                          offset=start_offset)
                    ts = time.time()
                    try:
                        result = str(tool_fn(name, args))
                    except Exception as e:
                        result = "工具执行失败：%s" % e
                    tsecs = round(time.time() - ts, 2)
                    ok = _ok_result(result)
                    paths = _changed_path(name, args, result)
                    for p in paths:
                        np = _norm_path(p)
                        if np and np not in changed_files:
                            changed_files.append(np)
                    preview = _preview_result(result)
                    step = {
                        "id": step_id,
                        "seq": seq,
                        "type": "tool",
                        "phase": "done",
                        "tool": name,
                        "args": brief,
                        "args_detail": detail,
                        "ok": ok,
                        "secs": tsecs,
                        "chars": len(result),
                        "offset": round(time.time() - t0_global, 2),
                        "preview": preview,
                        "path": paths[0] if paths else "",
                        "paths": paths,
                    }
                    steps.append(step)
                    trace.append({"name": name, "args": brief, "ok": ok,
                                  "chars": len(result), "secs": tsecs,
                                  "preview": preview})
                    _emit(emit, "swarm_agent_step", id=role_id, name=role["name"],
                          step_id=step_id, phase="done", tool=name,
                          args=brief, args_detail=detail[:800], ok=ok,
                          secs=tsecs, chars=len(result), preview=preview,
                          path=paths[0] if paths else "", paths=paths,
                          seq=seq, offset=step["offset"])
                total_chars += len(result)
                msgs.append(fc.tool_turn(c["id"], name, result[:TOOL_RESULT_CAP]))
        # 工具轮次用完仍没结论：强制作答，不再给工具
        model_rounds += 1
        resp = chat_fn(msgs, model, cancel, timeout, tools=None)
        last = str((resp or {}).get("content") or "").strip() or "（子 Agent 没有给出结论）"
        return _finish_item(role, t0_global, started, True,
                            last, trace, steps, used, total_chars,
                            model_rounds, changed_files, read_only, "")
    except Exception as e:
        error_text = str(e) or e.__class__.__name__
        return _finish_item(role, t0_global, started, False,
                            "子 Agent 执行失败：%s" % error_text,
                            trace, steps, used, total_chars,
                            model_rounds, changed_files, read_only, error_text)


def _finish_item(role, t0_global, started, ok, text, trace, steps,
                 used, total_chars, model_rounds, changed_files,
                 read_only, error_text):
    return {
        "id": role.get("id", "a1"),
        "name": role["name"],
        "focus": role.get("focus", ""),
        "icon": role.get("icon", "general"),
        "mode": "advice" if read_only else "work",
        "ok": bool(ok),
        "secs": round(time.time() - started, 1),
        "start_offset": round(started - t0_global, 2),
        "end_offset": round(time.time() - t0_global, 2),
        "text": text,
        "tools": trace,
        "steps": steps,
        "tool_calls": used,
        "model_rounds": model_rounds,
        "changed_files": changed_files,
        "chars": total_chars,
        "error": error_text,
        "confidence": _confidence_of(text),
        "depends_on": list(role.get("depends_on") or []),
        "wave": int(role.get("wave") or 1),
        "wave_total": int(role.get("wave_total") or 1),
    }


def _run_one(role, goal, context, chat_fn, model, cancel, timeout,
             tool_fn=None, schema=None, root="", mode="work",
             emit=None, t0=None):
    """启动 + 执行子 Agent；失败自动重试一次（不调工具），并推送生命周期事件。"""
    t0_global = t0 if t0 is not None else time.time()
    started = time.time()
    read_only = (mode == "advice") or (role.get("mode") == "advice")
    _emit(emit, "swarm_agent_start", id=role.get("id", "a1"), name=role["name"],
          focus=role.get("focus", ""), icon=role.get("icon", "general"),
          mode="advice" if read_only else "work",
          depends_on=list(role.get("depends_on") or []),
          wave=int(role.get("wave") or 1), wave_total=int(role.get("wave_total") or 1),
          offset=round(started - t0_global, 2))
    r = _one(role, goal, context, chat_fn, model, cancel, timeout,
             tool_fn, schema, root, False, mode, emit, t0_global,
             role.get("id", "a1"))
    if not r["ok"] and not (cancel is not None and cancel.is_set()):
        _emit(emit, "swarm_agent_step", id=role.get("id", "a1"), name=role["name"],
              step_id="%s-retry" % role.get("id", "a1"), phase="model",
              note="失败，自动重试一次（只基于已知信息作答）",
              ok=True, secs=0, offset=round(time.time() - t0_global, 2))
        r2 = _one(role, goal, context, chat_fn, model, cancel, timeout,
                  tool_fn, schema, root, True, mode, emit, t0_global,
                  role.get("id", "a1"))
        if r2["ok"]:
            r2["secs"] = round(time.time() - started, 1)
            r2["start_offset"] = round(started - t0_global, 2)
            r2["end_offset"] = round(time.time() - t0_global, 2)
            # 保留第一次已发生的步骤与改动文件，便于排查
            r2["steps"] = (r.get("steps") or []) + (r2.get("steps") or [])
            r2["tools"] = (r.get("tools") or []) + (r2.get("tools") or [])
            r2["changed_files"] = list(dict.fromkeys(
                (r.get("changed_files") or []) + (r2.get("changed_files") or [])))
            r2["tool_calls"] = int(r.get("tool_calls") or 0) + int(r2.get("tool_calls") or 0)
            r2["model_rounds"] = int(r.get("model_rounds") or 0) + int(r2.get("model_rounds") or 0)
            r = r2
    r["start_offset"] = round(started - t0_global, 2)
    r["end_offset"] = round(time.time() - t0_global, 2)
    _emit(emit, "swarm_agent_done", id=r.get("id"), name=r.get("name"),
          ok=r.get("ok"), secs=r.get("secs"), tool_calls=r.get("tool_calls", 0),
          model_rounds=r.get("model_rounds", 0), changed_files=r.get("changed_files") or [],
          start_offset=r.get("start_offset"), end_offset=r.get("end_offset"),
          text=r.get("text", ""), error=r.get("error", ""),
          confidence=r.get("confidence", ""),
          depends_on=r.get("depends_on") or [], wave=r.get("wave", 1),
          steps=r.get("steps") or [])
    return r


def _verify(goal, items, context, chat_fn, model, cancel, timeout,
            tool_fn=None, schema=None, root="", event_fn=None, t0=None):
    """质量审计 Agent：只读核对子 Agent 产出与证据，不修改文件。"""
    t0_global = t0 if t0 is not None else time.time()
    _emit(event_fn, "swarm_verify_start", offset=round(time.time() - t0_global, 2))
    started = time.time()
    blocks = []
    for x in items:
        files = ("；改动：" + "、".join(x.get("changed_files") or [])) \
            if x.get("changed_files") else ""
        blocks.append("### %s（%s，工具 %d 次%s）\n%s" % (
            x.get("name", "子Agent"), "成功" if x.get("ok") else "失败",
            x.get("tool_calls", 0), files, str(x.get("text") or "")[:1200]))
    focus = ("逐个核对子 Agent 的结论与改动：1) 声称的改动/验证是否与结果一致；"
             "2) 子任务之间是否冲突或重复；3) 哪些结论没有证据；4) 下一步还要补什么。")
    actx = ("总目标：%s\n\n【子 Agent 结果】\n%s\n\n【原始上下文】\n%s" % (
        str(goal or "")[:500], "\n\n".join(blocks), str(context or "")[:1200]))
    role = {"id": "audit", "index": 99, "name": "质量审计", "focus": focus,
            "icon": "review", "mode": "advice", "auditor": True,
            "depends_on": [], "wave": 0, "wave_total": 0}
    captured = []

    def _cap(ev):
        if isinstance(ev, dict) and ev.get("kind") == "swarm_agent_step":
            captured.append(ev)
            _emit(event_fn, "swarm_verify_step", **{k: ev.get(k) for k in
                  ("step_id", "phase", "tool", "args", "args_detail", "ok", "secs",
                   "preview", "offset", "seq", "note") if ev.get(k) is not None})

    r = _one(role, goal, actx, chat_fn, model, cancel, timeout,
             tool_fn, schema, root, False, "advice", _cap, t0_global, "audit")
    r["secs"] = round(time.time() - started, 1)
    r["start_offset"] = round(started - t0_global, 2)
    r["end_offset"] = round(time.time() - t0_global, 2)
    _emit(event_fn, "swarm_verify_done", ok=r.get("ok"), secs=r.get("secs"),
          tool_calls=r.get("tool_calls", 0), model_rounds=r.get("model_rounds", 0),
          steps=r.get("steps") or [], text=r.get("text", ""),
          error=r.get("error", ""), confidence=r.get("confidence", ""),
          start_offset=r.get("start_offset"), end_offset=r.get("end_offset"))
    return r


def _merge(goal, items, chat_fn, model, cancel, timeout, audit=""):
    if not items:
        return "", 0.0
    blocks = []
    for x in items:
        files = ("；改动：" + "、".join(x.get("changed_files") or [])) \
            if x.get("changed_files") else ""
        blocks.append("## %s（%s，工具 %d 次%s）\n%s" % (
            x["name"], "成功" if x.get("ok") else "失败",
            x.get("tool_calls", 0), files, x["text"][:2500]))
    audit_block = ""
    if audit:
        audit_block = "\n\n【质量审计 Agent 的核对结果】\n%s\n" % str(audit)[:1800]
    prompt = ("你是蜂群汇总裁决和最终综合器。总目标：%s\n\n"
              "下面是并发子 Agent 的独立结果：\n\n%s%s\n"
              "请先采纳质量审计的核对意见，再综合冲突、证据与可执行结论。"
              "用 Markdown 输出（不超过 600 字）：\n"
              "### 结论\n直接给最终结论和关键依据。\n"
              "### 冲突与裁决\n哪里矛盾/重复，采信哪一边、为什么。\n"
              "### 验证情况\n哪些已经真实验证、哪些仍未验证。\n"
              "### 下一步\n一个最值得执行的下一步，不要模棱两可。") % (
                  goal[:600], "\n\n".join(blocks), audit_block)
    t0 = time.time()
    try:
        resp = chat_fn([{"role": "system", "content": prompt}], model, cancel, timeout,
                       tools=None)
        return str((resp or {}).get("content") or "").strip(), round(time.time() - t0, 1)
    except Exception as e:
        return "汇总裁决失败：%s" % e, round(time.time() - t0, 1)


def _timeout_item(role, timeout, t0, err="timeout"):
    return {"id": role.get("id", "a1"), "name": role["name"],
            "focus": role.get("focus", ""), "icon": role.get("icon", "general"),
            "mode": role.get("mode", "work"), "ok": False,
            "secs": round(time.time() - t0, 1),
            "start_offset": 0, "end_offset": round(time.time() - t0, 2),
            "text": "子 Agent 超时（%d 秒）" % timeout,
            "tool_calls": 0, "tools": [], "steps": [],
            "changed_files": [], "model_rounds": 0, "error": err,
            "confidence": "", "depends_on": list(role.get("depends_on") or []),
            "wave": int(role.get("wave") or 1),
            "wave_total": int(role.get("wave_total") or 1)}


def run(goal, roles, context, chat_fn, model, cancel=None, max_workers=MAX_WORKERS,
        timeout=180, tool_fn=None, schema=None, root="", merge=True,
        mode="work", event_fn=None, verify=False):
    """按依赖波次并发跑子 Agent，可选质量审计与汇总裁决。

    返回 (items, wall, merged, merge_secs)；每个 item 带详细 steps / changed_files。
    """
    roles = _norm_roles(roles)
    if not roles:
        roles = _norm_roles([{"name": "执行", "focus": "完成核心落地步骤"},
                             {"name": "验证", "focus": "并行检查实现并运行验证"},
                             {"name": "风险", "focus": "检查遗漏、风险与前置条件"}])
    global_mode = "advice" if str(mode).lower() in ("advice", "advise", "readonly",
                                                     "read", "ro") else "work"
    for r in roles:
        if global_mode == "advice":
            r["mode"] = "advice"
        elif r.get("mode") != "advice":
            r["mode"] = "work"
    waves = plan_levels(roles)
    for wi, wave in enumerate(waves, 1):
        for r in wave:
            r["wave"] = wi
            r["wave_total"] = len(waves)
    t0 = time.time()
    items, by_id = [], {}
    worker_cap = max(1, min(int(max_workers or MAX_WORKERS), MAX_WORKERS, len(roles)))
    for wi, wave in enumerate(waves, 1):
        _emit(event_fn, "swarm_wave", wave=wi, total=len(waves),
              ids=[r["id"] for r in wave], names=[r["name"] for r in wave],
              offset=round(time.time() - t0, 2))
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(worker_cap, len(wave))) as ex:
            fut_map = {}
            for r in wave:
                # 依赖结果交接：只把上游子任务摘要前置给下游，避免上下文被总上下文挤掉
                dep_blocks = []
                for d in (r.get("depends_on") or []):
                    it = by_id.get(d)
                    if it:
                        dep_blocks.append("【上游子任务「%s」的结果（%s）】\n%s" % (
                            it.get("name", d), "成功" if it.get("ok") else "失败",
                            str(it.get("text") or "")[:1100]))
                if dep_blocks:
                    rctx = ("【上游子任务结果；请直接衔接，不要重复已完成的工作】\n"
                            + "\n\n".join(dep_blocks)
                            + "\n\n【总上下文】\n" + str(context or ""))[:MAX_CONTEXT]
                else:
                    rctx = context
                fut_map[ex.submit(_run_one, r, goal, rctx, chat_fn, model, cancel,
                                  timeout, tool_fn, schema, root, global_mode,
                                  event_fn, t0)] = r
            try:
                wait_timeout = max(30, timeout) * 2 + 60
                for f in concurrent.futures.as_completed(list(fut_map.keys()), timeout=wait_timeout):
                    role = fut_map[f]
                    try:
                        item = f.result()
                    except Exception as e:
                        item = _timeout_item(role, timeout, t0, err=str(e))
                        item["text"] = str(e)
                    items.append(item)
                    by_id[item.get("id")] = item
            except concurrent.futures.TimeoutError:
                done_ids = {(x.get("id"), x.get("name")) for x in items}
                for f, r in fut_map.items():
                    if (r.get("id"), r["name"]) in done_ids:
                        continue
                    item = _timeout_item(r, timeout, t0)
                    items.append(item)
                    by_id[item.get("id")] = item
                    _emit(event_fn, "swarm_agent_done", **{k: item.get(k) for k in
                          ("id", "name", "ok", "secs", "tool_calls", "model_rounds",
                           "changed_files", "start_offset", "end_offset", "text",
                           "error", "confidence", "depends_on", "wave", "steps")})
    order = {r["id"]: i for i, r in enumerate(roles)}
    items.sort(key=lambda x: order.get(x.get("id"), 99))
    wall = round(time.time() - t0, 1)
    audit_item = None
    audit_text = ""
    if verify and items and (cancel is None or not cancel.is_set()):
        audit_item = _verify(goal, items, context, chat_fn, model, cancel, timeout,
                             tool_fn, schema, root, event_fn, t0)
        audit_text = str(audit_item.get("text") or "")
    merged, msec = ("", 0.0)
    if merge and items:
        merged, msec = _merge(goal, items, chat_fn, model, cancel, timeout,
                              audit=audit_text)
    # 兼容旧返回四元组；审计结果通过事件流出，render 可选传入 audit=audit_item
    return items, wall, merged, msec


def render(items, wall, merged="", merge_secs=0.0, audit=None):
    ok = sum(1 for x in items if x.get("ok"))
    lines = ["【蜂群结果：%d/%d 个子 Agent 成功，并发耗时 %.1fs】" % (ok, len(items), wall)]
    for x in items:
        used = x.get("tool_calls", 0)
        extra = ("，工具 %d 次" % used) if used else ""
        files = x.get("changed_files") or []
        if files:
            extra += "，改动 %d 个文件（%s）" % (
                len(files), "、".join(files[:5]) + ("…" if len(files) > 5 else ""))
        wave = x.get("wave") or 1
        total = x.get("wave_total") or 1
        if total > 1:
            extra += "，波次 %d/%d" % (wave, total)
        lines.append("\n## %s（%.1fs%s）\n%s" % (x["name"], x.get("secs", 0), extra, x["text"]))
    if audit and audit.get("text"):
        lines.append("\n## 质量审计（%.1fs）\n%s" % (audit.get("secs", 0), audit["text"]))
    if merged:
        lines.append("\n## 汇总裁决（%.1fs）\n%s" % (merge_secs, merged))
    lines.append("\n【下一步】以上是并发子 Agent 的执行结果、质量审计与汇总裁决；"
                 "请你自己核对关键改动、验证结果与冲突，再决定如何收尾。")
    return "\n".join(lines)