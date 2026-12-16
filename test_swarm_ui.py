# -*- coding: utf-8 -*-
"""蜂群子 Agent 面板 UI 测试（Playwright 无头）"""
import sys

from playwright.sync_api import sync_playwright

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_page(viewport={"width": 1280, "height": 900})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto("file:///D:/DeepBuddy/ui.html")
    pg.wait_for_timeout(700)

    pg.evaluate("""
      const box=document.getElementById('steps'); box.innerHTML='';
      pushSwarmStart({
        roles:[
          {id:'a1',name:'代码子Agent',focus:'修改首页版本号',icon:'code',mode:'work'},
          {id:'a2',name:'验证子Agent',focus:'运行测试验证',icon:'review',mode:'work'}
        ],
        goal:'升级首页到 v1.3.1 并验证', mode:'work', max_workers:2
      });
      pushSwarmAgentStart({id:'a1',name:'代码子Agent'});
      pushSwarmAgentStart({id:'a2',name:'验证子Agent'});
      pushSwarmAgentStep({id:'a1',name:'代码子Agent',step_id:'a1-m1',phase:'model',
                          round:1,note:'决定调用 write_file',preview:'',ok:true,secs:0.4});
      pushSwarmAgentStep({id:'a1',name:'代码子Agent',step_id:'a1-t1',phase:'start',
                          tool:'write_file',args:'path=index.html',args_detail:'path: index.html'});
      pushSwarmAgentStep({id:'a1',name:'代码子Agent',step_id:'a1-t1',phase:'done',
                          tool:'write_file',args:'path=index.html',args_detail:'path: index.html',
                          ok:true,secs:0.5,preview:'已写入 12 字符 → index.html',path:'index.html'});
      pushSwarmAgentStep({id:'a2',name:'验证子Agent',step_id:'a2-t1',phase:'start',
                          tool:'run_python',args:'code=print(1)',args_detail:'code: print(1)'});
      pushSwarmAgentStep({id:'a2',name:'验证子Agent',step_id:'a2-t1',phase:'done',
                          tool:'run_python',args:'code=print(1)',args_detail:'code: print(1)',
                          ok:true,secs:0.2,preview:'1'});
      pushSwarmAgentDone({id:'a1',name:'代码子Agent',ok:true,secs:1.2,tool_calls:1,
                          model_rounds:2,changed_files:['index.html'],start_offset:0,
                          end_offset:1.2,text:'已改 index.html',steps:[]});
      pushSwarmAgentDone({id:'a2',name:'验证子Agent',ok:true,secs:0.9,tool_calls:1,
                          model_rounds:1,changed_files:[],start_offset:0.1,
                          end_offset:0.9,text:'验证通过',steps:[]});
      pushSwarmResult({seconds:1.3,items:[
        {id:'a1',name:'代码子Agent',ok:true,secs:1.2,tool_calls:1,model_rounds:2,
         changed_files:['index.html'],start_offset:0,end_offset:1.2,text:'已改 index.html',steps:[]},
        {id:'a2',name:'验证子Agent',ok:true,secs:0.9,tool_calls:1,model_rounds:1,
         changed_files:[],start_offset:0.1,end_offset:0.9,text:'验证通过',steps:[]}
      ]});
      pushSwarmMerge({seconds:0.4,text:'共识：已改完并通过验证。'});
    """)
    pg.wait_for_timeout(200)

    title = pg.inner_text(".swarm-h b")
    check("蜂群标题显示并发子 Agent", "并发子 Agent" in title, title)
    cnt = pg.inner_text(".sh-cnt")
    check("头部显示子 Agent 数量与完成数", "2 个子 Agent" in cnt and "完成 2/2" in cnt, cnt)
    check("渲染两个子 Agent", pg.evaluate("document.querySelectorAll('.swarm-role').length") == 2,
          pg.evaluate("document.querySelectorAll('.swarm-role').length"))
    check("每个子 Agent 都有可点图标",
          pg.evaluate("document.querySelectorAll('.swarm-role .sa-ico').length") == 2)
    check("默认不展开明细",
          pg.evaluate("document.querySelectorAll('.swarm-role.open').length") == 0)

    # 点第一个子 Agent 的小图标展开详情
    pg.click('.swarm-role[data-aid="a1"] .sa-ico')
    pg.wait_for_timeout(150)
    check("点小图标展开子 Agent 详情",
          pg.evaluate("document.querySelector('.swarm-role[data-aid=\"a1\"]').classList.contains('open')"))
    detail = pg.inner_text('.swarm-role[data-aid="a1"] .sa-detail')
    check("详情含执行统计", "耗时" in detail and "模型" in detail and "工具" in detail, detail[:200])
    check("详情含改动文件", "index.html" in detail, detail[:200])
    check("详情含子 Agent 输出", "已改 index.html" in pg.inner_text('.swarm-role[data-aid="a1"] .sa-out'))
    check("详情时间轴有条目",
          pg.evaluate("document.querySelectorAll('.swarm-role[data-aid=\"a1\"] .sa-step').length") == 2,
          pg.evaluate("document.querySelectorAll('.swarm-role[data-aid=\"a1\"] .sa-step').length"))

    # 每个步骤小图标都能展开看参数/结果
    pg.click('.swarm-role[data-aid="a1"] .sa-step:nth-child(1) .sa-step-ico')
    pg.wait_for_timeout(100)
    s1 = pg.inner_text('.swarm-role[data-aid="a1"] .sa-step:nth-child(1) .sa-step-detail')
    check("模型步骤可展开", "决定调用 write_file" in s1, s1[:200])
    pg.click('.swarm-role[data-aid="a1"] .sa-step:nth-child(2) .sa-step-ico')
    pg.wait_for_timeout(100)
    s2 = pg.inner_text('.swarm-role[data-aid="a1"] .sa-step:nth-child(2) .sa-step-detail')
    check("工具步骤展开含参数", "path: index.html" in s2, s2[:200])
    check("工具步骤展开含结果", "已写入 12 字符" in s2, s2[:200])

    # 第二个子 Agent 也能独立展开
    pg.click('.swarm-role[data-aid="a2"] .sa-ico')
    pg.wait_for_timeout(100)
    check("第二个子 Agent 可展开",
          pg.evaluate("document.querySelector('.swarm-role[data-aid=\"a2\"]').classList.contains('open')"))
    check("第二个子 Agent 输出正确", "验证通过" in pg.inner_text('.swarm-role[data-aid="a2"] .sa-out'))
    check("并发时间条有宽度",
          pg.evaluate("parseFloat(document.querySelector('.swarm-role[data-aid=\"a1\"] .sa-bar i').style.width)>0"))

    # 汇总裁决折叠
    check("汇总裁决显示", "共识" in pg.inner_text(".swarm-merge-txt"))
    pg.click(".swarm-merge-h")
    pg.wait_for_timeout(80)
    check("汇总裁决可折叠", pg.evaluate("document.querySelector('.swarm-merge').classList.contains('closed')"))

    # 图谱侧栏的子 Agent 详情
    pg.evaluate("""
      gvReset(); gvOpen();
      gvOnEvent({kind:'swarm',roles:[{id:'a1',name:'代码子Agent',focus:'修改首页',icon:'code'}],
                 goal:'升级首页',mode:'work',step:1});
      gvOnEvent({kind:'swarm_agent_step',id:'a1',name:'代码子Agent',step_id:'a1-t1',
                 phase:'done',tool:'write_file',args:'path=index.html',args_detail:'path: index.html',
                 ok:true,secs:0.5,preview:'已写入',paths:['index.html']});
      gvOnEvent({kind:'swarm_agent_done',id:'a1',name:'代码子Agent',ok:true,secs:1.2,
                 tool_calls:1,model_rounds:2,changed_files:['index.html'],
                 start_offset:0,end_offset:1.2,text:'已改 index.html',steps:[]});
    """)
    pg.wait_for_timeout(150)
    pg.evaluate("gvSelect(document.querySelector('#gvSvg .gnode.swarm').getAttribute('data-nid'))")
    pg.wait_for_timeout(100)
    gs = pg.inner_text("#gvSide")
    check("图谱侧栏显示子 Agent 职责", "子 Agent 职责" in gs, gs[:200])
    check("图谱侧栏显示改动文件", "index.html" in gs, gs[:200])
    check("图谱侧栏显示执行明细", "执行明细" in gs and "write_file" in gs, gs[:300])
    check("图谱侧栏显示最终输出", "已改 index.html" in gs, gs[:300])

    check("无 JS 异常", not errs, errs[:3])
    b.close()

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)