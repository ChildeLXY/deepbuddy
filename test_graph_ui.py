# -*- coding: utf-8 -*-
"""执行图谱前端冒烟测试（Playwright 无头，不弹窗）"""
import sys

from playwright.sync_api import sync_playwright

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


with sync_playwright() as p:
    b = p.chromium.launch(headless=True)
    pg = b.new_page(viewport={"width": 1280, "height": 820})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto("file:///D:/DeepBuddy/ui.html")
    pg.wait_for_timeout(900)

    pg.evaluate("gvOpen()")
    pg.wait_for_timeout(150)
    check("图谱弹窗打开", pg.evaluate("document.getElementById('graphModal').classList.contains('on')"))

    pg.evaluate("""
      gvOnEvent({kind:'tool',tool:'grep',args:'pattern=foo',step:1,t:'10:00:01'});
      gvOnEvent({kind:'result',tool:'grep',text:'3 处命中',step:1,t:'10:00:02'});
      gvOnEvent({kind:'tool',tool:'read_file',args:'D:/a.py',step:2,t:'10:00:03'});
      gvOnEvent({kind:'tool',tool:'edit_file',args:'D:/a.py',step:2,t:'10:00:03'});
      gvOnEvent({kind:'result',tool:'edit_file',text:'已写入',step:2,t:'10:00:04'});
      gvOnEvent({kind:'workspace',files:12,changed:['a.py'],changed_n:1,removed:[],
                 removed_n:0,size_mb:0.4,root:'D:/work',ts:1});
      gvOnEvent({kind:'final',text:'改好了',step:2});
    """)
    pg.wait_for_timeout(250)

    n = pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length")
    check("节点数正确（根+2步+3工具+完成=7）", n == 7, n)
    check("工作区监控文案", "12 文件" in pg.inner_text("#gvMon"), pg.inner_text("#gvMon"))

    pg.click("#gvSvg [data-nid='n1']", force=True)
    pg.wait_for_timeout(150)
    side = pg.inner_text("#gvSide")
    check("点节点看参数", "pattern=foo" in side, side[:200])
    check("点节点看返回值", "3 处命中" in side, side[:200])

    pg.evaluate("gvToggleLayout()")
    pg.wait_for_timeout(200)
    check("切换网状布局", pg.inner_text("#gvLayoutBtn") == "分层", pg.inner_text("#gvLayoutBtn"))
    check("网状也有节点", pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length") == 7,
          pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length"))

    pg.evaluate("gvFit()")
    pg.wait_for_timeout(100)
    pg.evaluate("gvClose()")
    check("图谱可关闭", not pg.evaluate("document.getElementById('graphModal').classList.contains('on')"))

    # 蜂群节点
    pg.evaluate("gvOpen()")
    pg.evaluate("""
      gvOnEvent({kind:'swarm',roles:[{name:'方案',focus:'给做法'},{name:'反方',focus:'挑毛病'}],
                 goal:'选型',step:3});
    """)
    pg.wait_for_timeout(150)
    check("蜂群分叉出两个节点",
          pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length") == 10,
          pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length"))
    check("蜂群节点有专用样式",
          pg.evaluate("document.querySelectorAll('#gvSvg .gnode.swarm').length") == 2,
          pg.evaluate("document.querySelectorAll('#gvSvg .gnode.swarm').length"))
    pg.evaluate("""
      gvOnEvent({kind:'swarm_result',seconds:4.2,items:[
        {name:'方案',ok:true,secs:4.1,tool_calls:2,text:'方案结论'},
        {name:'反方',ok:true,secs:3.9,tool_calls:1,text:'反方结论'}]});
      gvOnEvent({kind:'swarm_merge',seconds:2.1,text:'共识：先做 A；冲突：无；建议：今天动手。',step:3});
      gvSelect('n4');
    """)
    pg.wait_for_timeout(150)
    check("蜂群结论能点开", "方案结论" in pg.inner_text("#gvSide"), pg.inner_text("#gvSide")[:200])

    check("汇总裁决节点出现",
          pg.evaluate("document.querySelectorAll('#gvSvg .gnode.merge').length") == 1,
          pg.evaluate("document.querySelectorAll('#gvSvg .gnode.merge').length"))
    check("节点总数含裁决（根+3步+3工具+2参谋+裁决+完成=11）",
          pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length") == 11,
          pg.evaluate("document.querySelectorAll('#gvSvg [data-nid]').length"))
    pg.evaluate("""
      const m=document.querySelector('#gvSvg .gnode.merge');
      gvSelect(m.getAttribute('data-nid'));
    """)
    pg.wait_for_timeout(120)
    check("裁决节点能点开", "共识：先做 A" in pg.inner_text("#gvSide"),
          pg.inner_text("#gvSide")[:240])

    bad = [e for e in errs if "gv" in e.lower() or "graph" in e.lower()]
    check("无图谱相关 JS 异常", not bad, bad[:3])
    b.close()

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
print("页面其它异常（启动期，非图谱）：", errs[:3])
sys.exit(1 if FAIL else 0)