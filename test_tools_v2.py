# -*- coding: utf-8 -*-
"""
test_tools_v2 —— 新工具链验收（PPT / 视频 / 浏览器 / 电脑接管 / 即梦）
====================================================================
直接运行：python test_tools_v2.py
会真实生成 PPT/MP4、启动一次 Playwright、截一张桌面图；即梦只做契约/参数校验，
不在测试里花积分（生成视频由 UI 的确认门负责）。
"""

import json
import os
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import media_tools
import browser_tools
import computer_tools
import tool_args
import fc_protocol as fc
import sandbox_policy
import tool_registry
import agent_loop

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

_passed = 0
_failed = 0
FAIL = []


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
        print("  [OK] " + label)
    else:
        _failed += 1
        FAIL.append(label)
        print("  [FAIL] " + label)


def test_contract():
    print("A. 工具清单 / schema / 安全边界")
    new = {"write_pptx", "make_video", "ai_video", "text_to_speech",
           "browser_open", "browser_click", "browser_type", "browser_extract",
           "browser_screenshot", "browser_scroll", "browser_press", "browser_back",
           "browser_forward", "browser_tabs", "browser_switch_tab", "browser_wait",
           "browser_close", "computer_screen", "computer_screenshot", "computer_windows",
           "computer_activate", "computer_click", "computer_move", "computer_type",
           "computer_hotkey", "computer_press", "computer_scroll", "computer_open",
           "computer_wait", "computer_clipboard"}
    check(new <= set(db.TOOLS), "新工具全部进了 TOOLS")
    check(set(db.TOOLS) == set(tool_args.SPECS), "TOOLS 与 SPECS 一致")
    check(len(db.TOOLS) == 51 and "browser_download" in db.TOOLS, "共 51 个工具（含浏览器下载）")
    check(new <= set(fc.TOOL_DESC), "新工具都有 schema 描述")
    names = {x["function"]["name"] for x in fc.schema_for("agent", names=list(db.TOOLS))}
    check(new <= names, "agent schema 能发出新工具")
    s = fc.schema_of("write_pptx")
    props = s["function"]["parameters"]["properties"]
    check(props["slides"]["type"] == "array" and props["slides"]["items"]["type"] == "object",
          "write_pptx 的 slides 是对象数组（不是字符串数组）")
    check(props["slides"]["items"]["properties"]["bullets"]["items"]["type"] == "string",
          "slides.bullets 是 string 数组")
    check(set(sandbox_policy.WRITE_TOOLS) >= {"write_pptx", "make_video", "ai_video",
                                              "text_to_speech", "browser_screenshot",
                                              "computer_screenshot"},
          "新写类工具纳入执行边界")
    check(set(db.READ_ONLY_TOOLS) == set(tool_registry.READ_ONLY_DEFAULT) ==
          set(agent_loop.READ_ONLY) == set(fc.READ_ONLY), "四份只读白名单一致")
    lv, why = db._tool_guard("ai_video", {"prompt": "x"})
    check(lv == "confirm" and any("积分" in x for x in why), "ai_video 走积分确认门")
    check("browser_extract" in db.READ_ONLY_TOOLS and
          "browser_screenshot" not in db.READ_ONLY_TOOLS,
          "浏览器读取只读、截图算写类")
    check("browser_click" not in db.READ_ONLY_TOOLS, "浏览器点击不是只读")


def test_ppt(tmp):
    print("B. PPT 真实生成")
    out = os.path.join(tmp, "deck.pptx")
    r = media_tools.write_pptx({
        "path": out,
        "title": "DeepBuddy 工具升级",
        "subtitle": "PPT / 视频 / 浏览器 / 桌面接管",
        "slides": [
            {"title": "这次补了什么", "bullets": ["PPT 真生成", "视频合成", "浏览器操作"]},
            {"layout": "section", "title": "办公与媒体", "subtitle": "第二部分"},
            {"title": "视频能力", "paras": ["本地渲染 + ffmpeg 编码。"],
             "bullets": ["BGM", "配音", "淡入淡出"]},
        ],
    }, tmp)
    check("已生成 PPT" in r and os.path.isfile(out), "PPT 落盘")
    check(os.path.getsize(out) > 20000, "PPT 文件不是空壳")
    try:
        from pptx import Presentation
        p = Presentation(out)
        check(len(p.slides) == 4, "封面 + 3 页 = 4 页")
        texts = []
        for sl in p.slides:
            texts += [sh.text for sh in sl.shapes if hasattr(sh, "text")]
        check(any("DeepBuddy 工具升级" in t for t in texts), "封面标题写入")
        check(any("这次补了什么" in t for t in texts), "内容页标题写入")
    except Exception as e:
        check(False, "python-pptx 回读失败：%s" % e)


