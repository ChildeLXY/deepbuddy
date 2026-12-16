# -*- coding: utf-8 -*-
"""V1.3.2 v4 回归：上下文架构新 API + 蜂群规划/依赖波次/审计 + 液态玻璃/Markdown/图谱"""
import os
import sys
import time

sys.path.insert(0, r"D:\DeepBuddy")
import ctx_budget as cb
import swarm

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name +
          (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------- 上下文管理架构 ----------
roles = swarm._norm_roles([
    {"name": "执行", "focus": "改代码", "icon": "code", "depends_on": ["调研"]},
    {"name": "调研", "focus": "查资料", "depends_on": []},
    {"name": "验证", "focus": "跑测试", "depends_on": ["a1", "不存在"]},
])
by_name = {r["name"]: r for r in roles}
check("depends_on 名字解析成稳定 id", by_name["执行"]["depends_on"] == [by_name["调研"]["id"]],
      by_name)
check("depends_on id 解析且忽略未知依赖",
      by_name["验证"]["depends_on"] == [by_name["执行"]["id"]], by_name["验证"])
check("未知 icon 自动推断", by_name["执行"]["icon"] == "code" and by_name["验证"]["icon"] == "review")

waves = swarm.plan_levels(roles)
ids = [[r["name"] for r in w] for w in waves]
check("DAG 拓扑分成三波", len(waves) == 3 and ids == [["调研"], ["执行"], ["验证"]], ids)
cyc = swarm._norm_roles([{"name": "甲", "depends_on": ["乙"]},
                         {"name": "乙", "depends_on": ["甲"]}])
try:
    cw = swarm.plan_levels(cyc)
    check("依赖成环不会死循环", sum(len(w) for w in cw) == 2, cw)
except Exception as e:
    check("依赖成环不会死循环", False, e)

plan = swarm._parse_plan("""```json
[{"name":"执行","focus":"写代码","icon":"code","mode":"work","depends_on":[]},
 {"name":"验证","focus":"跑测试","icon":"review","mode":"work","depends_on":["执行"]}]
```""")
check("规划器输出 JSON 容错解析", plan and len(plan) == 2 and plan[1]["depends_on"] == ["a1"],
      plan)
check("规划单角色被拒绝", swarm._parse_plan('[{"name":"唯一"}]') is None)
check("置信度解析", swarm._confidence_of("结论…\n置信度：高") == "high" and
      swarm._confidence_of("置信度: 低") == "low" and swarm._confidence_of("没有") == "")

# 依赖波次执行 + 质量审计事件
events = []
seen_roles = []


def fake_chat(messages, model, cancel, timeout, tools=None):
    sysmsg = messages[0]["content"]
    if sysmsg.startswith("你是蜂群汇总裁决"):
        return {"content": "### 结论\n**通过**\n\n### 下一步\n- 交付", "tool_calls": []}
    if sysmsg.startswith("你是 DeepBuddy 蜂群的质量审计 Agent"):
        has_tool = any(m.get("role") == "tool" for m in messages)
        if not has_tool:
            return {"content": "", "tool_calls": [{
                "id": "aud1", "type": "function",
                "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'}}]}
        return {"content": "### 核对结论\n- 有证据\n\n置信度：高", "tool_calls": []}
    name = sysmsg.split("「")[1].split("」")[0]
    seen_roles.append(name)
    return {"content": "完成 %s\n置信度：中" % name, "tool_calls": []}


tool_names = []


def fake_tool(name, args):
    tool_names.append(name)
    return "a.txt 内容：ok"


sw_roles = [
    {"name": "执行", "focus": "改代码", "icon": "code"},
    {"name": "验证", "focus": "跑测试", "icon": "review", "depends_on": ["执行"]},
]
items, wall, merged, msec = swarm.run("目标", sw_roles, "ctx", fake_chat, "m",
                                      merge=True, mode="work", event_fn=events.append,
                                      tool_fn=fake_tool, verify=True)
kinds = [e.get("kind") for e in events]
check("run 仍返回四元组", isinstance(items, list) and len(items) == 2 and merged and msec >= 0)
check("按波次发出 swarm_wave", kinds.count("swarm_wave") == 2, kinds)
check("下游子 Agent 标为第 2 波", [x["wave"] for x in items] == [1, 2] and
      items[1]["wave_total"] == 2, [(x["name"], x["wave"]) for x in items])
w1 = next((e for e in events if e.get("kind") == "swarm_wave" and e.get("wave") == 1), {})
w2 = next((e for e in events if e.get("kind") == "swarm_wave" and e.get("wave") == 2), {})
check("波次 1 只放无依赖角色", w1.get("names") == ["执行"], w1)
check("波次 2 放下游角色", w2.get("names") == ["验证"], w2)
check("子 Agent 结果带置信度", items[0]["confidence"] == "medium", items[0])
check("审计事件实时流出且只读", "swarm_verify_start" in kinds and
      "swarm_verify_step" in kinds and "swarm_verify_done" in kinds and
      all(t in swarm.READ_TOOLS for t in tool_names), (kinds, tool_names))
audit_done = next((e for e in events if e.get("kind") == "swarm_verify_done"), {})
check("审计结果带置信度", audit_done.get("ok") and audit_done.get("confidence") == "high",
      audit_done)
check("render 含审计与裁决", "质量审计" in swarm.render(items, wall, merged, msec,
                                                audit=audit_done) and "汇总裁决" in
      swarm.render(items, wall, merged, msec, audit=audit_done))

# ---------- 上下文新 API ----------
msgs = [{"role": "system", "content": "sys"}]
for i in range(10):
    msgs.append({"role": "assistant", "content": "call", "tool_calls": [
        {"id": "c%d" % i, "type": "function",
         "function": {"name": "read_file", "arguments": '{"path":"f%d.txt"}' % i}}]})
    msgs.append({"role": "tool", "tool_call_id": "c%d" % i,
                 "content": ("开头-%d " % i) + ("中段" * 1800) + (" -结尾%d" % i)})
aged, n_aged, saved = cb.age_tool_results(msgs, keep_tail=2)
tail_tool = [m for m in aged if m.get("role") == "tool"][-1]
old_tool = [m for m in aged if m.get("role") == "tool"][0]
check("旧工具结果会老化", n_aged >= 1 and saved > 0, (n_aged, saved))
check("最近工具结果保持原文", "中段中段" in tail_tool["content"])
check("老化结果保留头尾与省略标记", "开头-0" in old_tool["content"] and
      "-结尾0" in old_tool["content"] and "旧工具结果已压缩" in old_tool["content"])

hist = []
for i in range(8):
    hist.append({"role": "user", "content": "用户问题 %d " % i + "细节" * 350})
    hist.append({"role": "assistant", "content": "助手回答 %d " % i + "内容" * 350})
small = cb.compact_history(hist, max_tokens=500, keep_turns=2)
check("多轮历史超预算会压缩", len(small) < len(hist) and
      small[0]["role"] == "user" and "更早对话摘要" in small[0]["content"], len(small))
check("历史压缩保留最近轮次原文", "用户问题 7" in small[-2]["content"] or
      "用户问题 7" in small[-1]["content"], small[-2:])
same = cb.compact_history([{"role": "user", "content": "hi"}], max_tokens=99999)
check("预算充足时历史原样返回", len(same) == 1 and same[0]["content"] == "hi")

mgr = cb.ContextManager("m", reserve_tokens=0)
prep = mgr.prepare([{"role": "system", "content": "sys"},
                    {"role": "user", "content": "hi"}], tools_tokens=10)
snap = mgr.snapshot()
check("ContextManager 返回可用消息与快照", len(prep) == 2 and snap["window"] > 0 and
      snap["budget"] > 0 and snap["messages"] == 2, snap)
bd = cb.usage_breakdown([{"role": "system", "content": "aaaa"},
                         {"role": "user", "content": "bbbb"},
                         {"role": "assistant", "content": "cccc"},
                         {"role": "tool", "content": "dddd"}])
check("usage_breakdown 按角色拆分", all(k in bd and bd[k] > 0 for k in
                                         ("system", "user", "assistant", "tool")), bd)

# ---------- UI：液态玻璃 + Markdown + 蜂群 v4 + 图谱 v4 ----------
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        pg = b.new_page(viewport={"width": 1440, "height": 980})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("file:///D:/DeepBuddy/ui.html")
        pg.wait_for_timeout(700)

        check("液态玻璃样式已注入", pg.evaluate(
            "!!document.getElementById('liquid-glass') && "
            "getComputedStyle(document.body).getPropertyValue('--glass-blur').trim() !== ''"))
        check("面板应用背板模糊", "blur" in pg.evaluate(
            "getComputedStyle(document.querySelector('.panel')).backdropFilter || "
            "getComputedStyle(document.querySelector('.panel')).webkitBackdropFilter || ''"))
        html = pg.evaluate("mdToHtml('**粗体** 与 `code`\\n\\n| A | B |\\n| --- | --- |\\n| 1 | 2 |')")
        check("Markdown 渲染粗体/代码/表格",
              "<strong>粗体</strong>" in html and "<code>code</code>" in html and
              "<table>" in html, html)
        xss = pg.evaluate("mdToHtml('<img src=x onerror=alert(1)> **ok**')")
        check("Markdown 渲染先转义防 XSS", "<img" not in xss and "&lt;img" in xss, xss)

        pg.evaluate("""
          document.getElementById('steps').innerHTML='';
          pushSwarmStart({
            roles:[
              {id:'a1',name:'执行',focus:'改代码',icon:'code',mode:'work',depends_on:[],wave:1,wave_total:2},
              {id:'a2',name:'验证',focus:'跑测试',icon:'review',mode:'work',depends_on:['a1'],wave:2,wave_total:2}
            ],
            goal:'升级 v1.3.2', mode:'work', max_workers:2, verify:true, merge:true,
            planner:true, waves:2
          });
          pushSwarmWave({wave:1,total:2,names:['执行']});
          pushSwarmAgentStart({id:'a1',name:'执行',wave:1,depends_on:[]});
          pushSwarmAgentDone({id:'a1',name:'执行',ok:true,secs:1.1,tool_calls:1,
            model_rounds:2,changed_files:['a.py'],confidence:'medium',wave:1,
            wave_total:2,text:'完成 **修改**',steps:[]});
          pushSwarmWave({wave:2,total:2,names:['验证']});
          pushSwarmAgentStart({id:'a2',name:'验证',wave:2,depends_on:['a1']});
          pushSwarmVerifyStart({});
          pushSwarmVerifyStep({phase:'model',note:'审阅证据'});
          pushSwarmVerifyStep({phase:'start',tool:'read_file',args:'path=a.py'});
          pushSwarmVerifyStep({phase:'done',tool:'read_file',ok:true,secs:0.2,preview:'ok'});
          pushSwarmVerifyDone({ok:true,secs:0.6,tool_calls:1,confidence:'high',
            text:'### 核对结论\\n- **有证据**'});
          pushSwarmResult({seconds:1.8,items:[
            {id:'a1',name:'执行',ok:true,secs:1.1,tool_calls:1,model_rounds:2,
             changed_files:['a.py'],confidence:'medium',wave:1,wave_total:2,
             start_offset:0,end_offset:1.1,text:'完成 **修改**',steps:[]},
            {id:'a2',name:'验证',ok:true,secs:0.9,tool_calls:1,model_rounds:2,
             changed_files:[],confidence:'high',depends_on:['a1'],wave:2,wave_total:2,
             start_offset:1.1,end_offset:1.8,text:'通过\\n置信度：高',steps:[]}
          ]});
          pushSwarmMerge({seconds:0.4,text:'### 结论\\n**已交付**\\n\\n### 下一步\\n- 发布'});
        """)
        pg.wait_for_timeout(250)
        check("蜂群卡片显示波次流水线",
              pg.evaluate("document.querySelectorAll('.swarm-pipe-step').length") >= 4 and
              "波次 2" in pg.inner_text(".swarm-pipeline"))
        check("子 Agent 显示上游依赖 chip",
              "上游 执行" in pg.inner_text('.swarm-role[data-aid="a2"] .swarm-role-deps'))
        check("子 Agent 显示置信度", "置信度 中" in pg.inner_text(
            '.swarm-role[data-aid="a1"] .sa-stats'))
        check("质量审计卡片出现且 Markdown 渲染", pg.evaluate(
            "!!document.querySelector('.swarm-audit')") and
            pg.evaluate("!!document.querySelector('.swarm-audit-out strong')") and
            "有证据" in pg.inner_text(".swarm-audit-out"))
        check("汇总裁决渲染 Markdown", pg.evaluate("!!document.querySelector('.swarm-merge-txt strong')"))
        check("子 Agent 输出渲染 Markdown", pg.evaluate(
            "!!document.querySelector('.swarm-role[data-aid=\"a1\"] .sa-out strong')"))
        check("蜂群头部含波次/审计/置信度状态",
              ("波次" in pg.inner_text(".sh-cnt") or "2 波次" in pg.inner_text(".swarm-goal")) and
              "已审计" in pg.inner_text(".sh-cnt"))

        pg.evaluate("""
          gvReset(); gvOpen();
          gvOnEvent({kind:'swarm', step:1, waves:2, verify:true, goal:'升级',
            roles:[
              {id:'a1',name:'执行',focus:'改代码',icon:'code',depends_on:[],wave:1,wave_total:2},
              {id:'a2',name:'验证',focus:'跑测试',icon:'review',depends_on:['a1'],wave:2,wave_total:2}
            ]});
          gvOnEvent({kind:'swarm_agent_start',id:'a1',name:'执行',wave:1,depends_on:[]});
          gvOnEvent({kind:'swarm_agent_start',id:'a2',name:'验证',wave:2,depends_on:['a1']});
          gvOnEvent({kind:'swarm_agent_done',id:'a1',name:'执行',ok:true,secs:1.2,
            tool_calls:1,changed_files:['a.py'],confidence:'medium',wave:1,wave_total:2,
            text:'完成',steps:[]});
          gvOnEvent({kind:'swarm_verify_start',step:1,t:'12:00:01'});
          gvOnEvent({kind:'swarm_verify_step',step:1,phase:'model',note:'核对证据'});
          gvOnEvent({kind:'swarm_verify_step',step:1,phase:'done',tool:'read_file',
            args:'path=a.py',ok:true,secs:0.2,preview:'ok'});
          gvOnEvent({kind:'swarm_verify_done',step:1,ok:true,secs:0.7,tool_calls:1,
            confidence:'high',text:'### 核对结论\\n- **有证据**',steps:[]});
          gvOnEvent({kind:'swarm_merge',step:1,seconds:0.5,
            text:'### 结论\\n**通过**\\n\\n### 下一步\\n- 发布'});
          gvOnEvent({kind:'final',step:1,text:'## 最终答复\\n**已完成** `v1.3.2`\\n\\n- 列表项'});
        """)
        pg.wait_for_timeout(250)
        check("图谱新增质量审计节点", pg.evaluate(
            "document.querySelectorAll('#gvSvg .gnode.audit').length") == 1)
        check("图谱画出依赖边", pg.evaluate(
            "document.querySelectorAll('#gvSvg path.gedge.dep').length") >= 1)
        check("图谱节点显示波次", "波次 2/2" in pg.evaluate(
            "document.getElementById('gvSvg').textContent"))
        check("图谱总节点更丰富", pg.evaluate("GV.tools.length") == 4,
              pg.evaluate("GV.tools.length"))

        pg.evaluate("gvSelect('__fin')")
        pg.wait_for_timeout(120)
        side = pg.inner_text("#gvSide")
        check("图谱最终答复渲染 Markdown 且不截断",
              pg.evaluate("!!document.querySelector('#gvSide .gv-md strong')") and
              "**" not in side and "列表项" in side, side[:300])
        pg.evaluate("gvSelect(GV.audit.id)")
        pg.wait_for_timeout(120)
        check("图谱审计节点侧栏渲染 Markdown 与明细",
              pg.evaluate("!!document.querySelector('#gvSide .gv-md strong')") and
              "核对明细" in pg.inner_text("#gvSide"), pg.inner_text("#gvSide")[:300])
        pg.evaluate("gvSelect(GV.tools.find(t=>t.merge).id)")
        pg.wait_for_timeout(120)
        check("图谱裁决节点渲染 Markdown",
              pg.evaluate("!!document.querySelector('#gvSide .gv-md strong')") and
              "发布" in pg.inner_text("#gvSide"))
        pg.screenshot(path=r"D:\DeepBuddy\_v132_v4_graph.png", full_page=False)
        check("全程无 JS 异常", not errs, errs[:3])
        b.close()
except Exception as e:
    import traceback
    traceback.print_exc()
    check("Playwright UI 验收执行", False, e)

print("\n==== V1.3.2 v4 测试：%d passed, %d failed ====" % (len(OK), len(FAIL)))
if FAIL:
    print("失败项：", FAIL)
    sys.exit(1)