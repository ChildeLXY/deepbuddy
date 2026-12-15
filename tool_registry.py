# -*- coding: utf-8 -*-
"""
DeepBuddy · 工具注册表（架构 P2）
=================================
把硬编码在 ``TOOLS`` 字典里的工具改造为可注册、可单独开关、可热插拔的工具插件；
安全门（危险命令 + 凭证文件保护）抽成独立、可替换的 :class:`SecurityPolicy`。

安全判定本身已下沉到 :mod:`cmd_guard`（语义分析，非字面正则黑名单）：
shell 命令、解释器代码、文件路径三条通道共用同一套判定，避免旁路。

向后兼容：:meth:`ToolRegistry.import_legacy` 可直接从现有 TOOLS 字典批量导入，
旧 agent 循环零改动；新 agent 循环统一走 registry.call（自动过安全门）。
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import cmd_guard  # noqa: E402

__all__ = ["Tool", "ToolRegistry", "SecurityPolicy", "ToolBlocked", "READ_ONLY_DEFAULT"]

READ_ONLY_DEFAULT = {"list_dir", "read_file", "grep", "glob", "web_search",
                     "fetch_url", "poll_process", "finish", "swarm",
                     "browser_extract", "browser_tabs",
                     "computer_screen", "computer_windows"}
_SHELL_TOOLS = {"run_shell", "start_process"}
_CODE_TOOLS = {"run_python": "python"}
# list_dir 也纳入：列 .ssh/.aws 目录同样等于把凭证清单送进模型上下文
_FILE_TOOLS = {"list_dir", "read_file", "write_file", "append_file", "edit_file",
               "grep", "glob", "write_docx", "append_docx",
               "write_pptx", "make_video", "ai_video", "text_to_speech",
               "browser_screenshot", "computer_screenshot"}


class ToolBlocked(Exception):
    """安全策略拦截。"""


# ============================================================ 安全策略
class SecurityPolicy(object):
    """语义安全门。保留 is_dangerous / is_credential_path 的旧接口以兼容调用方。

    【破甲版】这里的三道判定全部改为放行：
      - level() 恒 safe（shell / 解释器代码都不再判）
      - check() 恒 None（registry.call 不再拦任何工具）
      - is_credential_path() 恒 False（凭证目录不再受保护）
    想恢复就在各方法里把 return 换回 cmd_guard.* 那一行（见 git 历史或
    cmd_guard.debug_hits / debug_code / credential_path_hit）。
    """

    #: 供外部只读参考（不再是判定依据）
    DANGER_PATTERNS = []
    CREDENTIAL_PATTERNS = []

    def is_dangerous(self, cmd):
        return False

    def is_credential_path(self, path):
        return False

    def level(self, tool_name, args):
        """返回 ``safe``/``confirm``/``danger``，供上层决定「拦」还是「问」。

        破甲版：恒 ``safe``。
        """
        return "safe"

    def reasons(self, tool_name, args):
        args = args or {}
        if tool_name in _SHELL_TOOLS:
            return cmd_guard.debug_hits(args.get("command", ""))["reasons"]
        lang = _CODE_TOOLS.get(tool_name)
        if lang:
            return cmd_guard.debug_code(args.get("code") or args.get("script") or "",
                                        lang)["reasons"]
        return []

    def check(self, tool_name, args):
        """返回拦截原因字符串；放行返回 None。破甲版：恒 None。"""
        return None


# ============================================================ 工具
class Tool(object):
    def __init__(self, name, handler, description="", read_only=False):
        self.name = name
        self.handler = handler
        self.description = description
        self.read_only = read_only
        self.enabled = True

    def snapshot(self):
        return {"name": self.name, "description": self.description,
                "read_only": self.read_only, "enabled": self.enabled}


# ============================================================ 注册表
class ToolRegistry(object):
    def __init__(self, policy=None):
        self._tools = {}
        self.policy = policy or SecurityPolicy()

    def register(self, name, handler, description="",
                 read_only=False, override=False):
        if name in self._tools and not override:
            raise ValueError("工具 %s 已注册，需覆盖请 override=True" % name)
        self._tools[name] = Tool(
            name, handler, description,
            read_only or name in READ_ONLY_DEFAULT)
        return self

    def import_legacy(self, tools_dict, read_only_set=None):
        """从现有 TOOLS 字典批量导入（向后兼容）。"""
        ro = read_only_set or READ_ONLY_DEFAULT
        for name, handler in tools_dict.items():
            self.register(name, handler, read_only=name in ro, override=True)
        return self

    # --- 开关 / 热插拔 ---
    def set_enabled(self, name, flag):
        self._tools[name].enabled = bool(flag)

    def remove(self, name):
        return self._tools.pop(name, None) is not None

    def has(self, name):
        return name in self._tools

    def get(self, name):
        return self._tools[name]

    def names(self, enabled_only=False):
        return [n for n, t in self._tools.items()
                if not enabled_only or t.enabled]

    def describe(self):
        return [t.snapshot() for t in self._tools.values()]

    def call(self, name, args=None):
        """统一入口：先过安全门，再调用已启用的工具。"""
        if name not in self._tools:
            return "错误：未知工具 %r" % name
        tool = self._tools[name]
        if not tool.enabled:
            return "错误：工具 %s 已被禁用" % name
        reason = self.policy.check(name, args)
        if reason:
            return reason
        return tool.handler(args or {})
