# -*- coding: utf-8 -*-
"""
DeepBuddy · 多 CLI agent 适配层（zcode 风格）
=============================================
把业界主流命令行编码智能体统一成可 headless 调用的 agent，对应 ZCode 的
多智能体框架：Claude Code / Gemini CLI / Codex / OpenCode。

三块：
- :class:`AgentAdapter` 描述一个 CLI（命令、headless 参数、安装方式、擅长场景）
- :class:`AgentRegistry` 注册表 + 能力探测（未安装的标记 unavailable，不报错）
- :class:`AgentRunner` 子进程 headless 运行任务、回收结果，带超时与无窗口

设计要点：纯标准库；子进程用参数列表（不 shell，避免注入）；默认 text 输出
（跨版本最稳），JSON 可选；CLI 未安装时优雅降级并给出安装命令。
"""

import os
import sys
import json
import shutil
import subprocess
import time

__all__ = ["AgentAdapter", "AgentRegistry", "AgentRunner", "AgentResultError"]

# Windows 下不弹黑框
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class AgentResultError(Exception):
    """agent 运行错误（未安装/超时/非零退出等）。"""


# ============================================================ 适配器
class AgentAdapter(object):
    """单个 CLI agent 的描述与命令构造。"""

    def __init__(self, id, name, provider, command, npm_package,
                 headless, version_flag="--version",
                 strengths="", scenarios="", json_flag=None):
        self.id = id
        self.name = name
        self.provider = provider
        self.command = command            # PATH 中的可执行名
        self.npm_package = npm_package
        self._headless = headless        # 构造 headless 参数的函数 (prompt,json)->list
        self.version_flag = version_flag
        self.strengths = strengths
        self.scenarios = scenarios
        self.json_flag = json_flag       # 支持 JSON 输出时的参数，否则 None

    def version_args(self):
        return [self.command, self.version_flag]

    def headless_args(self, prompt, json_mode=False):
        """返回参数列表（不含可执行路径，运行时再解析完整路径）。"""
        return self._headless(prompt, json_mode)

    def install_command(self):
        return "npm install -g %s" % self.npm_package


# ---- 四个内置适配器的 headless 参数构造（命令已逐一核实）----
def _claude_args(prompt, json_mode):
    a = ["-p", prompt]
    if json_mode:
        a += ["--output-format", "json"]
    return a


def _gemini_args(prompt, json_mode):
    a = ["-p", prompt]
    if json_mode:
        a += ["--output-format", "json"]
    return a


def _codex_args(prompt, json_mode):
    # codex exec 为非交互全自动模式
    return ["exec", prompt]


def _opencode_args(prompt, json_mode):
    return ["run", prompt]


BUILTIN_ADAPTERS = [
    AgentAdapter(
        "claude", "Claude Code", "Anthropic", "claude",
        "@anthropic-ai/claude-code", _claude_args,
        strengths="跨文件推理强，复杂多步自主执行，代码整洁可维护",
        scenarios="架构重构、遗留系统升级、复杂多文件变更",
        json_flag="--output-format json"),
    AgentAdapter(
        "gemini", "Gemini CLI", "Google", "gemini",
        "@google/gemini-cli", _gemini_args,
        strengths="前端开发强，超大上下文，原生多模态，内置联网",
        scenarios="前端页面、设计稿转代码、Google 生态项目",
        json_flag="--output-format json"),
    AgentAdapter(
        "codex", "Codex", "OpenAI", "codex",
        "@openai/codex", _codex_args,
        strengths="Bug 修复与深度诊断，代码分析能力突出",
        scenarios="Bug 修复、深度问题排查、代码诊断优化"),
    AgentAdapter(
        "opencode", "OpenCode", "开源社区", "opencode",
        "opencode-ai", _opencode_args,
        strengths="轻量灵活，支持多种 LLM 后端，社区驱动",
        scenarios="开源项目、自定义模型集成、工作流定制"),
]


