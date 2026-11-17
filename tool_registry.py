# -*- coding: utf-8 -*-
"""
DeepBuddy · 工具注册表（架构 P2）
=================================
把硬编码在 ``TOOLS`` 字典里的工具改造为可注册、可单独开关、可热插拔的工具插件；
安全门（危险命令 + 凭证文件保护）抽成独立、可替换的 :class:`SecurityPolicy`。

向后兼容：:meth:`ToolRegistry.import_legacy` 可直接从现有 TOOLS 字典批量导入，
旧 agent 循环零改动；新 agent 循环统一走 registry.call（自动过安全门）。
"""

import re

__all__ = ["Tool", "ToolRegistry", "SecurityPolicy", "ToolBlocked", "READ_ONLY_DEFAULT"]

READ_ONLY_DEFAULT = {"list_dir", "read_file", "web_search",
                     "fetch_url", "poll_process", "finish"}
_SHELL_TOOLS = {"run_shell", "start_process"}
_FILE_TOOLS = {"read_file", "write_file", "append_file", "write_docx"}


class ToolBlocked(Exception):
    """安全策略拦截。"""


# ============================================================ 安全策略
class SecurityPolicy(object):
    DANGER_PATTERNS = [
        r"\bformat\s+[a-z]:", r"\bdiskpart\b", r"\breg\s+delete\b", r"\bbcdedit\b",
        r"\brmdir\s+/s\b", r"\brd\s+/s\b", r"\bdel\s+/[sfq]\b.*(system32|windows)",
        r"\bcipher\s+/w\b", r"\bshutdown\s+/[rsp]\b", r"\bvssadmin\b",
        r"Remove-Item.*-Recurse.*(C:\\\\Windows|C:/Windows)",
    ]
    CREDENTIAL_PATTERNS = [
        r"\.env($|\.)", r"\.pem$", r"\.key$", r"\.pfx$", r"\.p12$",
        r"id_rsa", r"id_ed25519", r"credential", r"secret", r"\.netrc",
        r"\.npmrc", r"\.pypirc", r"password", r"apikey", r"api_key",
        r"token", r"_auth", r"\.git-credentials", r"\.ssh[/\\]",
    ]

    def is_dangerous(self, cmd):
        low = (cmd or "").lower()
        return any(re.search(p, low, re.I) for p in self.DANGER_PATTERNS)

    def is_credential_path(self, path):
        low = (path or "").lower().replace("\\", "/")
        name = low.rsplit("/", 1)[-1]
        if re.search(r"\.ssh[/\\]", low):
            return True
        return any(re.search(p, name) for p in self.CREDENTIAL_PATTERNS)

    def check(self, tool_name, args):
        """返回拦截原因字符串；放行返回 None。"""
        args = args or {}
        if tool_name in _SHELL_TOOLS:
            cmd = args.get("command", "")
            if self.is_dangerous(cmd):
                return "安全策略拦截：检测到危险命令。"
        if tool_name in _FILE_TOOLS:
            p = args.get("path", "")
            if self.is_credential_path(p):
                return "安全策略拦截：凭证/密钥文件受保护，禁止读写。"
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