def test_video(tmp):
    print("C. 本地视频合成")
    out = os.path.join(tmp, "clip.mp4")
    r = media_tools.make_video({
        "output": out,
        "width": 640, "height": 360, "fps": 24, "duration": 2,
        "transition": "0.35",
        "slides": [
            {"layout": "cover", "title": "DeepBuddy", "subtitle": "本地视频测试"},
            {"title": "一页内容", "bullets": ["Pillow 渲染", "ffmpeg 编码"]},
        ],
    }, tmp)
    check("已生成视频" in r and os.path.isfile(out), "视频落盘")
    check(os.path.getsize(out) > 10000, "视频文件不是空壳")
    dur = media_tools._probe_duration(out)
    check(2.5 <= dur <= 5.5, "视频时长约 2 页（实际 %.1f 秒）" % dur)
    check(media_tools._ffmpeg_exe() != "", "ffmpeg 可用")


def test_tts_contract():
    print("D. 配音接口")
    check(hasattr(media_tools, "text_to_speech"), "text_to_speech 存在")
    try:
        import edge_tts  # noqa: F401
        check(True, "edge-tts 已安装")
    except Exception as e:
        check(False, "edge-tts 未安装：%s" % e)


def test_browser(tmp):
    print("E. 浏览器真实操作（本地 HTML，不联网）")
    page = os.path.join(tmp, "page.html")
    with open(page, "w", encoding="utf-8") as f:
        f.write("""<!doctype html><meta charset="utf-8"><title>DB Test</title>
<h1 id="h">浏览器测试</h1><input id="kw"><button id="go"
onclick="document.getElementById('out').textContent='你输入了：'+document.getElementById('kw').value">搜索</button>
<p id="out">等待</p>""")
    try:
        r1 = browser_tools.tool_browser_open(
            {"url": "file:///" + page.replace("\\", "/")}, tmp)
        check("已打开" in r1 and "DB Test" in r1, "打开本地页面")
        r2 = browser_tools.tool_browser_extract({"selector": "#h"}, tmp)
        check("浏览器测试" in r2, "按选择器读取文字")
        r3 = browser_tools.tool_browser_type(
            {"selector": "#kw", "text": "DeepBuddy 中文", "clear": True}, tmp)
        check("已输入" in r3, "输入中文")
        r4 = browser_tools.tool_browser_click({"selector": "#go"}, tmp)
        check("已点击" in r4, "点击按钮")
        r5 = browser_tools.tool_browser_extract({"selector": "#out"}, tmp)
        check("你输入了：DeepBuddy 中文" in r5, "页面状态随操作变化")
        shot = os.path.join(tmp, "web.png")
        r6 = browser_tools.tool_browser_screenshot({"path": shot}, tmp)
        check(os.path.isfile(shot) and os.path.getsize(shot) > 5000, "网页截图落盘")
        r7 = browser_tools.tool_browser_close({}, tmp)
        check("已关闭" in r7, "关闭当前页面")
    except Exception as e:
        check(False, "浏览器测试异常：%s" % e)
    finally:
        try:
            browser_tools.shutdown_browser()
        except Exception:
            pass


def test_computer(tmp):
    print("F. 电脑接管（只读动作，不点击）")
    try:
        r = computer_tools.tool_computer_screen({}, tmp)
        check("屏幕尺寸：" in r, "读取屏幕尺寸")
        r2 = computer_tools.tool_computer_windows({}, tmp)
        check("可见窗口" in r2, "枚举窗口")
        shot = os.path.join(tmp, "desktop.png")
        r3 = computer_tools.tool_computer_screenshot({"path": shot}, tmp)
        check(os.path.isfile(shot) and os.path.getsize(shot) > 50000, "桌面截图落盘")
        # 坐标越界必须被拒绝，不能真的点到屏幕外
        r4 = computer_tools.tool_computer_click({"x": -1, "y": -1}, tmp)
        check("不在屏幕内" in r4, "越界坐标被拒绝")
        check("没有" not in r4, "越界没有执行点击")
    except Exception as e:
        check(False, "电脑接管测试异常：%s" % e)


