# -*- coding: utf-8 -*-
"""V1.3.1 追加需求 UI 测试（Playwright 无头）。

覆盖：右侧栏只放蜂群、对话内可折叠思考链卡（含历史回放）、
主板绑定二维码卡片、主题跟随系统与浅色压暗。
"""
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
    check("空状态已去掉做 PPT / 写代码这一排快捷入口",
          pg.evaluate("!document.querySelector('#empty .sugs') && document.querySelectorAll('#empty button').length===0"))

    # ---------- 1. 右侧栏只放蜂群 ----------
    pg.evaluate("""
      const box=document.getElementById('steps');
      box.innerHTML='<div class="empty-steps">蜂群待命中</div>';
      pushStep({kind:'thought', phase:'reasoning', text:'先想一想怎么做', t:'10:00:00'});
      pushStep({kind:'tool', tool:'read_file', args:'path=a.txt', t:'10:00:01'});
      pushStep({kind:'result', tool:'read_file', text:'hello', t:'10:00:02'});
      pushStep({kind:'error', text:'出错了', t:'10:00:03'});
    """)
    pg.wait_for_timeout(100)
    check("普通步骤不再往右栏渲染 .step",
          pg.evaluate("document.querySelectorAll('#steps .step').length") == 0,
          pg.evaluate("document.querySelectorAll('#steps .step').length"))
    check("右下角按钮标签为蜂群",
          "蜂群" in pg.inner_text("#btnPanel"), pg.inner_text("#btnPanel"))
    pg.evaluate("""
      pushSwarmStart({
        roles:[{id:'s1',name:'写代码',focus:'改页面',icon:'code',mode:'work'},
               {id:'s2',name:'做验证',focus:'跑测试',icon:'review',mode:'work'}],
        goal:'演示蜂群', mode:'work', max_workers:2
      });
      pushSwarmAgentStart({id:'s1',name:'写代码'});
      pushSwarmResult({seconds:1.0,items:[
        {id:'s1',name:'写代码',ok:true,secs:1.0,tool_calls:1,model_rounds:1,changed_files:[],text:'done',steps:[]},
        {id:'s2',name:'做验证',ok:true,secs:0.8,tool_calls:1,model_rounds:1,changed_files:[],text:'ok',steps:[]}
      ]});
    """)
    pg.wait_for_timeout(120)
    check("右栏能显示蜂群卡片",
          pg.evaluate("document.querySelectorAll('#steps .swarm-card, #steps .swarm').length") > 0,
          pg.evaluate("document.getElementById('steps').innerHTML.slice(0,180)"))

    # ---------- 2. 对话内思考链卡 ----------
    pg.evaluate("""
      traceReset(); CUR_SWARM=null;
      document.getElementById('steps').innerHTML='';
      thinkStart();
      thinkDelta('第一段思考：用户要深色和浅色都能看清，不能发白太亮。\\n');
      thinkDelta('第二段思考：把完整步骤列出来，再调用工具确认文件。');
      thinkEnd(1.4);
      toolRow({tool:'read_file', args:'path=ui.html'});
      toolResult({tool:'read_file', text:'文件内容 123 行'});
      traceEnd();
      const msg=addMsg('ai','最终回答：已经全部改好。');
      attachTraceToMsg(msg);
    """)
    pg.wait_for_timeout(120)
    check("AI 回复被 .ai-turn 包裹", pg.evaluate("document.querySelectorAll('.ai-turn').length") >= 1)
    check("思考链卡位于 AI 文本上方", pg.evaluate("""
      (function(){
        const t=document.querySelector('.ai-turn .trace'), m=document.querySelector('.ai-turn .msg.ai');
        return !!(t&&m&&(t.compareDocumentPosition(m)&Node.DOCUMENT_POSITION_FOLLOWING));
      })()
    """))
    check("当前思考链默认展开",
          pg.evaluate("!!document.querySelector('.ai-turn .trace') && !document.querySelector('.ai-turn .trace').classList.contains('collapsed')"))
    full = pg.inner_text(".ai-turn .trace-think-txt")
    check("思考内容完整未截断", "第一段思考" in full and "第二段思考" in full, full[:120])
    check("思考链卡有独立滚动样式", pg.evaluate("""
      (function(){
        const b=document.querySelector('.ai-turn .trace-body');
        if(!b) return false;
        const cs=getComputedStyle(b);
        return cs.overflowY==='auto' && cs.maxHeight!=='none';
      })()
    """))
    check("思考文本不嵌套滚动", pg.evaluate("""
      (function(){
        const t=document.querySelector('.ai-turn .trace-think-txt');
        if(!t) return false;
        const cs=getComputedStyle(t);
        return cs.maxHeight==='none' && cs.overflowY==='visible';
      })()
    """))
    check("思考链卡头部含用时与统计",
          "共用时" in pg.inner_text(".ai-turn .trace-title") and "工具 1 次" in pg.inner_text(".ai-turn .trace-meta"),
          pg.inner_text(".ai-turn .trace-head"))
    pg.click(".ai-turn .trace-head")
    pg.wait_for_timeout(80)
    check("点头部可收起思考链",
          pg.evaluate("document.querySelector('.ai-turn .trace').classList.contains('collapsed')"))
    pg.click(".ai-turn .trace-head")
    pg.wait_for_timeout(80)
    check("再点头部可展开思考链",
          pg.evaluate("!document.querySelector('.ai-turn .trace').classList.contains('collapsed')"))
    pg.click(".ai-turn .trace-tool .trace-line")
    pg.wait_for_timeout(80)
    td = pg.inner_text(".ai-turn .trace-tool .trace-detail")
    check("工具调用行可展开看参数", "path=ui.html" in td, td[:200])
    check("工具调用行可展开看结果", "文件内容 123 行" in td, td[:200])

    # ---------- 3. 历史回放思考链 ----------
    pg.evaluate("""
      window.__replayTr=buildReplayTrace([
        {kind:'think_start'}, {kind:'think_delta', text:'历史里的思考内容 A'},
        {kind:'think_end', secs:2}, {kind:'tool', tool:'grep', args:'pattern=abc'},
        {kind:'result', tool:'grep', text:'命中 2 处'}
      ]);
    """)
    pg.wait_for_timeout(80)
    check("历史回放生成思考链卡", pg.evaluate("!!window.__replayTr && window.__replayTr.classList.contains('trace')"))
    check("历史回放默认收起",
          pg.evaluate("window.__replayTr.classList.contains('collapsed')"))
    check("历史回放含思考与工具",
          "历史里的思考内容 A" in pg.evaluate("window.__replayTr.textContent") and
          "命中 2 处" in pg.evaluate("window.__replayTr.textContent"))
    pg.evaluate("window.__replayTr.querySelector('.trace-head').click()")
    check("历史回放点击展开", pg.evaluate("!window.__replayTr.classList.contains('collapsed')"))

    # ---------- 4. 主板绑定二维码卡片 ----------
    pg.evaluate("""
      renderBotState({ok:true, wechat:{status:'unbound',bound:false}, qq:{status:'unbound',bound:false},
        machine:{serial_mask:'MS-…5678', serial_tail:'5678', sign:'ABCDEF1234567890ABCDEF12',
                 qr:'data:image/png;base64,iVBORw0KGgo=', platforms:['wechat']}});
    """)
    pg.wait_for_timeout(100)
    check("主板绑定卡位于检查更新上方", pg.evaluate("""
      (function(){
        const rb=document.getElementById('railBind'), av=document.getElementById('appVer');
        if(!rb||!av) return false;
        return !!(rb.compareDocumentPosition(av)&Node.DOCUMENT_POSITION_FOLLOWING);
      })()
    """))
    check("二维码卡片显示主板二维码",
          pg.evaluate("document.getElementById('rbQr').getAttribute('src')||''").startswith("data:image/png"))
    check("二维码卡片显示主板序列号打码与指纹", pg.evaluate("""
      (function(){
        const t=document.getElementById('rbSn').textContent;
        return t.indexOf('MS-…5678')>=0 && t.indexOf('ABCDEF12')>=0;
      })()
    """), pg.inner_text("#rbSn"))
    check("二维码卡片显示已绑定状态", "微信已绑" in pg.inner_text("#rbSt"), pg.inner_text("#rbSt"))
    check("二维码卡片有微信/QQ 绑定入口", pg.evaluate("""
      document.querySelectorAll('#railBind .rb-btn').length===2 &&
      Array.from(document.querySelectorAll('#railBind .rb-btn')).map(b=>b.textContent).join('/').indexOf('微信')>=0
    """))
    pg.evaluate("""
      renderBotState({ok:true, wechat:{status:'unbound',bound:false}, qq:{status:'unbound',bound:false},
        machine:{serial_mask:'MS-…5678', sign:'ABCDEF12', qr:'data:image/png;base64,AAAA', platforms:[]}});
    """)
    pg.wait_for_timeout(60)
    check("未绑定状态正确显示", "未绑定" in pg.inner_text("#rbSt"), pg.inner_text("#rbSt"))

    # ---------- 5. 主题跟随系统 + 浅色压暗 ----------
    check("主题控件含跟随系统按钮",
          pg.evaluate("Array.from(document.querySelectorAll('#themeSeg button')).some(b=>b.dataset.mode==='auto'&&b.textContent.indexOf('跟随系统')>=0)"))
    pg.emulate_media(color_scheme="dark")
    pg.evaluate("setTheme('auto')")
    pg.wait_for_timeout(100)
    check("跟随系统 · 系统深色时变深色",
          pg.evaluate("document.documentElement.getAttribute('data-theme')") == "dark",
          pg.evaluate("document.documentElement.getAttribute('data-theme')"))
    pg.emulate_media(color_scheme="light")
    pg.wait_for_timeout(150)
    check("跟随系统 · 系统浅色时自动变浅色",
          pg.evaluate("document.documentElement.getAttribute('data-theme')") == "light",
          pg.evaluate("document.documentElement.getAttribute('data-theme')"))
    pg.evaluate("setTheme('light')")
    pg.wait_for_timeout(60)
    bg = pg.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--bg').trim()")
    card = pg.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--card').trim()")
    check("浅色主题背景已压暗不再纯白", bg.lower() in ("#f1f0ec", "#f1f0ec"), bg)
    check("浅色主题卡片不再纯白", card.lower() in ("#faf9f6",), card)

    # By Childe 花体签名：必须用实色可见，不能再依赖 background-clip:text
    pg.evaluate("setTheme('dark'); renderEmpty();")
    pg.wait_for_timeout(60)
    chk = pg.evaluate("""() => {
      const el=document.querySelector('.by-childe'); if(!el) return null;
      const cs=getComputedStyle(el);
      return {text:el.textContent, color:cs.color, fill:cs.webkitTextFillColor,
              bg:cs.backgroundImage, w:el.getBoundingClientRect().width};
    }""")
    check("空状态有 By Childe 花体签名", bool(chk) and chk.get("text") == "By Childe", chk)
    check("By Childe 为实色可见（不依赖 background-clip）",
          bool(chk) and chk.get("bg") == "none" and chk.get("color") != "rgba(0, 0, 0, 0)"
          and chk.get("w", 0) > 40 and "255, 211, 154" in chk.get("fill", ""), chk)

    check("无 JS 异常", not errs, errs[:3])
    b.close()

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)