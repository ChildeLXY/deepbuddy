# -*- coding: utf-8 -*-
"""V1.5.0 组件加载器：把已启用组件目录注入 ``sys.path``，按首次使用门禁返回中文提示。

设计约束：
  * 纯标准库 + ``components``，不 import webview / 主程序，可独立单测；
  * 幂等：重复 activate 不会在 ``sys.path`` 里堆重复项；
  * 单个组件路径异常不影响启动，其余组件照常加载；
  * 线程安全：内部用一把 RLock 保护激活表与 sys.path 操作。
"""
from __future__ import annotations

import importlib
import os
import sys
import threading

try:  # 组件内核（同目录，无第三方依赖）
    import components as _comp
except Exception:  # pragma: no cover - 隔离环境下内核可能不可用
    _comp = None


# 组件入口模块名 -> 组件 id（与 components.py 的 catalog 对齐）
MODULE_COMPONENTS = {
    "voice_input": "voice-input",
    "browser_tools": "browser-automation",
    "media_tools": "media-tools",
    "office_tools": "office-docs",
    "llama_runtime": "local-model",
}

# 组件 id -> 入口模块名（反向表）
COMPONENT_MODULES = {cid: mod for mod, cid in MODULE_COMPONENTS.items()}

# 工具名 -> 组件 id 或候选列表（任一放行即视为可用）。
TOOL_COMPONENTS = {
    # 浏览器自动化
    "browser_open": "browser-automation",
    "browser_click": "browser-automation",
    "browser_type": "browser-automation",
    "browser_extract": "browser-automation",
    "browser_screenshot": "browser-automation",
    "browser_download": "browser-automation",
    "browser_scroll": "browser-automation",
    "browser_press": "browser-automation",
    "browser_back": "browser-automation",
    "browser_forward": "browser-automation",
    "browser_tabs": "browser-automation",
    "browser_switch_tab": "browser-automation",
    "browser_wait": "browser-automation",
    "browser_close": "browser-automation",
    # 图片 / 视频 / 配音
    "make_video": "media-tools",
    "ai_video": "media-tools",
    "text_to_speech": "media-tools",
    # Office 文档（PPT 可由 office-docs 或 media-tools 提供）
    "write_docx": "office-docs",
    "append_docx": "office-docs",
    "write_pptx": ["office-docs", "media-tools"],
}

_LOCK = threading.RLock()
_MANAGER = None
# cid -> {"version": str, "dirs": [绝对目录, ...]}
_ACTIVE = {}


# --------------------------------------------------------------------------
# 管理器注入
# --------------------------------------------------------------------------
def set_manager(cm):
    """注入 ComponentManager 单例（deepbuddy 的 ``_components()`` 创建后调用）。"""
    global _MANAGER
    with _LOCK:
        _MANAGER = cm


def _manager(cm=None):
    return cm if cm is not None else _MANAGER


# --------------------------------------------------------------------------
# 异常与缺失代理
# --------------------------------------------------------------------------
class ComponentMissingError(Exception):
    """组件未安装 / 未启用，调用方应把它转成中文可操作提示。"""

    def __init__(self, cid, message=""):
        self.cid = str(cid or "")
        super().__init__(message or "组件「%s」未安装或未启用" % self.cid)


class MissingProxy:
    """组件不可用时的占位对象：任何属性访问 / 调用都抛 ComponentMissingError。"""

    def __init__(self, cid):
        object.__setattr__(self, "_missing_cid", str(cid or ""))

    def __getattr__(self, name):
        raise ComponentMissingError(self._missing_cid)

    def __call__(self, *args, **kwargs):
        raise ComponentMissingError(self._missing_cid)

    def __repr__(self):
        return "<MissingProxy %s>" % self._missing_cid


def _is_missing(mod):
    return isinstance(mod, MissingProxy)


# --------------------------------------------------------------------------
# 模块加载
# --------------------------------------------------------------------------
def optional_import(module_name, cid):
    """导入入口模块；失败返回 :class:`MissingProxy`（不抛 ImportError）。"""
    try:
        return importlib.import_module(module_name)
    except ImportError:
        return MissingProxy(cid)
    except Exception:
        # 组件内部第三方依赖缺失等其它导入问题，同样按缺失处理，避免炸掉启动
        return MissingProxy(cid)


# --------------------------------------------------------------------------
# 路径激活
# --------------------------------------------------------------------------
def _component_dirs(mgr, cid):
    """返回已启用组件的版本目录及其 vendor / runtime 子目录（存在的才返回）。"""
    base = mgr.active_path(cid)
    if not base:
        return []
    dirs = [base]
    for sub in ("vendor", "runtime"):
        d = os.path.join(base, sub)
        if os.path.isdir(d):
            dirs.append(d)
    return dirs


