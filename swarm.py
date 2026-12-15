# -*- coding: utf-8 -*-
"""swarm.py —— 蜂群 v2：会自己查资料的并行参谋 + 汇总裁决
================================================================
v1 的参谋只能“空想”：主 Agent 得先把资料喂进 context。
v2 给每个参谋配一套只读工具（list_dir / read_file / grep / glob），
它自己查、自己读，最多 6 次工具调用；查完再给结论。

结构：
    主 Agent
      └─ swarm（一次工具调用）
           ├─ 参谋 A（独立上下文 + 只读工具）
           ├─ 参谋 B
           ├─ 参谋 C
           └─ 汇总裁决（只读所有参谋结论，输出共识/冲突/建议/风险）
      ← 全部结果回给主 Agent，由主 Agent 决定怎么动手

边界：
- 参谋只读，不写文件、不跑命令、不改状态；写仍由主 Agent 做。
- 每个参谋独立消息历史，互相看不见，避免互相带偏。
- 工具结果单条截断 3000 字符，防止一个参谋把上下文吃满。
"""
import concurrent.futures
import time

import fc_protocol as fc

MAX_WORKERS = 4
MAX_TOOL_CALLS = 6
MAX_CONTEXT = 6000
TOOL_RESULT_CAP = 3000
ALLOWED_TOOLS = ("list_dir", "read_file", "grep", "glob")

