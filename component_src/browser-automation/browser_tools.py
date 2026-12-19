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
# --- 组件自举：把组件目录与 vendor/ 放到 sys.path 最前，不依赖 venv site-packages ---
import os as _os
import sys as _sys
_HERE = _os.path.dirname(_os.path.abspath(__file__))
for _p in (_HERE, _os.path.join(_HERE, "vendor")):
    if _os.path.isdir(_p) and _p not in _sys.path:
        _sys.path.insert(0, _p)
del _p


import os
import queue
import re
import threading
import time


# ---------------------------------------------------------------------------
# R2 稳定性调优：超时/重试基线（见 component_reports/eval-browser-exe.md）
# 上一轮 G 题 91.36s 离群的根因：点击/输入/等待在隐藏/未就绪元素上傻等
# 15s / 10s / 25s 后反复重试，墙钟方差被超时块放大。这里把默认动作超时压到
# 8s、等待可见 8s、提取 10s，并在元素存在但隐藏时快速失败，避免长等。
#
# R3（w12_g）浏览器侧二次瘦身：
# - 定位存在性/可见性合并为一次 DOM 求值，减少 CDP 往返；
# - 轮询间隔压到 0.05s，瞬态退避 0.1s；
# - type 去掉多余的清空 fill（fill 本身会替换输入值）；
# - 会话目录规范化，避免同一路径因尾斜杠重复起浏览器；
# - 包裹调用默认超时收到 25s（各动作超时仍由 ACTION_TIMEOUT_MS 等单独约束）。
# ---------------------------------------------------------------------------
ACTION_TIMEOUT_MS = 8000        # click/type 等动作默认超时（毫秒）
WAIT_VISIBLE_MS = 8000          # wait_for(visible) 默认超时（毫秒）
EXTRACT_TIMEOUT_MS = 10000      # 提取文本默认超时（毫秒）
CLICK_RETRY = 2                  # 点击瞬态错误（元素脱离/重绘）上限次数
RETRY_BACKOFF = 0.10             # 重试退避秒数
POLL_INTERVAL = 0.05             # 可见性轮询间隔（秒）
SESSION_CALL_TIMEOUT = 25        # 包裹调用默认超时（秒）


def _as_bool(v):
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on", "是")


def _as_int(v, default):
    try:
        return int(v)
    except Exception:
        return default


def _safe_filename(name, fallback="download.bin"):
    """把浏览器给的文件名清洗成 Windows 安全文件名。"""
    s = str(name or "").replace("\\", "/").split("/")[-1].strip()
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s).strip(" .")
    if not s:
        s = fallback
    if len(s) > 150:
        base, ext = os.path.splitext(s)
        s = base[:150 - len(ext)] + ext
    return s