def activate(root=None, app_version="0.0.0", cm=None):
    """把已安装且启用的组件目录插到 ``sys.path`` 最前（幂等、去重、隔离异常）。

    :param root: 组件根目录（仅当未注入管理器、且可用 components 内核时用来创建管理器）
    :param app_version: 当前应用版本号
    :param cm: 可选的 ComponentManager 实例
    """
    global _MANAGER
    mgr = _manager(cm)
    if mgr is None and root and _comp is not None:
        try:
            mgr = _comp.ComponentManager(root, app_version=app_version)
            _MANAGER = mgr
        except Exception:
            mgr = None
    if mgr is None:
        return

    with _LOCK:
        old_dirs = []
        for info in _ACTIVE.values():
            old_dirs.extend(info.get("dirs") or [])

        new_active = {}
        new_dirs = []
        try:
            entries = mgr.list_components()
        except Exception:
            entries = []

        for comp in entries:
            cid = str(comp.get("id") or "").strip().lower()
            if not cid or not comp.get("installed") or not comp.get("enabled", True):
                continue
            try:
                dirs = _component_dirs(mgr, cid)
                if dirs:
                    new_active[cid] = {"version": comp.get("version") or "", "dirs": dirs}
                    new_dirs.extend(dirs)
            except Exception:
                # 单个组件目录异常不影响其它组件与启动流程
                continue

        # 清理旧位置重复项：先把旧激活目录从 sys.path 移除，再去重插入新目录
        for d in old_dirs:
            while d in sys.path:
                sys.path.remove(d)
        seen = set()
        for d in new_dirs:
            if d and d not in seen:
                seen.add(d)
                sys.path.insert(0, d)

        _ACTIVE.clear()
        _ACTIVE.update(new_active)

        # Playwright 浏览器目录默认指到用户目录（不覆盖用户自己设置的值）。
        if not getattr(sys, "frozen", False):
            os.environ.setdefault(
                "PLAYWRIGHT_BROWSERS_PATH",
                os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                             "ms-playwright"),
            )


def component_dir(cid):
    """已激活组件的版本目录；未激活返回 None。"""
    cid = str(cid or "").strip().lower()
    with _LOCK:
        info = _ACTIVE.get(cid)
        return info["dirs"][0] if info and info.get("dirs") else None


def active_dirs():
    """当前激活的全部组件目录（版本目录 + vendor + runtime），保持插入顺序。"""
    with _LOCK:
        out = []
        for info in _ACTIVE.values():
            out.extend(info.get("dirs") or [])
        return list(out)


def is_ready(cid):
    """组件是否放行（已安装启用，或 1.4.x 源码环境内置模块回退）。"""
    return gate_text(cid) == ""


# --------------------------------------------------------------------------
# 首次使用门禁
# --------------------------------------------------------------------------
def _fmt_size(size):
    try:
        mb = float(size or 0) / 1024.0 / 1024.0
    except Exception:
        mb = 0.0
    if mb <= 0:
        return "约 0 MB"
    if mb >= 1:
        return "约 %.1f MB" % mb
    return "约 %d KB" % int(mb * 1024)


def _need_install_text(res):
    name = res.get("name") or res.get("id") or "可选组件"
    size = _fmt_size(res.get("size") or 0)
    return ("「%s」组件尚未安装（%s）。请打开「设置 → 组件中心」下载并启用后再使用。"
            % (name, size))


def gate_text(cid, cm=None, feature="", any_of=None):
    """门禁结果：放行返回 ""；否则返回中文可操作提示。

    :param cid: 组件 id
    :param cm: 可选 ComponentManager
    :param feature: 面向用户的功能名（预留）
    :param any_of: 候选组件 id 列表；任一放行即返回 ""
    """
    candidates = list(any_of) if any_of else [cid]
    fallback = "组件暂不可用，请稍后到「设置 → 组件中心」重试"
    for c in candidates:
        c = str(c or "").strip().lower()
        if not c:
            continue
        mgr = _manager(cm)
        if mgr is None:
            fallback = "组件「%s」暂不可用，请稍后到「设置 → 组件中心」重试" % c
            continue
        try:
            res = mgr.gate(c)
        except Exception:
            res = {"ok": False, "id": c, "error": "组件「%s」状态查询失败" % c}
        if res.get("ok") and res.get("installed"):
            return ""  # 已安装启用，或 bundled 内置模块回退放行
        if res.get("ok") and res.get("need_install"):
            return _need_install_text(res)
        # 多个候选时，记下第一条不可用原因，继续看下一个
        fallback = res.get("error") or ("组件「%s」不可用" % c)
    return fallback


def gate_for_tool(tool):
    """按工具名查门禁；未登记工具直接放行。"""
    mapping = TOOL_COMPONENTS.get(tool)
    if mapping is None:
        return ""
    if isinstance(mapping, list):
        return gate_text(mapping[0], any_of=mapping)
    return gate_text(mapping)


def ensure_ready(cid):
    """门禁不放行时抛 :class:`ComponentMissingError`。"""
    msg = gate_text(cid)
    if msg:
        raise ComponentMissingError(cid, msg)
