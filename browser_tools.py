# -*- coding: utf-8 -*-
"""
browser_tools —— 可被模型真实调用的浏览器（Playwright）
=========================================================
为什么用独立线程：
- Playwright 的 sync API 绑定创建它的线程；DeepBuddy 每个任务一个线程，
  直接在每个任务里 new 一个浏览器会重复开窗、且对象跨线程不安全。
- 这里用一条后台线程 + 命令队列，整个进程复用一个持久化 Chromium；
  用户可以在窗口里登录一次，后续任务继续用同一份 cookie。

工具是「按语义操作」而不是「按坐标点」：click 支持 CSS selector 或可见文字，
type 支持 fill/键盘输入，extract 直接返回页面文本，截图落盘给用户看。
"""

import os
import queue
import threading
import time


def _as_bool(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on", "是")


def _as_int(v, default):
    try:
        return int(v)
    except Exception:
        return default


class BrowserSession:
    def __init__(self, base_dir, headless=True):
        self.base_dir = base_dir or os.getcwd()
        self.profile_dir = os.path.join(self.base_dir, "browser_profile")
        # 默认无头：后台跑，不抢焦点、不弹窗。用户明确要看着操作/扫码登录时
        # 才用 browser_open {"visible": true} 切成有头。
        self.headless = bool(headless)
        self._q = queue.Queue()
        self._thread = None
        self._ready = threading.Event()
        self._lock = threading.RLock()
        self._pw = None
        self._ctx = None
        self._page = None
        self._error = None
        self._closed = False

    # ------------------------------------------------------------ 生命周期
    def _ensure(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                if self._error:
                    raise RuntimeError(str(self._error))
                return
            self._ready.clear()
            self._error = None
            self._closed = False
            self._thread = threading.Thread(target=self._worker, name="DeepBuddyBrowser",
                                            daemon=True)
            self._thread.start()
        if not self._ready.wait(20):
            raise RuntimeError("浏览器启动超时（20 秒）。请确认 Chromium 已安装："
                               "python -m playwright install chromium")
        if self._error:
            raise RuntimeError(str(self._error))

    def _worker(self):
        try:
            from playwright.sync_api import sync_playwright
            os.makedirs(self.profile_dir, exist_ok=True)
            self._pw = sync_playwright().start()
            args = ["--disable-blink-features=AutomationControlled"]
            if not self.headless:
                args = ["--start-maximized"] + args
            self._ctx = self._pw.chromium.launch_persistent_context(
                user_data_dir=self.profile_dir,
                headless=self.headless,
                no_viewport=True,
                args=args,
            )
            self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
            try:
                self._page.set_default_timeout(25000)
            except Exception:
                pass
            self._ready.set()
            while True:
                item = self._q.get()
                if item is None:
                    break
                fn, args, kwargs, box = item
                try:
                    box["result"] = fn(*args, **kwargs)
                except Exception as e:
                    box["error"] = e
                finally:
                    box["event"].set()
        except Exception as e:
            self._error = e
            self._ready.set()
        finally:
            try:
                if self._ctx:
                    self._ctx.close()
            except Exception:
                pass
            try:
                if self._pw:
                    self._pw.stop()
            except Exception:
                pass

    def call(self, fn, *args, timeout=45, **kwargs):
        self._ensure()
        box = {"event": threading.Event(), "result": None, "error": None}
        self._q.put((fn, args, kwargs, box))
        if not box["event"].wait(timeout):
            raise RuntimeError("浏览器操作超时（%s 秒）" % timeout)
        if box["error"]:
            raise box["error"]
        return box["result"]

    def close(self):
        with self._lock:
            if not self._thread or not self._thread.is_alive():
                return
            self._q.put(None)
            self._thread.join(timeout=15)
            self._thread = None
            self._page = None
            self._ctx = None

    def show(self):
        """切到有头模式（扫码登录、需要用户看着操作时用）。"""
        with self._lock:
            if not self.headless and self._thread and self._thread.is_alive():
                return "浏览器已经是可见模式"
            self.close()
            self.headless = False
            self._ensure()
            return "已切换为可见浏览器窗口（保留登录态）"

    def hide(self):
        """切回无头（默认）。无头下不再弹任何窗口。"""
        with self._lock:
            if self.headless and self._thread and self._thread.is_alive():
                return "浏览器已经是后台模式"
            self.close()
            self.headless = True
            self._ensure()
            return "浏览器已切回后台模式（不会弹窗）"

    # ------------------------------------------------------------ 页面动作
    def _live_page(self):
        if self._closed or self._page is None or self._page.is_closed():
            if self._ctx is None or not self._ctx.pages:
                self._page = self._ctx.new_page()
            else:
                self._page = self._ctx.pages[-1]
            self._closed = False
            try:
                self._page.set_default_timeout(25000)
            except Exception:
                pass
        return self._page

    def open(self, url, timeout=30):
        p = self._live_page()
        if not str(url).lower().startswith(("http://", "https://", "file://", "about:", "data:")):
            url = "https://" + str(url)
        p.goto(str(url), wait_until="domcontentloaded", timeout=int(timeout) * 1000)
        time.sleep(0.25)
        if not self.headless:
            try:
                p.bring_to_front()
            except Exception:
                pass
        return ("已打开：%s\n标题：%s\n当前地址：%s"
                % (url, p.title(), p.url))

    def click(self, selector="", text="", timeout=15):
        p = self._live_page()
        if selector:
            loc = p.locator(str(selector)).first
        elif text:
            loc = p.get_by_text(str(text), exact=False).first
        else:
            raise ValueError("click 需要 selector 或 text")
        loc.click(timeout=int(timeout) * 1000)
        time.sleep(0.15)
        return "已点击：%s\n当前地址：%s" % (selector or text, p.url)

    def type(self, text, selector="", enter=False, clear=False, timeout=15):
        p = self._live_page()
        if selector:
            loc = p.locator(str(selector)).first
            if clear:
                loc.fill("", timeout=int(timeout) * 1000)
            loc.fill(str(text), timeout=int(timeout) * 1000)
        else:
            if clear:
                p.keyboard.press("Control+A")
            p.keyboard.type(str(text))
        if _as_bool(enter):
            p.keyboard.press("Enter")
            time.sleep(0.3)
        return "已输入 %d 个字符%s" % (len(str(text)), " 并回车" if _as_bool(enter) else "")

    def press(self, key):
        p = self._live_page()
        p.keyboard.press(str(key))
        return "已按键：%s" % key

    def scroll(self, dy=600, dx=0):
        p = self._live_page()
        p.mouse.wheel(int(dx or 0), int(dy or 0))
        time.sleep(0.2)
        return "已滚动 dx=%s dy=%s" % (dx, dy)

    def extract(self, selector="", max_chars=6000):
        p = self._live_page()
        if selector:
            txt = p.locator(str(selector)).first.inner_text(timeout=25000)
        else:
            txt = p.locator("body").inner_text(timeout=25000)
        txt = (txt or "").strip()
        cap = max(200, min(_as_int(max_chars, 6000), 20000))
        more = "\n…（已截断，原文 %d 字符）" % len(txt) if len(txt) > cap else ""
        return (txt[:cap] + more) or "（页面没有可见文字）"

    def screenshot(self, path, full_page=False):
        p = self._live_page()
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        p.screenshot(path=str(path), full_page=_as_bool(full_page))
        return ("已截图：%s\n页面：%s\n大小：%.1f KB"
                % (path, p.url, os.path.getsize(path) / 1024.0))

    def back(self):
        p = self._live_page()
        p.go_back(wait_until="domcontentloaded", timeout=25000)
        time.sleep(0.2)
        return "已后退到：%s" % p.url

    def forward(self):
        p = self._live_page()
        p.go_forward(wait_until="domcontentloaded", timeout=25000)
        time.sleep(0.2)
        return "已前进到：%s" % p.url

    def tabs(self):
        p = self._live_page()
        out = []
        for i, pg in enumerate(self._ctx.pages):
            try:
                out.append("%d. %s | %s" % (i, pg.title(), pg.url))
            except Exception:
                out.append("%d. (无法读取)" % i)
        return "标签页（共 %d 个）：\n%s" % (len(self._ctx.pages), "\n".join(out))

    def switch_tab(self, index=0):
        pages = self._ctx.pages
        i = max(0, min(_as_int(index, 0), len(pages) - 1))
        self._page = pages[i]
        try:
            self._page.bring_to_front()
        except Exception:
            pass
        return "已切换到标签页 %d：%s" % (i, self._page.url)

    def wait(self, selector="", seconds=2):
        p = self._live_page()
        if selector:
            p.locator(str(selector)).first.wait_for(state="visible", timeout=25000)
            return "元素已出现：%s" % selector
        time.sleep(max(0.1, min(float(seconds or 2), 90)))
        return "已等待 %s 秒" % seconds

    def close_page(self):
        self._closed = True
        try:
            self._page.close()
        except Exception:
            pass
        return "已关闭当前页面（浏览器窗口保留）"


# 进程级单例：所有任务共用同一个浏览器与登录态
_SESSION = None
_SESSION_LOCK = threading.RLock()


def _session(base_dir):
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None or _SESSION.base_dir != (base_dir or os.getcwd()):
            _SESSION = BrowserSession(base_dir or os.getcwd())
        return _SESSION


def _resolve(base_dir, path, default):
    p = str(path or "").strip().strip('"').strip("'") or default
    if not os.path.isabs(p):
        p = os.path.join(base_dir or os.getcwd(), p)
    return os.path.normpath(p)


# ---------------------------------------------------------------- 工具入口
def tool_browser_open(args, base_dir=None):
    args = args or {}
    url = str(args.get("url") or args.get("query") or "").strip()
    if not url:
        return "打开浏览器失败：url 为空。"
    try:
        s = _session(base_dir)
        if _as_bool(args.get("visible")) or _as_bool(args.get("show")):
            s.show()
        elif _as_bool(args.get("headless")) or _as_bool(args.get("hidden")):
            s.hide()
        return s.call(s.open, url, timeout=_as_int(args.get("timeout"), 30))
    except Exception as e:
        return "打开浏览器失败：%s" % e


def tool_browser_click(args, base_dir=None):
    args = args or {}
    sel = str(args.get("selector") or args.get("css") or "").strip()
    txt = str(args.get("text") or args.get("label") or "").strip()
    try:
        s = _session(base_dir)
        return s.call(s.click, sel, txt, timeout=_as_int(args.get("timeout"), 15))
    except Exception as e:
        return "浏览器点击失败：%s" % e


def tool_browser_type(args, base_dir=None):
    args = args or {}
    text = str(args.get("text") or args.get("content") or "")
    if not text:
        return "浏览器输入失败：text 为空。"
    try:
        s = _session(base_dir)
        return s.call(s.type, text,
                      selector=str(args.get("selector") or args.get("css") or ""),
                      enter=_as_bool(args.get("enter")),
                      clear=_as_bool(args.get("clear")),
                      timeout=_as_int(args.get("timeout"), 15))
    except Exception as e:
        return "浏览器输入失败：%s" % e


def tool_browser_extract(args, base_dir=None):
    args = args or {}
    try:
        s = _session(base_dir)
        return s.call(s.extract,
                      str(args.get("selector") or args.get("css") or ""),
                      max_chars=_as_int(args.get("max_chars"), 6000))
    except Exception as e:
        return "读取页面失败：%s" % e


def tool_browser_screenshot(args, base_dir=None):
    args = args or {}
    default = "browser_shot_%s.png" % time.strftime("%Y%m%d_%H%M%S")
    path = _resolve(base_dir, args.get("path") or args.get("output"), default)
    try:
        s = _session(base_dir)
        return s.call(s.screenshot, path, full_page=_as_bool(args.get("full_page")))
    except Exception as e:
        return "浏览器截图失败：%s" % e


def tool_browser_scroll(args, base_dir=None):
    args = args or {}
    try:
        s = _session(base_dir)
        return s.call(s.scroll, _as_int(args.get("dy"), 600), _as_int(args.get("dx"), 0))
    except Exception as e:
        return "浏览器滚动失败：%s" % e


def tool_browser_press(args, base_dir=None):
    key = str((args or {}).get("key") or "Enter")
    try:
        s = _session(base_dir)
        return s.call(s.press, key)
    except Exception as e:
        return "浏览器按键失败：%s" % e


def tool_browser_back(args, base_dir=None):
    try:
        s = _session(base_dir)
        return s.call(s.back)
    except Exception as e:
        return "浏览器后退失败：%s" % e


def tool_browser_forward(args, base_dir=None):
    try:
        s = _session(base_dir)
        return s.call(s.forward)
    except Exception as e:
        return "浏览器前进失败：%s" % e


def tool_browser_tabs(args, base_dir=None):
    try:
        s = _session(base_dir)
        return s.call(s.tabs)
    except Exception as e:
        return "读取标签页失败：%s" % e


def tool_browser_switch_tab(args, base_dir=None):
    try:
        s = _session(base_dir)
        return s.call(s.switch_tab, _as_int((args or {}).get("index"), 0))
    except Exception as e:
        return "切换标签页失败：%s" % e


def tool_browser_wait(args, base_dir=None):
    args = args or {}
    try:
        s = _session(base_dir)
        return s.call(s.wait, str(args.get("selector") or args.get("css") or ""),
                      seconds=float(args.get("seconds") or 2))
    except Exception as e:
        return "浏览器等待失败：%s" % e


def tool_browser_close(args, base_dir=None):
    try:
        s = _session(base_dir)
        return s.call(s.close_page)
    except Exception as e:
        return "关闭页面失败：%s" % e


def shutdown_browser():
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION:
            try:
                _SESSION.close()
            except Exception:
                pass
            _SESSION = None