def _unique_path(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    for i in range(1, 1000):
        cand = "%s_%d%s" % (base, i, ext)
        if not os.path.exists(cand):
            return cand
    return "%s_%d%s" % (base, int(time.time()), ext)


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
                accept_downloads=True,
                args=args,
            )
            self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
            try:
                self._page.set_default_timeout(ACTION_TIMEOUT_MS)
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

    def call(self, fn, *args, timeout=SESSION_CALL_TIMEOUT, **kwargs):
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
                self._page.set_default_timeout(ACTION_TIMEOUT_MS)
            except Exception:
                pass
        return self._page

    def _locator(self, p, selector="", text=""):
        """按 selector 或可见文字解析定位器（取首个匹配）。"""
        if selector:
            return p.locator(str(selector)).first
        if text:
            return p.get_by_text(str(text), exact=False).first
        raise ValueError("需要 selector 或 text")

    def _ensure_visible(self, loc, timeout_ms, label=""):
        """动作前确认元素可见。元素尚未渲染时等一轮；存在但反复隐藏时快速失败。"""
        try:
            info = loc.evaluate(
                "el => ({exists: true, "
                "visible: !!(el.offsetParent || el.getClientRects().length)})")
            if info and info.get("exists"):
                if info.get("visible"):
                    return
                # 已存在但隐藏：短轮询等它变可见，而不是直接等满整段超时
                deadline = time.time() + max(0.5, timeout_ms / 1000.0)
                while time.time() < deadline:
                    info = loc.evaluate(
                        "el => ({visible: !!(el.offsetParent || el.getClientRects().length)})")
                    if info and info.get("visible"):
                        return
                    time.sleep(POLL_INTERVAL)
                raise RuntimeError("元素存在但当前不可见（隐藏/禁用）：%s" % (label or loc))
        except RuntimeError:
            raise
        except Exception:
            pass
        loc.wait_for(state="visible", timeout=timeout_ms)

    def open(self, url, timeout=30):
        p = self._live_page()
        if not str(url).lower().startswith(("http://", "https://", "file://", "about:", "data:")):
            url = "https://" + str(url)
        p.goto(str(url), wait_until="domcontentloaded", timeout=int(timeout) * 1000)
        if not self.headless:
            try:
                p.bring_to_front()
            except Exception:
                pass
        return ("已打开：%s\n标题：%s\n当前地址：%s"
                % (url, p.title(), p.url))

    def click(self, selector="", text="", timeout=8):
        p = self._live_page()
        loc = self._locator(p, selector, text)
        timeout_ms = max(1000, int(timeout) * 1000)
        self._ensure_visible(loc, timeout_ms, selector or text)
        last_err = None
        for attempt in range(1, CLICK_RETRY + 1):
            try:
                loc.click(timeout=timeout_ms)
                return "已点击：%s\n当前地址：%s" % (selector or text, p.url)
            except Exception as e:
                last_err = e
                if attempt >= CLICK_RETRY:
                    break
                time.sleep(RETRY_BACKOFF)
        raise last_err

    def type(self, text, selector="", enter=False, clear=False, timeout=8):
        p = self._live_page()
        if selector:
            loc = p.locator(str(selector)).first
            self._ensure_visible(loc, max(1000, int(timeout) * 1000), selector)
            # fill 会直接替换输入框的值，无需先清空一次（少一次 CDP 往返）
            loc.fill(str(text), timeout=max(1000, int(timeout) * 1000))
        else:
            if clear:
                p.keyboard.press("Control+A")
            p.keyboard.type(str(text))
        if _as_bool(enter):
            p.keyboard.press("Enter")
        return "已输入 %d 个字符%s" % (len(str(text)), " 并回车" if _as_bool(enter) else "")

    def press(self, key):
        p = self._live_page()
        p.keyboard.press(str(key))
        return "已按键：%s" % key

    def scroll(self, dy=600, dx=0):
        p = self._live_page()
        p.mouse.wheel(int(dx or 0), int(dy or 0))
        return "已滚动 dx=%s dy=%s" % (dx, dy)

    def extract(self, selector="", max_chars=6000):
        p = self._live_page()
        if selector:
            txt = p.locator(str(selector)).first.inner_text(timeout=EXTRACT_TIMEOUT_MS)
        else:
            txt = p.locator("body").inner_text(timeout=EXTRACT_TIMEOUT_MS)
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

    def download(self, url="", selector="", text="", path="", wait_timeout=60):
        """下载 url 直链，或点击 selector/text 触发浏览器下载，并保存到工作目录。"""
        timeout = max(3, min(_as_int(wait_timeout, 60), 300))
        url = str(url or "").strip()
        selector = str(selector or "").strip()
        text = str(text or "").strip()
        if not (url or selector or text):
            raise ValueError("下载需要 url、selector 或 text 之一")
        p = self._live_page()
        downloads = []

        def _on_dl(d):
            downloads.append(d)

        attached = []

        def _attach(pg):
            try:
                pg.on("download", _on_dl)
                attached.append(pg)
            except Exception:
                pass

        for pg in list(self._ctx.pages):
            _attach(pg)
        _attach(p)

        def _on_page(newpg):
            try:
                newpg.on("download", _on_dl)
            except Exception:
                pass

        page_hook_ok = False
        try:
            self._ctx.on("page", _on_page)
            page_hook_ok = True
        except Exception:
            pass

        def _pump(ms):
            try:
                p.wait_for_timeout(max(10, int(ms)))
            except Exception:
                time.sleep(max(0.01, ms / 1000.0))

        def _wait_dl(seconds):
            deadline = time.time() + max(0.0, float(seconds))
            while not downloads and time.time() < deadline:
                _pump(min(120, max(20, int((deadline - time.time()) * 1000))))
            return downloads[0] if downloads else None

        nav_ok, nav_err = False, None
        try:
            if url:
                if not url.lower().startswith(("http://", "https://", "file://")):
                    url = "https://" + url
                try:
                    p.goto(url, wait_until="commit", timeout=int(timeout * 1000))
                    nav_ok = True
                except Exception as e:
                    nav_err = e
                if not downloads:
                    msg = str(nav_err or "").lower()
                    if not nav_ok and not any(k in msg for k in ("download", "err_aborted", "frame was detached")):
                        raise RuntimeError("打开下载地址失败：%s" % str(nav_err)[:220])
                if not (selector or text):
                    if not downloads:
                        # 直接打开网址：常驻网页给 0.8 秒看是否异步触发下载；下载中断错误给 2 秒等事件
                        _wait_dl(0.8 if nav_ok else min(2.0, timeout))
                    if not downloads:
                        if nav_ok:
                            raise RuntimeError("这个网址打开的是网页，没有触发文件下载；如果页面上有下载按钮，请同时传 selector 或 text。")
                        raise RuntimeError("地址已触发下载但未捕获到下载事件：%s" % str(nav_err)[:180])
            if not downloads and (selector or text):
                if selector:
                    loc = p.locator(selector).first
                else:
                    loc = p.get_by_text(text, exact=False).first
                try:
                    loc.click(timeout=min(int(timeout * 1000), 15000))
                except Exception as e:
                    raise RuntimeError("点击下载元素失败：%s" % str(e).splitlines()[0][:180])
            if not downloads:
                _wait_dl(timeout)
            if not downloads:
                raise RuntimeError("等待下载超时（%d 秒）：没有捕获到文件下载。请确认 selector/text 点的是下载按钮或链接。" % timeout)
            dl = downloads[0]
        finally:
            for pg in attached:
                try:
                    pg.remove_listener("download", _on_dl)
                except Exception:
                    pass
            if page_hook_ok:
                try:
                    self._ctx.remove_listener("page", _on_page)
                except Exception:
                    pass

        failure = None
        try:
            failure = dl.failure()
        except Exception:
            pass
        if failure:
            raise RuntimeError("浏览器下载失败：%s" % failure)

        suggested = _safe_filename(dl.suggested_filename,
                                   "download_%s.bin" % time.strftime("%Y%m%d_%H%M%S"))
        raw_path = str(path or "").strip().strip('"').strip("'")
        if raw_path:
            if os.path.isdir(raw_path) or raw_path.endswith(("/", "\\")):
                dest = os.path.join(raw_path, suggested)
            else:
                dest = raw_path
            if not os.path.isabs(dest):
                dest = os.path.join(self.base_dir, dest)
            dest = os.path.normpath(dest)
        else:
            dest = _unique_path(os.path.join(self.base_dir, suggested))

        os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
        dl.save_as(dest)
        if not os.path.exists(dest):
            raise RuntimeError("下载已结束但文件未保存：%s" % dest)
        size = os.path.getsize(dest)
        if size < 1024:
            size_txt = "%d 字节" % size
        elif size < 1024 * 1024:
            size_txt = "%.1f KB（%d 字节）" % (size / 1024.0, size)
        else:
            size_txt = "%.2f MB（%d 字节）" % (size / 1048576.0, size)
        src = getattr(dl, "url", "") or (p.url if p else "") or url
        return ("已下载：%s\n文件名：%s\n大小：%s\n来源：%s"
                % (dest, os.path.basename(dest), size_txt, src))

    def back(self):
        p = self._live_page()
        p.go_back(wait_until="domcontentloaded", timeout=EXTRACT_TIMEOUT_MS)
        return "已后退到：%s" % p.url

    def forward(self):
        p = self._live_page()
        p.go_forward(wait_until="domcontentloaded", timeout=EXTRACT_TIMEOUT_MS)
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
            loc = p.locator(str(selector)).first
            # 快速失败：元素存在但反复隐藏时，不等满 8s 整段超时
            deadline = time.time() + WAIT_VISIBLE_MS / 1000.0
            polls = 0
            while time.time() < deadline:
                try:
                    info = loc.evaluate(
                        "el => ({exists: true, "
                        "visible: !!(el.offsetParent || el.getClientRects().length)})")
                    if info and info.get("visible"):
                        return "元素已出现：%s" % selector
                except Exception:
                    pass
                polls += 1
                if polls >= 3:
                    try:
                        info = loc.evaluate(
                            "el => ({exists: true, "
                            "visible: !!(el.offsetParent || el.getClientRects().length)})")
                        if info and info.get("exists") and not info.get("visible"):
                            raise RuntimeError("元素存在但当前不可见（隐藏/禁用）：%s" % selector)
                    except RuntimeError:
                        raise
                    except Exception:
                        pass
                time.sleep(POLL_INTERVAL)
            loc.wait_for(state="visible", timeout=WAIT_VISIBLE_MS)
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
    key = os.path.normpath(base_dir or os.getcwd())
    with _SESSION_LOCK:
        if _SESSION is None or os.path.normpath(_SESSION.base_dir) != key:
            _SESSION = BrowserSession(key)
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
        return s.call(s.click, sel, txt, timeout=_as_int(args.get("timeout"), 8))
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
                      timeout=_as_int(args.get("timeout"), 8))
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


def tool_browser_download(args, base_dir=None):
    args = args or {}
    url = str(args.get("url") or "").strip()
    sel = str(args.get("selector") or args.get("css") or "").strip()
    txt = str(args.get("text") or args.get("label") or "").strip()
    path = str(args.get("path") or args.get("output") or args.get("save_path") or "").strip()
    timeout = _as_int(args.get("timeout"), 60)
    if not (url or sel or txt):
        return "浏览器下载失败：至少需要 url、selector 或 text 之一。"
    try:
        s = _session(base_dir)
        return s.call(s.download, url=url, selector=sel, text=txt, path=path,
                      wait_timeout=timeout, timeout=max(20, min(timeout, 300) + 20))
    except Exception as e:
        return "浏览器下载失败：%s" % e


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