def test_ai_video_contract():
    print("G. 即梦 AI 视频（只校验命令与参数，不花积分）")
    check(bool(media_tools._dreamina_exe()), "能找到 dreamina-canvas CLI")
    sample = {"data": {"submission": {"resources": [{"resourceId": "d7bf7a0f-475a-4620-bff9-0453fa73251d"}]}}}
    check(media_tools._find_resource_id(sample) ==
          "d7bf7a0f-475a-4620-bff9-0453fa73251d", "能从回执里取 resourceId")
    check(media_tools._find_project_id(
        {"data": {"project": {"projectId": "abc"}}}) == "abc", "能取 projectId")
    captured = {}

    def fake_run(exe, argv, timeout=180):
        if argv and argv[0] == "node":
            captured["argv"] = list(argv)
        return 0, {"ok": True, "data": {"node": {"resources": [{"resourceId": "rid"}]}}}, "{}", ""

    old = media_tools._run_cli
    old_canvas = media_tools._canvas_for
    old_dl = media_tools._run_cli
    media_tools._run_cli = fake_run
    media_tools._canvas_for = lambda base: ("pid-1", "")
    try:
        out = os.path.join(tempfile.gettempdir(), "db_ai_contract.mp4")
        if os.path.exists(out):
            os.remove(out)
        r = media_tools.ai_video({"prompt": "测试", "output": out, "duration": 5,
                                  "max_credits": 60}, tempfile.gettempdir())
        argv = captured.get("argv") or []
        check("--credit-ceiling" in argv and "60" in argv, "CLI 带积分上限")
        check("--model" in argv and "seedance_2.5" in argv, "默认 Seedance 2.5")
        check("--run" in argv and "--wait" in argv, "提交并等待")
        check("生成 AI 视频失败" not in r or "下载失败" in r, "命令路径可达（下载由假 CLI 跳过）")
    finally:
        media_tools._run_cli = old
        media_tools._canvas_for = old_canvas
        media_tools._run_cli = old_dl


def test_ui():
    print("H. UI 导航与资料库")
    ui = open(os.path.join(BASE, "ui.html"), "r", encoding="utf-8").read()
    for key in ("实时任务", "资料库", "更多"):
        check(key in ui, "左栏有「%s」入口" % key)
    check('id="navLive"' in ui and 'id="navLibrary"' in ui and 'id="navMore"' in ui,
          "三个导航按钮有稳定 id")
    for fn in ("showLiveTasks", "openLibrary", "toggleMoreMenu", "openInfoDrawer",
               "showToolHelp", "showShortcuts", "libItemHtml"):
        check(("function " + fn) in ui or (fn + "=function") in ui or (fn + "(") in ui,
              "UI 函数存在：%s" % fn)
    check('id="libDrawer"' in ui and 'id="libBody"' in ui, "资料库抽屉与内容区")
    check('id="moreMenu"' in ui, "更多菜单")
    check('>做 PPT</button>' not in ui and '>做视频</button>' not in ui and 'class="sugs"' not in ui,
          "空状态不再展示 PPT / 视频 / 写代码快捷入口")
    check('>写代码</button>' not in ui and "写个小脚本" not in ui, "不再展示写代码快捷入口")
    check("open_file" in ui, "资料库用 open_file 打开产物")
    check("library(taskId" in ui, "资料库调用后端 library(taskId)")


def test_api_library(tmp):
    print("I. 后端资料库 API")
    tid = None
    old_work = db.WORK_DIR
    try:
        api = db.Api()
        db.WORK_DIR = tmp
        r = api.library(None)
        check(r.get("work_dir") == tmp, "返回工作目录")
        check("task_files" in r and "recent" in r, "返回任务产物与最近文件")
        with open(os.path.join(tmp, "a.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        r2 = api.library(None)
        check(any(x["name"] == "a.txt" for x in r2["recent"]), "最近文件能扫到")
        check(api.library(None)["work_dir"] == tmp, "API 可重复调用")
        # 任务结束后前端 taskId 会被清空：不传 tid 时应回退到最近一个有产物的任务
        tid = db._new_task()
        p = os.path.join(tmp, "made.pptx")
        open(p, "wb").close()
        db.TASKS[tid]["files"] = [p]
        r3 = api.library(None)
        check(any(x["name"] == "made.pptx" for x in r3["task_files"]),
              "不传 tid 时回退到最近任务产物")
    except Exception as e:
        check(False, "资料库 API 异常：%s" % e)
    finally:
        db.WORK_DIR = old_work
        try:
            db.TASKS.pop(tid, None)
        except Exception:
            pass


def main():
    tmp = tempfile.mkdtemp(prefix="db_tools_v2_", dir=os.path.join(BASE, "workspace"))
    print("临时目录：%s\n" % tmp)
    test_contract()
    test_ppt(tmp)
    test_video(tmp)
    test_tts_contract()
    test_browser(tmp)
    test_computer(tmp)
    test_ai_video_contract()
    test_ui()
    test_api_library(tmp)
    print("\n================================")
    print("新工具链测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    return 1 if _failed else 0


if __name__ == "__main__":
    sys.exit(main())

