# -*- coding: utf-8 -*-
"""swarm.py —— 蜂群 v3：并发子 Agent + 可追踪执行 + 汇总裁决
================================================================
v2 的蜂群只有「只读参谋」，只能查资料、给建议。
v3 把它升级成真正的并发子 Agent：

    主 Agent
      └─ swarm（一次工具调用）
           ├─ 子 Agent A（独立上下文，可读/写/跑代码）
           ├─ 子 Agent B（同一时间并行执行）
           ├─ 子 Agent C
           └─ 汇总裁决（综合结果，输出共识/冲突/建议/未验证项）

每个子 Agent 可以做：
- 所有只读查资料工具（list_dir / read_file / grep / glob）
- 落地写文件（write_file / append_file / edit_file / apply_patch）
- 运行验证（run_python / run_shell，默认静默、禁止弹窗）
也可以按需切成只读参谋（mode="advice"）。

边界：
- 每个子 Agent 独立消息历史，互相看不见，避免互相带偏。
- 工具结果单条截断 3000 字符，防止一个子 Agent 把上下文吃满。
- 写入同一路径时通过外部 path lock 串行，避免并发覆盖。
- 全程通过 event_fn 推送细粒度事件，前端蜂群面板可逐个展开查看。
"""
import concurrent.futures
import time

import fc_protocol as fc

MAX_WORKERS = 6
MAX_TOOL_CALLS = 10          # work 子 Agent 的工具调用上限
MAX_ADVISOR_CALLS = 6        # advice 子 Agent 的只读调用上限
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
              "并发工作规则：\n"
              "1. 你和其他子 Agent 同时工作；只改你负责的文件/目录，不要覆盖别人正在写的文件。\n"
              "2. 不要启动可见窗口、浏览器、桌面程序；不要用 explorer / start；"
              "不要调用 swarm 递归派生子 Agent。\n"
              "3. 能落盘就直接落盘，能验证就运行验证，不要只停留在建议。\n"
              "4. 遇到无法完成的前置条件，明确写出来，不要假装已经完成。\n\n"
              "已知上下文（可能不完整，可自行补充）：\n%s\n\n"
              "输出要求（400–700 字，分点）：\n"
              "1. 完成内容\n"
              "2. 改动文件（逐个列路径）\n"
              "3. 验证结果\n"
              "4. 遗留问题/风险")


def _guess_icon(name, focus):
    text = (str(name or "") + " " + str(focus or "")).lower()
    if any(k in text for k in ("代码", "开发", "实现", "脚本", "程序", "python", "前端",
                               "后端", "测试", "修复", "重构", "code", "dev")):
        return "code"
    if any(k in text for k in ("调研", "搜索", "查找", "资料", "检索", "研究", "search")):
        return "search"
    if any(k in text for k in ("反方", "评审", "挑毛病", "审查", "核对", "验证", "review")):
        return "review"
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
        elif isinstance(r, dict):
            name = str(r.get("name") or r.get("role") or ("子Agent%d" % (i + 1))).strip()
            focus = str(r.get("focus") or r.get("task") or r.get("goal") or name).strip()
            mode = str(r.get("mode") or "").strip().lower()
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
        })
        if len(out) >= MAX_WORKERS:
            break
    return out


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
        import re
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
    read_only = (mode == "advice") or (role.get("mode") == "advice")
    allowed = ADVISOR_TOOLS if read_only else WORKER_TOOLS
    max_calls = MAX_ADVISOR_CALLS if read_only else MAX_TOOL_CALLS
    sys_tpl = SYS_ADVISOR if read_only else SYS_WORKER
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
          steps=r.get("steps") or [])
    return r


def _merge(goal, items, chat_fn, model, cancel, timeout):
    if not items:
        return "", 0.0
    blocks = []
    for x in items:
        files = ("；改动：" + "、".join(x.get("changed_files") or [])) \
            if x.get("changed_files") else ""
        blocks.append("## %s（工具 %d 次%s）\n%s" % (
            x["name"], x.get("tool_calls", 0), files, x["text"][:2500]))
    prompt = ("你是蜂群汇总裁决。总目标：%s\n\n"
              "下面是并发子 Agent 的独立结果：\n\n%s\n\n"
              "请输出四段，合计不超过 500 字：\n"
              "1. 完成情况：哪些子任务已真正完成、产生了什么改动。\n"
              "2. 冲突与裁决：哪里重复/矛盾/改了同一处，你采信哪一边、为什么。\n"
              "3. 最终建议：下一步可执行的一步，不要模棱两可。\n"
              "4. 仍未验证：还缺什么证据/前置条件。") % (goal[:600], "\n\n".join(blocks))
    t0 = time.time()
    try:
        resp = chat_fn([{"role": "system", "content": prompt}], model, cancel, timeout,
                       tools=None)
        return str((resp or {}).get("content") or "").strip(), round(time.time() - t0, 1)
    except Exception as e:
        return "汇总裁决失败：%s" % e, round(time.time() - t0, 1)


