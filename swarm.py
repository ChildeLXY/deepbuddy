# -*- coding: utf-8 -*-
"""swarm.py —— 蜂群 v1：并行参谋（只读，不改文件）
=====================================================
主 Agent 遇到「可以拆成几个独立视角」的任务时，用 swarm 同时问 2–4 个参谋：
每个参谋拿到同一份目标 + 自己那份职责，独立推理，互不干扰；主 Agent 拿到
全部结论后自己合并、自己动手改文件。

为什么 v1 不让 worker 带工具/写文件：
- 多个 worker 同时改同一片工作区，冲突合并比并行本身更难；
- 工具事件、步数、上下文都会互相污染，图谱也画不清楚；
- 先把「并行思考」跑稳，再升级「并行施工」。

成本：N 个 worker ≈ N 次额外模型调用。默认上限 4 个，单次输出 900 token。
"""
import concurrent.futures
import time

MAX_WORKERS = 4
MAX_CONTEXT = 6000

SYS = ("你是 DeepBuddy 蜂群中的一名独立参谋「%s」。\n"
       "总目标：%s\n"
       "你的职责：%s\n\n"
       "已知上下文（可能不完整）：\n%s\n\n"
       "要求：\n"
       "1. 只基于给定信息推理；缺关键信息就明确说缺什么，不要编造。\n"
       "2. 给可执行的结论，不要空话、不要复述题目。\n"
       "3. 300–500 字，分点写；最后单独一行给「置信度：高/中/低」。\n"
       "4. 不要调用工具，不要写文件，不要假装已经执行过任何操作。")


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


def _one(role, goal, context, chat_fn, model, cancel, timeout):
    t0 = time.time()
    try:
        text = chat_fn([
            {"role": "system", "content": SYS % (role["name"], goal[:600],
                                                  role["focus"], context[:MAX_CONTEXT])},
            {"role": "user", "content": "请按你的职责给出结论。"},
        ], model, cancel, timeout)
        text = str(text or "").strip()
        return {"name": role["name"], "focus": role["focus"], "ok": bool(text),
                "secs": round(time.time() - t0, 1),
                "text": text or "（没有返回内容）"}
    except Exception as e:
        return {"name": role["name"], "focus": role["focus"], "ok": False,
                "secs": round(time.time() - t0, 1), "text": "参谋执行失败：%s" % e}


def run(goal, roles, context, chat_fn, model, cancel=None, max_workers=MAX_WORKERS,
        timeout=180):
    """并行跑所有参谋，返回 (items, wall_seconds)。单个失败不影响其它。"""
    roles = _norm_roles(roles)
    if not roles:
        roles = [{"name": "方案", "focus": "给出最可行的做法"},
                 {"name": "反方", "focus": "挑毛病，指出最可能失败的地方"},
                 {"name": "风险", "focus": "列出风险、成本与前置条件"}]
    t0 = time.time()
    items = []
    workers = max(1, min(int(max_workers or MAX_WORKERS), MAX_WORKERS, len(roles)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(_one, r, goal, context, chat_fn, model, cancel, timeout)
                for r in roles]
        try:
            for f in concurrent.futures.as_completed(futs, timeout=timeout + 30):
                try:
                    items.append(f.result())
                except Exception as e:
                    items.append({"name": "参谋", "focus": "", "ok": False,
                                  "secs": 0, "text": "参谋执行失败：%s" % e})
        except concurrent.futures.TimeoutError:
            done = {x["name"] for x in items}
            for r in roles:
                if r["name"] not in done:
                    items.append({"name": r["name"], "focus": r["focus"], "ok": False,
                                  "secs": timeout, "text": "参谋超时（%d 秒）" % timeout})
    order = {r["name"]: i for i, r in enumerate(roles)}
    items.sort(key=lambda x: order.get(x["name"], 99))
    return items, round(time.time() - t0, 1)


def render(items, wall):
    ok = sum(1 for x in items if x.get("ok"))
    lines = ["【蜂群结果：%d/%d 成功，并行耗时 %.1fs】" % (ok, len(items), wall)]
    for x in items:
        lines.append("\n## %s（%.1fs）\n%s" % (x["name"], x.get("secs", 0), x["text"]))
    lines.append("\n【下一步】以上是各参谋的独立结论，请你自己判断、合并，再动手；"
                 "不要直接把某一位的结论当最终答案。")
    return "\n".join(lines)