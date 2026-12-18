# -*- coding: utf-8 -*-
"""v1.4.0-preview Runtime 2.0 / Artifact Store / 预算成本 / 蜂群 5.0 预览回归测试。"""
import json
import os
import shutil
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import runtime as rt

OK, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        OK.append(name)
        print("  [PASS]", name)
    else:
        FAIL.append(name)
        print("  [FAIL]", name, "::", str(detail)[:400])


tmp = tempfile.mkdtemp(prefix="db_rt_test_")
rt.configure(os.path.join(tmp, "runtime"))
try:
    # ---------- 1. Run 生命周期 + 统一事件信封 ----------
    rid = "abc123def456"
    meta = rt.start_run(rid, user_text="检查项目并重构架构", model="deepseek-v4", mode="agent",
                        expert="coder", workspace="D:/work", route=rt.swarm_route("检查项目并重构架构"))
    check("start_run 创建运行记录", meta["run_id"] == rid and meta["status"] == "running" and meta["schema"] == 1, meta)
    ev1 = rt.append_event(rid, {"kind": "user", "text": "你好", "t": "12:00:00"})
    ev2 = rt.append_event(rid, {"kind": "tool", "tool": "read_file", "args": "{\"path\":\"a.py\"}", "step": 1})
    ev3 = rt.append_event(rid, {"kind": "think_delta", "text": "思考增量"})
    ev4 = rt.append_event(rid, {"kind": "result", "tool": "read_file", "text": "ok", "step": 1})
    check("事件带 seq/run_id/ts/time/kind 信封",
          ev1.get("seq") == 1 and ev2.get("seq") == 2 and ev4.get("seq") == 3
          and ev2.get("run_id") == rid and isinstance(ev2.get("ts"), float) and ev2.get("kind") == "tool", ev2)
    check("think_delta 不落事件流", ev3 is None, ev3)
    check("事件流 JSONL 持久化", len(rt.read_events(rid)) == 3 and rt.count_events(rid) == 3, rt.read_events(rid))

    # ---------- 2. Artifact Store ----------
    p1 = os.path.join(tmp, "report.md")
    with open(p1, "w", encoding="utf-8") as f:
        f.write("任务报告内容")
    rt.append_event(rid, {"kind": "artifact", "path": p1, "name": "report.md"})
    art_text = rt.save_text_artifact(rid, "read_file", "很长的工具输出" * 100)
    arts = rt.list_artifacts(rid)
    check("artifact 事件自动登记产物索引", any(a["path"] == p1 and a["name"] == "report.md" for a in arts), arts)
    check("Artifact Store 落盘完整文本并登记", bool(art_text) and os.path.isfile(art_text["path"])
          and art_text["kind"] == "text" and "很长的工具输出" in open(art_text["path"], encoding="utf-8").read(), art_text)
    check("产物索引跨运行查询", any(a["path"] == p1 for a in rt.list_artifacts("")), rt.list_artifacts(""))

    # ---------- 3. 检查点 / 断点恢复 / 正常结束 ----------
    msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "任务"}]
    check("保存检查点", rt.save_checkpoint(rid, msgs, 5, model="deepseek-v4", title="检查"))
    ck = rt.load_checkpoint(rid)
    check("读取检查点含完整消息与步号", ck and ck["step"] == 5 and len(ck["messages"]) == 2, ck)
    check("元数据记录 checkpoint 可用", rt.get_run(rid)["checkpoint"]["available"] is True, rt.get_run(rid))
    done = rt.finish_run(rid, "done", final_text="完成")
    check("finish_run 记录状态/耗时/可恢复", done["status"] == "done" and done["duration_secs"] >= 0 and done["resumable"] is True, done)

    # ---------- 4. Token / 缓存 / 费用 / 预算 ----------
    rt.set_budget({"max_tokens": 1000, "max_cost_usd": 1.0, "max_wall_secs": 600,
                   "prices": {"default": {"input_per_m": 2.0, "cached_input_per_m": 0.5, "output_per_m": 4.0}},
                   "swarm_worker_model": "fast-mini"})
    rid2 = "runbudget001"
    rt.start_run(rid2, user_text="预算测试", model="m", mode="agent", expert="general", workspace=tmp)
    rt.update_usage(rid2, {"calls": 3, "prompt_tokens": 800, "cached_tokens": 400, "completion_tokens": 100}, model="m")
    m2 = rt.get_run(rid2)
    check("Token / 缓存命中率统计", m2["tokens"]["total_tokens"] == 900 and m2["tokens"]["cache_hit_pct"] == 50.0, m2["tokens"])
    # 400*2/1e6 + 400*0.5/1e6 + 100*4/1e6 = 0.0008+0.0002+0.0004=0.0014
    check("按单价估算费用含缓存折扣", abs(m2["cost"]["estimated"] - 0.0014) < 1e-9 and m2["cost"]["pricing_configured"] is True, m2["cost"])
    check("预算进度计算", m2["budget"]["used_tokens"] == 900 and m2["budget"]["pct"] == 90.0 and m2["budget"]["over"] is False, m2["budget"])
    rt.update_usage(rid2, {"calls": 4, "prompt_tokens": 1200, "cached_tokens": 400, "completion_tokens": 100}, model="m")
    check("超出预算标记 over", rt.get_run(rid2)["budget"]["over"] is True, rt.get_run(rid2)["budget"])
    bs = rt.budget_summary()
    check("全局预算汇总", bs["summary"]["runs"] == 2 and bs["summary"]["total_tokens"] == 1300
          and bs["summary"]["pricing_configured"] is True, bs["summary"])

    # ---------- 5. 归档 / 恢复中断 / 删除 ----------
    rt.finish_run(rid2, "cancelled")
    rt.start_run(rid2, user_text="同会话第二轮", model="m", mode="agent", expert="general", workspace=tmp)
    runs_now = rt.list_runs(50, "", "")
    check("同会话再次执行会归档上一轮并保留历史",
          len(runs_now) == 3 and any(x["run_id"].startswith(rid2 + "-") for x in runs_now), [x["run_id"] for x in runs_now])

    rid3 = "interrupted01"
    rt.start_run(rid3, user_text="会中断的任务", model="m", mode="long", expert="general", workspace=tmp)
    rt.save_checkpoint(rid3, [{"role": "user", "content": "x"}], 7, model="m")
    changed = rt.recover_interrupted()
    m3 = rt.get_run(rid3)
    check("启动恢复把 running 标为 interrupted 且可恢复",
          rid3 in changed and m3["status"] == "interrupted" and m3["resumable"] is True, m3)
    check("删除非运行记录", rt.delete_run(rid3) is True and rt.get_run(rid3) is None)
    rt.start_run("busy000001", user_text="运行中", model="m", mode="agent", expert="general", workspace=tmp)
    check("运行中的记录禁止删除", rt.delete_run("busy000001") is False)
    rt.finish_run("busy000001", "cancelled")

    # ---------- 6. 蜂群 5.0 预览：自适应路由 + 模型分级 ----------
    solo = rt.swarm_route("帮我翻译一句话")
    swarm = rt.swarm_route("重构整个项目架构，调研多文件实现并做交叉验证与测试审计", "D:\\proj\\a.rs")
    check("简单任务路由 solo", solo["decision"] == "solo" and solo["suggested_workers"] == 1, solo)
    check("复杂任务路由 swarm 且给出 2-4 个 worker",
          swarm["decision"] == "swarm" and 2 <= swarm["suggested_workers"] <= 4, swarm)
    check("模型分级读取轻量模型配置",
          solo["tiering"]["enabled"] is True and solo["tiering"]["worker"] == "fast-mini"
          and solo["tiering"]["planner"] == "main" and solo["tiering"]["audit"] == "main", solo["tiering"])
    rt.set_budget({"swarm_adaptive": False})
    check("关闭自适应后始终 swarm", rt.swarm_route("翻译一句话")["decision"] == "swarm")
    rt.set_budget({"swarm_adaptive": True, "swarm_worker_model": ""})

    # ---------- 7. 标准版集成：_emit / checkpoint / swarm.run 模型分级 ----------
    import swarm as swarm_mod
    _saved_out, _saved_err = sys.stdout, sys.stderr
    import deepbuddy as db
    sys.stdout, sys.stderr = _saved_out, _saved_err
    # 隔离运行时目录，避免测试污染真实运行记录
    db.rt_runtime.configure(os.path.join(tmp, "runtime_db"))
    tid = db._new_task()
    db.rt_runtime.start_run(tid, user_text="集成测试", model="main-m", mode="agent", expert="general", workspace=tmp)
    db._TL.tid = tid
    db.TASKS[tid]["step"] = 2
    db._emit(tid, "status", text="测试状态")
    db._emit(tid, "final", text="完成")
    evs = db.rt_runtime.read_events(tid)
    check("标准版 _emit 写入 Runtime 事件流",
          len(evs) == 2 and evs[0]["kind"] == "status" and evs[0]["seq"] == 1 and evs[1]["kind"] == "final", evs)
    db._maybe_long_checkpoint(tid, [{"role": "user", "content": "x"}], 5, time.time() + 60, "main-m", "agent", 1200)
    check("普通模式也会写 Runtime 检查点", db.rt_runtime.load_checkpoint(tid)["step"] == 5, db.rt_runtime.get_run(tid))
    meta_ev = db._new_task()
    with db._LOCK:
        db.TASKS[meta_ev]["step"] = 1
    db.TASKS[meta_ev]["mode"] = "agent"
    db._TL.tid = meta_ev
    db._emit(meta_ev, "artifact", path=p1, name="report.md")
    check("标准版 artifact 事件进入产物索引",
          any(a["path"] == p1 for a in db.rt_runtime.list_artifacts(meta_ev)), db.rt_runtime.list_artifacts(meta_ev))

    # Api.runtime_* 接口
    api = db.Api()
    rr = api.runtime_runs()
    check("Api.runtime_runs 返回列表", rr.get("ok") and any(x["run_id"] == tid for x in rr["runs"]), rr)
    rd = api.runtime_run(tid)
    check("Api.runtime_run 返回详情与事件", rd.get("ok") and rd["run"]["run_id"] == tid and len(rd["events"]) >= 2, rd)
    rp = api.runtime_replay(tid, 0, 1)
    check("Api.runtime_replay 分页", rp.get("ok") and len(rp["events"]) == 1 and rp["events"][0]["seq"] == 1, rp)
    bset = api.runtime_budget_set({"max_tokens": 5000, "prices": {"default": {"input_per_m": 1, "cached_input_per_m": 0.1, "output_per_m": 2}}})
    check("Api.runtime_budget_set 保存配置", bset.get("ok") and bset["budget"]["max_tokens"] == 5000, bset)
    bget = api.runtime_budget()
    check("Api.runtime_budget 返回配置与汇总", bget.get("ok") and bget["budget"]["max_tokens"] == 5000, bget)

    # tool_swarm 自适应路由：无显式角色 + 简单目标 → 不启动蜂群、不调用模型
    tid_s = db._new_task()
    db.rt_runtime.start_run(tid_s, user_text="翻译一句话", model="main-m", mode="agent", expert="general", workspace=tmp)
    db.TASKS[tid_s]["mode"] = "agent"
    db._TL.tid = tid_s
    db._TOOL_CTX.tid = tid_s
    old_chat = db.chat
    called = {"n": 0}
    db.chat = lambda **kw: (called.__setitem__("n", called["n"] + 1) or {"content": "x", "tool_calls": []})
    try:
        out = db.tool_swarm({"goal": "翻译一句话"})
    finally:
        db.chat = old_chat
    check("蜂群 5.0 简单目标路由直干且零模型调用",
          "自适应路由" in out and called["n"] == 0, (out, called))
    check("路由事件写入事件流", any(e["kind"] == "route" and e.get("decision") == "solo"
                                    for e in db.rt_runtime.read_events(tid_s)), db.rt_runtime.read_events(tid_s))

    # swarm.run 模型分级：worker 用轻量模型，merge/audit 用主模型
    seen_models = []

    def fake_chat(messages, model, cancel, timeout, tools=None):
        seen_models.append(model)
        sys_txt = str(messages[0].get("content") or "") if messages else ""
        if "汇总裁决" in sys_txt:
            return {"content": "### 结论\n完成", "tool_calls": []}
        if "质量审计" in sys_txt or "只读核对" in sys_txt:
            return {"content": "审计通过\n置信度：高", "tool_calls": []}
        return {"content": "子任务完成", "tool_calls": []}

    roles = swarm_mod._norm_roles([{"name": "甲", "focus": "任务一"}, {"name": "乙", "focus": "任务二"}])
    items, wall, merged, msec = swarm_mod.run("重构多文件项目", roles, "", fake_chat, "MAIN-MODEL",
                                               tool_fn=None, schema=None, root=tmp,
                                               merge=True, mode="work", verify=False,
                                               worker_model="FAST-MODEL")
    check("蜂群 5.0 模型分级：worker 用轻量模型",
          len(items) == 2 and seen_models.count("FAST-MODEL") == 2 and "MAIN-MODEL" in seen_models, seen_models)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)