# ============================================================ 注册表
class AgentRegistry(object):
    def __init__(self, extra=None):
        self._adapters = {}
        for a in BUILTIN_ADAPTERS:
            self._adapters[a.id] = a
        for a in (extra or []):
            self._adapters[a.id] = a

    def get(self, id):
        if id not in self._adapters:
            raise AgentResultError("未知 agent %r" % id)
        return self._adapters[id]

    def resolve_path(self, adapter):
        """解析可执行文件完整路径，找不到返回 None。"""
        return shutil.which(adapter.command)

    def probe(self, adapter):
        """探测单个 agent：是否安装、可执行路径、版本。"""
        path = self.resolve_path(adapter)
        info = {"id": adapter.id, "name": adapter.name,
                "available": path is not None, "path": path, "version": ""}
        if not path:
            return info
        try:
            r = subprocess.run([path, adapter.version_flag],
                               capture_output=True, text=True,
                               timeout=10, creationflags=_NO_WINDOW)
            info["version"] = (r.stdout or r.stderr or "").strip().splitlines()[0] \
                if (r.stdout or r.stderr) else ""
        except Exception:
            info["version"] = ""
        return info

    def list_agents(self):
        """全部 agent 清单（含可用状态与安装命令）。"""
        out = []
        for a in self._adapters.values():
            info = self.probe(a)
            info.update({"provider": a.provider,
                         "strengths": a.strengths,
                         "scenarios": a.scenarios,
                         "install": a.install_command()})
            out.append(info)
        return out

    def available_agents(self):
        return [x["id"] for x in self.list_agents() if x["available"]]


# ============================================================ 运行器
class AgentRunner(object):
    def __init__(self, registry=None, default_timeout=600):
        self.registry = registry or AgentRegistry()
        self.default_timeout = default_timeout

    def run(self, agent_id, prompt, cwd=None, timeout=None, json_mode=False):
        """headless 运行一个任务，返回结果字典。

        :returns: {ok, agent, text, data, returncode, error, elapsed, path}
        """
        adapter = self.registry.get(agent_id)
        path = self.registry.resolve_path(adapter)
        if not path:
            return {"ok": False, "agent": agent_id, "text": "",
                    "data": None, "returncode": None, "elapsed": 0,
                    "error": "agent 未安装。安装命令：%s" % adapter.install_command()}

        args = [path] + adapter.headless_args(prompt, json_mode)
        workdir = cwd if (cwd and os.path.isdir(cwd)) else None
        t0 = time.time()
        try:
            r = subprocess.run(args, cwd=workdir, capture_output=True,
                               text=True, encoding="utf-8", errors="replace",
                               timeout=timeout or self.default_timeout,
                               creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired:
            return {"ok": False, "agent": agent_id, "text": "", "data": None,
                    "returncode": None, "elapsed": round(time.time() - t0, 1),
                    "error": "超时（%ss）" % (timeout or self.default_timeout)}
        except Exception as e:
            return {"ok": False, "agent": agent_id, "text": "", "data": None,
                    "returncode": None, "elapsed": round(time.time() - t0, 1),
                    "error": "运行失败: %r" % e}

        elapsed = round(time.time() - t0, 1)
        text = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        data = self._try_json(text) if json_mode else None
        ok = r.returncode == 0
        return {
            "ok": ok, "agent": agent_id, "path": path,
            "text": self._extract_text(text, data), "raw": text, "data": data,
            "returncode": r.returncode, "elapsed": elapsed,
            "error": "" if ok else ((err or text)[:500]),
        }

    @staticmethod
    def _try_json(text):
        try:
            return json.loads(text)
        except Exception:
            return None

    @staticmethod
    def _extract_text(text, data):
        """JSON 模式下优先取结果正文，取不到再用全文。"""
        if isinstance(data, dict):
            for key in ("result", "text", "message", "response"):
                v = data.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
        return text