SYS = ("你是 DeepBuddy 蜂群中的一名独立参谋「%s」。\n"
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


def _norm_roles(roles):
    out = []
    for i, r in enumerate(roles or []):
        if isinstance(r, str):
            name, focus = r.strip(), r.strip()
        elif isinstance(r, dict):
            name = str(r.get("name") or r.get("role") or ("参谋%d" % (i + 1))).strip()
            focus = str(r.get("focus") or r.get("goal") or r.get("task") or name).strip()
        else:
            continue
        if not name:
            continue
        out.append({"name": name[:20], "focus": focus[:300]})
        if len(out) >= MAX_WORKERS:
            break
    return out


def _brief_args(args, cap=80):
    try:
        s = ", ".join("%s=%s" % (k, str(v)[:40]) for k, v in (args or {}).items())
    except Exception:
        s = str(args)
    return s[:cap]


def _one(role, goal, context, chat_fn, model, cancel, timeout,
         tool_fn=None, schema=None, root="", retry=False):
    t0 = time.time()
    trace = []
    msgs = [
        {"role": "system", "content": SYS % (role["name"], goal[:600], role["focus"],
                                              root or "（未指定）", MAX_TOOL_CALLS,
                                              context[:MAX_CONTEXT])},
        {"role": "user", "content": ("上一次执行失败了，这次不要调用工具，直接基于已知信息给结论。"
                                     if retry else "开始。需要查就调用工具，查够了直接给结论。")},
    ]
    used = 0
    total_chars = 0
    last = ""
    try:
        for _ in range(MAX_TOOL_CALLS + 2):
            allow = schema if (schema and used < MAX_TOOL_CALLS) else None
            resp = chat_fn(msgs, model, cancel, timeout, tools=allow)
            text = str((resp or {}).get("content") or "")
            thinking = str((resp or {}).get("thinking") or "")
            calls = fc.normalize_calls({"tool_calls": (resp or {}).get("tool_calls") or []})
            last = text.strip()
            if not calls:
                if not last:
                    last = "（参谋没有给出结论）"
                return {"name": role["name"], "focus": role["focus"], "ok": bool(text.strip()),
                        "secs": round(time.time() - t0, 1), "text": last,
                        "tools": trace, "tool_calls": used, "chars": total_chars}
            msgs.append(fc.assistant_turn(text, calls, thinking))
            for c in calls:
                name = str(c.get("name") or "")
                args = c.get("args") if isinstance(c.get("args"), dict) else {}
                if c.get("parse_error"):
                    result = "【参数错误】%s" % c["parse_error"]
                elif not tool_fn or name not in ALLOWED_TOOLS:
                    result = "参谋只能用 list_dir / read_file / grep / glob 这四个只读工具。"
                elif used >= MAX_TOOL_CALLS:
                    result = "已达到工具调用上限（%d 次），请直接给结论。" % MAX_TOOL_CALLS
                else:
                    used += 1
                    try:
                        result = str(tool_fn(name, args))
                    except Exception as e:
                        result = "工具执行失败：%s" % e
                    trace.append({"name": name, "args": _brief_args(args),
                                  "ok": not result.startswith(("错误", "失败", "工具执行失败")),
                                  "chars": len(result)})
                total_chars += len(result)
                msgs.append(fc.tool_turn(c["id"], name, result[:TOOL_RESULT_CAP]))
        # 工具轮次用完仍没结论：强制作答，不再给工具
        resp = chat_fn(msgs, model, cancel, timeout, tools=None)
        last = str((resp or {}).get("content") or "").strip() or "（参谋没有给出结论）"
        return {"name": role["name"], "focus": role["focus"], "ok": True,
                "secs": round(time.time() - t0, 1), "text": last,
                "tools": trace, "tool_calls": used, "chars": total_chars}
    except Exception as e:
        return {"name": role["name"], "focus": role["focus"], "ok": False,
                "secs": round(time.time() - t0, 1), "text": "参谋执行失败：%s" % e,
                "tools": trace, "tool_calls": used, "chars": total_chars}


def _run_one(role, *a, **kw):
    """失败自动重试一次（不调工具、直接作答），避免一个网络抖动拖垮整组。"""
    r = _one(role, *a, **kw)
    if not r["ok"] and not (kw.get("cancel") and kw["cancel"].is_set()):
        r2 = _one(role, *a, retry=True, **kw)
        if r2["ok"]:
            r2["secs"] = round(r["secs"] + r2["secs"], 1)
            return r2
    return r


def _merge(goal, items, chat_fn, model, cancel, timeout):
    if not items:
        return "", 0.0
    blocks = []
    for x in items:
        blocks.append("## %s（工具 %d 次）\n%s" % (x["name"], x.get("tool_calls", 0),
                                                   x["text"][:2500]))
    prompt = ("你是蜂群汇总裁决。总目标：%s\n\n"
              "下面是各位参谋的独立结论：\n\n%s\n\n"
              "请输出四段，合计不超过 500 字：\n"
              "1. 共识：一句话说大家一致的地方。\n"
              "2. 冲突与裁决：哪里互相矛盾，你采信哪一边、为什么。\n"
              "3. 最终建议：可执行的一步，不要模棱两可。\n"
              "4. 仍未验证：还缺什么证据/前置条件。") % (goal[:600], "\n\n".join(blocks))
    t0 = time.time()
    try:
        resp = chat_fn([{"role": "system", "content": prompt}], model, cancel, timeout,
                       tools=None)
        return str((resp or {}).get("content") or "").strip(), round(time.time() - t0, 1)
    except Exception as e:
        return "汇总裁决失败：%s" % e, round(time.time() - t0, 1)


def run(goal, roles, context, chat_fn, model, cancel=None, max_workers=MAX_WORKERS,
        timeout=180, tool_fn=None, schema=None, root="", merge=True):
    """并行跑参谋，可选汇总裁决。返回 (items, wall, merged, merge_secs)。"""
    roles = _norm_roles(roles)
    if not roles:
        roles = [{"name": "方案", "focus": "给出最可行的做法"},
                 {"name": "反方", "focus": "挑毛病，指出最可能失败的地方"},
                 {"name": "风险", "focus": "列出风险、成本与前置条件"}]
    t0 = time.time()
    items = []
    workers = max(1, min(int(max_workers or MAX_WORKERS), MAX_WORKERS, len(roles)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_run_one, r, goal, context, chat_fn, model, cancel,
                          timeout, tool_fn, schema, root) for r in roles]
        try:
            for f in concurrent.futures.as_completed(futs, timeout=timeout + 30):
                try:
                    items.append(f.result())
                except Exception as e:
                    items.append({"name": "参谋", "ok": False, "secs": 0, "text": str(e),
                                  "tool_calls": 0, "tools": []})
        except concurrent.futures.TimeoutError:
            done = {x["name"] for x in items}
            for r in roles:
                if r["name"] not in done:
                    items.append({"name": r["name"], "focus": r["focus"], "ok": False,
                                  "secs": timeout, "text": "参谋超时（%d 秒）" % timeout,
                                  "tool_calls": 0, "tools": []})
    order = {r["name"]: i for i, r in enumerate(roles)}
    items.sort(key=lambda x: order.get(x["name"], 99))
    wall = round(time.time() - t0, 1)
    merged, msec = ("", 0.0)
    if merge and items:
        merged, msec = _merge(goal, items, chat_fn, model, cancel, timeout)
    return items, wall, merged, msec


def render(items, wall, merged="", merge_secs=0.0):
    ok = sum(1 for x in items if x.get("ok"))
    lines = ["【蜂群结果：%d/%d 成功，并行耗时 %.1fs】" % (ok, len(items), wall)]
    for x in items:
        used = x.get("tool_calls", 0)
        extra = ("，工具 %d 次" % used) if used else ""
        lines.append("\n## %s（%.1fs%s）\n%s" % (x["name"], x.get("secs", 0), extra, x["text"]))
    if merged:
        lines.append("\n## 汇总裁决（%.1fs）\n%s" % (merge_secs, merged))
    lines.append("\n【下一步】以上是蜂群结论，请你自己核对关键事实、决定是否采纳，再动手；"
                 "不要把某一位参谋的结论直接当最终答案。")
    return "\n".join(lines)