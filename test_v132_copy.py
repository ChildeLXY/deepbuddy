# -*- coding: utf-8 -*-
"""V1.3.2 复制能力回归：消息选区 / 逐条复制 / 代码块复制 / 历史会话 / 剪贴板兜底"""
import os
import re
import sys

sys.path.insert(0, r"D:\DeepBuddy")

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name +
          (("  -> " + str(detail)) if (detail and not cond) else ""))


src_py = open(r"D:\DeepBuddy\deepbuddy.py", encoding="utf-8").read()
src_ui = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()

check("窗口显式开启 text_select", "text_select=True" in src_py)
check("Api 提供 copy_text 剪贴板兜底", "def copy_text(self" in src_py)
check("前端使用 pywebview copy_text", "api.copy_text" in src_ui)
check("前端提供 execCommand 复制兜底", "document.execCommand('copy')" in src_ui)
check("消息选区 CSS 放行", "user-select:text!important" in src_ui and "#msgs .bubble" in src_ui)
check("Ctrl+C 选区复制已接管", "toLowerCase()==='c'" in src_ui)

# Python 侧 copy_text 实测（pyperclip 可用则真正写读剪贴板）
try:
    real_out, real_err = sys.stdout, sys.stderr
    from deepbuddy import Api
    sys.stdout, sys.stderr = real_out, real_err
    import pyperclip
    api = Api()
    r = api.copy_text("DeepBuddy 复制测试 123")
    check("copy_text 返回成功", isinstance(r, dict) and r.get("ok") is True, r)
    try:
        check("copy_text 写入系统剪贴板", pyperclip.paste() == "DeepBuddy 复制测试 123",
              repr(pyperclip.paste()))
    except Exception as e:
        check("copy_text 写入系统剪贴板", False, e)
except Exception as e:
    check("copy_text 可导入调用", False, e)

# Playwright UI 实测
try:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True)
        pg = b.new_page(viewport={"width": 1280, "height": 860})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto("file:///D:/DeepBuddy/ui.html")
        pg.wait_for_timeout(600)

        check("消息气泡计算样式允许选择", pg.evaluate("""
          (function(){
            const w=addMsg('ai','模型回复 **重点**');
            const cs=getComputedStyle(w.querySelector('.bubble'));
            return cs.userSelect==='text' || cs.webkitUserSelect==='text';
          })()
        """))
        check("用户消息气泡也允许选择", pg.evaluate("""
          (function(){
            const w=addMsg('user','用户提问内容');
            const cs=getComputedStyle(w.querySelector('.bubble'));
            return cs.userSelect==='text' || cs.webkitUserSelect==='text';
          })()
        """))

        pg.evaluate("""
          window.__copied=[]; window.__exec=[];
          window.pywebview={api:{copy_text:async function(t){ window.__copied.push(t); return {ok:true}; }}};
          document.getElementById('msgs').innerHTML='';
          addMsg('user','请复制我这一段用户输入');
          addMsg('ai','这是模型输出第一行。\\n\\n```js\\nconst a = 1;\\nconsole.log(a);\\n```\\n\\n**结论**：可以复制。');
        """)
        pg.wait_for_timeout(120)
        check("每条消息都有复制按钮", pg.locator("#msgs .msg").count() == 2 and
              pg.locator("#msgs .msg .msg-copy").count() == 2)

        pg.locator("#msgs .msg.ai .who .msg-copy").click()
        pg.wait_for_timeout(100)
        check("点击 AI 复制按钮复制原始模型文本", pg.evaluate(
            "window.__copied[0]==='这是模型输出第一行。\\n\\n```js\\nconst a = 1;\\nconsole.log(a);\\n```\\n\\n**结论**：可以复制。'"),
            pg.evaluate("window.__copied"))

        pg.locator("#msgs .msg.user .who .msg-copy").click()
        pg.wait_for_timeout(100)
        check("点击用户复制按钮复制用户原文", pg.evaluate(
            "window.__copied[1]==='请复制我这一段用户输入'"), pg.evaluate("window.__copied"))

        check("Markdown 代码块自动带复制代码按钮", pg.locator("#msgs .md pre .code-copy").count() == 1)
        pg.locator("#msgs .md pre .code-copy").click()
        pg.wait_for_timeout(100)
        check("复制代码只复制代码正文", pg.evaluate(
            "window.__copied[2]==='const a = 1;\\nconsole.log(a);'"), pg.evaluate("window.__copied"))

        # 选中文字后 Ctrl+C：走接管逻辑复制选区
        pg.evaluate("""
          (function(){
            const el=document.querySelector('#msgs .msg.ai .bubble p');
            const r=document.createRange(); r.selectNodeContents(el);
            const s=window.getSelection(); s.removeAllRanges(); s.addRange(r);
          })();
        """)
        sel = pg.evaluate("String(window.getSelection().toString())")
        check("消息正文可建立真实选区", "这是模型输出第一行" in sel, repr(sel))
        pg.keyboard.press("Control+c")
        pg.wait_for_timeout(120)
        check("Ctrl+C 复制选中文字", pg.evaluate(
            "window.__copied[window.__copied.length-1]===String(window.getSelection().toString())"),
            pg.evaluate("window.__copied"))

        # 无 pywebview API 时走 execCommand 兜底
        pg.evaluate("""
          window.pywebview=null;
          document.execCommand=function(cmd){ if(cmd==='copy'){ window.__exec.push(true); return true; } return false; };
          document.getElementById('msgs').innerHTML='';
          addMsg('ai','兜底复制测试');
        """)
        pg.locator("#msgs .msg.ai .msg-copy").click()
        pg.wait_for_timeout(120)
        check("无 pywebview 时 execCommand 兜底可用", pg.evaluate("window.__exec.length>=1"))

        # 历史会话回放：openSession 走 addMsg，复制按钮与原文都要保留
        pg.evaluate("""
          window.pywebview={api:{
            copy_text:async function(t){ window.__copied.push(t); return {ok:true}; },
            load_session:async function(id){ return {
              title:'已完成的历史会话', expert:'coding', mode:'work',
              events:[
                {kind:'user', text:'历史问题：帮我总结'},
                {kind:'final', text:'历史模型回复 **已完成**\\n\\n- 第一条\\n- 第二条'}
              ]
            }; },
            set_pref:function(){ return true; },
            get_pref:function(){ return {}; }
          }};
          window.__copied=[];
          openSession('hist-demo');
        """)
        pg.wait_for_timeout(350)
        check("历史会话回放生成消息与复制按钮", pg.evaluate(
            "document.querySelectorAll('#msgs .msg').length===2 && "
            "document.querySelectorAll('#msgs .msg .msg-copy').length===2"),
            pg.evaluate("document.querySelectorAll('#msgs .msg').length"))
        if pg.locator("#msgs .msg.ai .who .msg-copy").count():
            pg.locator("#msgs .msg.ai .who .msg-copy").click()
            pg.wait_for_timeout(120)
            check("历史会话模型回复可复制原始文本", pg.evaluate(
                "window.__copied.indexOf('历史模型回复 **已完成**\\n\\n- 第一条\\n- 第二条')>=0"),
                pg.evaluate("window.__copied"))
        else:
            check("历史会话模型回复可复制原始文本", False, "缺少复制按钮")

        check("UI 全流程无 JS 报错", not errs, errs)
        b.close()
except Exception as e:
    check("Playwright UI 实测", False, repr(e))

print("\nRESULT pass=%d fail=%d" % (len(OK), len(FAIL)))
if FAIL:
    print("FAILED:", FAIL)
    sys.exit(1)