def run(goal, roles, context, chat_fn, model, cancel=None, max_workers=MAX_WORKERS,
        timeout=180, tool_fn=None, schema=None, root="", merge=True,
        mode="work", event_fn=None):
    """并发跑子 Agent，可选汇总裁决。

    返回 (items, wall, merged, merge_secs)；每个 item 带详细 steps / changed_files。
    """
    roles = _norm_roles(roles)
    if not roles:
        roles = [{"name": "执行", "focus": "完成核心落地步骤"},
                 {"name": "验证", "focus": "并行检查实现并运行验证"},
                 {"name": "风险", "focus": "检查遗漏、风险与前置条件"}]
        roles = _norm_roles(roles)
    global_mode = "advice" if str(mode).lower() in ("advice", "advise", "readonly",
                                                     "read", "ro") else "work"
    for r in roles:
        if global_mode == "advice":
            r["mode"] = "advice"
        elif r.get("mode") != "advice":
            r["mode"] = "work"
    t0 = time.time()
    items = []
    worker_cap = max(1, min(int(max_workers or MAX_WORKERS), MAX_WORKERS, len(roles)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_cap) as ex:
        futs = [ex.submit(_run_one, r, goal, context, chat_fn, model, cancel,
                          timeout, tool_fn, schema, root, global_mode,
                          event_fn, t0) for r in roles]
        try:
            wait_timeout = max(30, timeout) * 2 + 60
            for f in concurrent.futures.as_completed(futs, timeout=wait_timeout):
                try:
                    items.append(f.result())
                except Exception as e:
                    items.append({"id": "err", "name": "子Agent", "ok": False,
                                  "secs": 0, "text": str(e), "tool_calls": 0,
                                  "tools": [], "steps": [], "changed_files": [],
                                  "start_offset": 0, "end_offset": round(time.time() - t0, 2),
                                  "model_rounds": 0, "error": str(e)})
        except concurrent.futures.TimeoutError:
            done = {(x.get("id"), x.get("name")) for x in items}
            for r in roles:
                if (r.get("id"), r["name"]) not in done:
                    item = {"id": r.get("id", "a1"), "name": r["name"],
                            "focus": r.get("focus", ""), "icon": r.get("icon", "general"),
                            "mode": r.get("mode", "work"), "ok": False,
                            "secs": round(time.time() - t0, 1),
                            "start_offset": round(t0 - t0, 2),
                            "end_offset": round(time.time() - t0, 2),
                            "text": "子 Agent 超时（%d 秒）" % timeout,
                            "tool_calls": 0, "tools": [], "steps": [],
                            "changed_files": [], "model_rounds": 0,
                            "error": "timeout"}
                    items.append(item)
                    _emit(event_fn, "swarm_agent_done", **{k: item.get(k) for k in
                          ("id", "name", "ok", "secs", "tool_calls", "model_rounds",
                           "changed_files", "start_offset", "end_offset", "text",
                           "error", "steps")})
    order = {r["id"]: i for i, r in enumerate(roles)}
    items.sort(key=lambda x: order.get(x.get("id"), 99))
    wall = round(time.time() - t0, 1)
    merged, msec = ("", 0.0)
    if merge and items:
        merged, msec = _merge(goal, items, chat_fn, model, cancel, timeout)
    return items, wall, merged, msec


def render(items, wall, merged="", merge_secs=0.0):
    ok = sum(1 for x in items if x.get("ok"))
    lines = ["【蜂群结果：%d/%d 个子 Agent 成功，并发耗时 %.1fs】" % (ok, len(items), wall)]
    for x in items:
        used = x.get("tool_calls", 0)
        extra = ("，工具 %d 次" % used) if used else ""
        files = x.get("changed_files") or []
        if files:
            extra += "，改动 %d 个文件（%s）" % (
                len(files), "、".join(files[:5]) + ("…" if len(files) > 5 else ""))
        lines.append("\n## %s（%.1fs%s）\n%s" % (x["name"], x.get("secs", 0), extra, x["text"]))
    if merged:
        lines.append("\n## 汇总裁决（%.1fs）\n%s" % (merge_secs, merged))
    lines.append("\n【下一步】以上是并发子 Agent 的执行结果与汇总裁决；"
                 "请你自己核对关键改动、验证结果与冲突，再决定如何收尾。")
    return "\n".join(lines)