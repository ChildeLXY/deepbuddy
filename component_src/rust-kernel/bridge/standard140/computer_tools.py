# -*- coding: utf-8 -*-
"""
computer_tools —— 电脑键鼠接管（pyautogui + pygetwindow）
=========================================================
这是「真的动鼠标键盘」的那一层，和浏览器自动化分开：
- browser_* 适合网页内的确定性操作（选择器/文字定位，不依赖屏幕分辨率）；
- computer_* 适合操作任意桌面程序、游戏启动器、本地工具等没有浏览器 API 的场景。

安全开关：
- pyautogui.FAILSAFE = True：鼠标移到屏幕左上角会立即抛异常，用户可随时夺回控制；
- 所有动作先校验坐标是否在屏幕内，避免误点到屏幕外；
- 中文输入走剪贴板 + Ctrl+V，避免 pyautogui 无法键入中文。
"""

import os
import subprocess
import time


def _pyautogui():
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.08
    return pyautogui


def _as_int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default


def _as_bool(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on", "是")


def _resolve(base_dir, path, default):
    p = str(path or "").strip().strip('"').strip("'") or default
    if not os.path.isabs(p):
        p = os.path.join(base_dir or os.getcwd(), p)
    return os.path.normpath(p)


def _active_title():
    try:
        import pygetwindow as gw
        w = gw.getActiveWindow()
        return w.title if w else ""
    except Exception:
        return ""


def tool_computer_screen(args, base_dir=None):
    try:
        pg = _pyautogui()
        w, h = pg.size()
        return "屏幕尺寸：%dx%d\n当前活动窗口：%s" % (w, h, _active_title() or "（无）")
    except Exception as e:
        return "读取屏幕失败：%s" % e


def tool_computer_screenshot(args, base_dir=None):
    args = args or {}
    default = "computer_shot_%s.png" % time.strftime("%Y%m%d_%H%M%S")
    path = _resolve(base_dir, args.get("path") or args.get("output"), default)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    try:
        # mss 能抓多显示器；失败再退回 pyautogui
        try:
            import mss
            with mss.mss() as sct:
                mon = sct.monitors[0]
                raw = sct.grab(mon)
                from PIL import Image
                im = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                im.save(path, "PNG")
                geo = (mon.get("width"), mon.get("height"))
        except Exception:
            pg = _pyautogui()
            im = pg.screenshot()
            im.save(path, "PNG")
            geo = im.size
        return ("已截屏：%s\n尺寸：%dx%d\n活动窗口：%s\n大小：%.1f KB"
                % (path, geo[0], geo[1], _active_title() or "（无）",
                   os.path.getsize(path) / 1024.0))
    except Exception as e:
        return "截屏失败：%s" % e


def tool_computer_windows(args, base_dir=None):
    try:
        import pygetwindow as gw
        wins = []
        for w in gw.getAllWindows():
            t = (w.title or "").strip()
            if not t:
                continue
            try:
                if w.width <= 0 or w.height <= 0:
                    continue
            except Exception:
                pass
            wins.append((t, int(w.left), int(w.top), int(w.width), int(w.height)))
        wins = wins[:60]
        if not wins:
            return "没有找到可见窗口。"
        lines = ["可见窗口（共 %d 个，按枚举顺序）：" % len(wins)]
        for i, (t, x, y, w, h) in enumerate(wins):
            lines.append("%d. [%d,%d %dx%d] %s" % (i, x, y, w, h, t))
        lines.append("\n活动窗口：%s" % (_active_title() or "（无）"))
        return "\n".join(lines)
    except Exception as e:
        return "枚举窗口失败：%s" % e


def tool_computer_activate(args, base_dir=None):
    title = str((args or {}).get("title") or (args or {}).get("name") or "").strip()
    if not title:
        return "激活窗口失败：title 为空。"
    try:
        import pygetwindow as gw
        low = title.lower()
        cands = []
        for w in gw.getAllWindows():
            t = (w.title or "").strip()
            tl = t.lower()
            if not t or low not in tl:
                continue
            rank = 0 if tl == low else (1 if tl.startswith(low) else 2)
            cands.append((rank, 0 if getattr(w, "visible", True) else 1, -len(t), w))
        if not cands:
            return "没有找到标题包含「%s」的窗口。先用 computer_windows 看列表。" % title
        cands.sort(key=lambda x: (x[0], x[1], x[2]))
        w = cands[0][3]
        try:
            if w.isMinimized:
                w.restore()
            w.activate()
        except Exception:
            try:
                w.minimize()
                w.restore()
            except Exception:
                pass
        time.sleep(0.25)
        return "已激活：%s\n位置：[%d,%d %dx%d]" % (w.title, w.left, w.top, w.width, w.height)
    except Exception as e:
        return "激活窗口失败：%s" % e


def tool_computer_click(args, base_dir=None):
    args = args or {}
    x, y = _as_int(args.get("x")), _as_int(args.get("y"))
    try:
        pg = _pyautogui()
        sw, sh = pg.size()
        if not (0 <= x < sw and 0 <= y < sh):
            return "点击被拒绝：坐标 (%d,%d) 不在屏幕内（屏幕 %dx%d）。" % (x, y, sw, sh)
        button = str(args.get("button") or "left").lower()
        if button not in ("left", "right", "middle"):
            button = "left"
        clicks = max(1, min(_as_int(args.get("clicks"), 1), 3))
        pg.click(x=x, y=y, clicks=clicks, interval=0.12, button=button)
        return "已点击 (%d,%d) %s ×%d\n活动窗口：%s" % (x, y, button, clicks,
                                                     _active_title() or "（无）")
    except Exception as e:
        return "点击失败：%s" % e


def tool_computer_move(args, base_dir=None):
    args = args or {}
    x, y = _as_int(args.get("x")), _as_int(args.get("y"))
    try:
        pg = _pyautogui()
        sw, sh = pg.size()
        if not (0 <= x < sw and 0 <= y < sh):
            return "移动被拒绝：坐标 (%d,%d) 不在屏幕内（屏幕 %dx%d）。" % (x, y, sw, sh)
        pg.moveTo(x, y, duration=0.2)
        return "鼠标已移动到 (%d,%d)" % (x, y)
    except Exception as e:
        return "移动鼠标失败：%s" % e


def _paste_text(text):
    import pyperclip
    pg = _pyautogui()
    pyperclip.copy(str(text))
    time.sleep(0.12)
    pg.hotkey("ctrl", "v")


def tool_computer_type(args, base_dir=None):
    text = str((args or {}).get("text") or (args or {}).get("content") or "")
    if not text:
        return "输入失败：text 为空。"
    try:
        method = str((args or {}).get("method") or "paste").lower()
        if method == "key":
            _pyautogui().typewrite(text, interval=0.02)
        else:
            _paste_text(text)
        return "已输入 %d 个字符（%s）" % (len(text), method)
    except Exception as e:
        return "输入失败：%s" % e


def tool_computer_hotkey(args, base_dir=None):
    keys = (args or {}).get("keys") or (args or {}).get("key") or ""
    if isinstance(keys, str):
        keys = [k.strip() for k in keys.replace("+", " ").split() if k.strip()]
    elif isinstance(keys, list):
        # 模型也可能给 ["ctrl+s"]，拆开
        expanded = []
        for k in keys:
            expanded += [x.strip() for x in str(k).replace("+", " ").split() if x.strip()]
        keys = expanded
    if not isinstance(keys, list) or not keys:
        return "快捷键失败：keys 为空（例如 [\"ctrl\",\"s\"] 或 \"ctrl+s\"）。"
    try:
        _pyautogui().hotkey(*[str(k) for k in keys])
        return "已按下快捷键：%s" % "+".join(str(k) for k in keys)
    except Exception as e:
        return "快捷键失败：%s" % e


def tool_computer_press(args, base_dir=None):
    key = str((args or {}).get("key") or "enter")
    try:
        _pyautogui().press(key)
        return "已按键：%s" % key
    except Exception as e:
        return "按键失败：%s" % e


def tool_computer_scroll(args, base_dir=None):
    args = args or {}
    amount = _as_int(args.get("amount") or args.get("clicks"), 3)
    try:
        _pyautogui().scroll(amount)
        return "已滚动鼠标滚轮：%s" % amount
    except Exception as e:
        return "滚动失败：%s" % e


def tool_computer_open(args, base_dir=None):
    args = args or {}
    if not args.get("allow_gui"):
        return ("已拦截：默认静默运行，不打开窗口/程序。"
                "只有用户明确说「打开/我看一下」时，才加 \"allow_gui\":true 后重试。")
    target = str(args.get("app") or args.get("path")
                 or args.get("name") or "").strip()
    if not target:
        return "打开程序失败：app/path 为空。"
    try:
        if os.path.exists(target):
            os.startfile(target)
        elif target.lower().startswith(("http://", "https://")):
            os.startfile(target)
        else:
            subprocess.Popen(["cmd", "/c", "start", "", target],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        time.sleep(0.6)
        return "已尝试打开：%s\n活动窗口：%s" % (target, _active_title() or "（无）")
    except Exception as e:
        return "打开程序失败：%s" % e


def tool_computer_wait(args, base_dir=None):
    sec = float((args or {}).get("seconds") or 1)
    time.sleep(max(0.1, min(sec, 60)))
    return "已等待 %.1f 秒\n活动窗口：%s" % (sec, _active_title() or "（无）")


def tool_computer_clipboard(args, base_dir=None):
    """读/写剪贴板；模型可以用它把一段文本交给当前窗口，或读回选中内容。"""
    args = args or {}
    try:
        import pyperclip
        if "text" in args and args.get("text") is not None:
            pyperclip.copy(str(args.get("text")))
            return "已写入剪贴板（%d 字符）。" % len(str(args.get("text")))
        val = pyperclip.paste()
        return ("剪贴板内容（%d 字符）：\n%s" % (len(val), val[:5000]))
    except Exception as e:
        return "剪贴板操作失败：%s" % e
