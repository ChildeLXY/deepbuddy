# -*- coding: utf-8 -*-
"""长任务模式前端冒烟测试（Playwright 无头，不弹窗）"""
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
    pg.wait_for_timeout(900)

    check("四个工作模式都在", pg.evaluate("document.querySelectorAll('#modeRow button').length") == 4,
          pg.evaluate("document.querySelectorAll('#modeRow button').length"))
    check("长任务按钮存在", pg.evaluate("!!document.querySelector('#modeRow [data-mode=long]')"))

    pg.click("#modeRow [data-mode=long]")
    pg.wait_for_timeout(150)
    check("长任务按钮选中", pg.evaluate("document.querySelector('#modeRow [data-mode=long]').classList.contains('on')"))
    check("内部 mode 切到 long", pg.evaluate("mode") == "long", pg.evaluate("mode"))
    check("副标题提示无人值守", "无人值守" in pg.inner_text("#chatSub"), pg.inner_text("#chatSub"))
    check("选择写入 localStorage", pg.evaluate("localStorage.getItem('db.mode')") == "long",
          pg.evaluate("localStorage.getItem('db.mode')"))

    pg.evaluate("setMode('agent')")
    pg.wait_for_timeout(100)
    check("能切回直接干活", pg.evaluate("mode") == "agent" and
          pg.evaluate("document.querySelector('#modeRow [data-mode=agent]').classList.contains('on')"))

    bad = [e for e in errs if "mode" in e.lower() or "long" in e.lower()]
    check("无长任务相关 JS 异常", not bad, bad[:3])
    b.close()

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)