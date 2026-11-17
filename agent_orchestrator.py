# -*- coding: utf-8 -*-
"""
DeepBuddy · 多 agent 编排 + ADE 工具（zcode 风格）
==================================================
对应 ZCode 的多智能体编排与智能体开发环境：
- :class:`Orchestrator` 在多个 CLI agent 间选择/切换，支持流水线与多 agent 分工，
  并能按任务类型自动推荐最合适的 agent（Vibe Coding 编排雏形）。
- :class:`ProjectContext` 提供全上下文感知：项目结构摘要、Git 工作流、本地预览。

纯标准库，建立在 cli_agents.AgentRunner 之上。
"""

import os
import sys
import shutil
import subprocess

from cli_agents import AgentRegistry, AgentRunner

__all__ = ["Orchestrator", "ProjectContext"]

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv",
              "dist", "build", ".idea", ".vscode"}


# ============================================================ 编排器
class Orchestrator(object):
    # 任务关键词 -> 推荐 agent（按优先级）
    _RULES = [
        ("gemini", ("前端", "页面", "css", "html", "ui", "样式", "设计稿", "组件")),
        ("claude", ("重构", "架构", "多文件", "迁移", "设计", "模块", "系统")),
        ("codex", ("bug", "修复", "报错", "诊断", "排查", "错误", "异常", "fix")),
        ("opencode", ("开源", "自定义", "脚本", "插件")),
    ]

    def __init__(self, runner=None, registry=None):
        self.registry = registry or AgentRegistry()
        self.runner = runner or AgentRunner(self.registry)

    def available(self):
        return self.registry.available_agents()

    def auto_select(self, task_desc):
        """按任务类型推荐 agent；只在已安装的里面选，没有则返回 None。"""
        avail = set(self.available())
        low = (task_desc or "").lower()
        for agent, kws in self._RULES:
            if agent in avail and any(k in low for k in kws):
                return agent
        return next(iter(avail), None)

    def step(self, agent_id, prompt, cwd=None, timeout=None, json_mode=False):
        return self.runner.run(agent_id, prompt, cwd, timeout, json_mode)

    def pipeline(self, steps, cwd=None, stop_on_fail=True):
        """多步流水线：steps=[{'agent':id,'prompt':...}]，顺序执行。
        prompt 中可用 {prev} 引用上一步输出。"""
        results = []
        prev = ""
        for s in steps:
            prompt = s["prompt"].replace("{prev}", prev)
            r = self.runner.run(s["agent"], prompt,
                                s.get("cwd", cwd), s.get("timeout"),
                                s.get("json_mode", False))
            results.append(r)
            if stop_on_fail and not r["ok"]:
                break
            prev = r.get("text", "")
        return results

    def delegate(self, subtasks, cwd=None):
        """多 agent 分工：每个子任务未指定 agent 时自动选择，汇总结果。"""
        results = []
        for st in subtasks:
            agent = st.get("agent") or self.auto_select(st["prompt"])
            if not agent:
                results.append({"ok": False,
                                "error": "无可用 agent，请先安装 CLI"})
                continue
            r = self.runner.run(agent, st["prompt"], st.get("cwd", cwd),
                                st.get("timeout"))
            r["agent"] = agent
            results.append(r)
        return {
            "ok": all(r["ok"] for r in results),
            "tasks": results,
            "summary": [{"agent": r.get("agent"), "ok": r["ok"],
                         "text": r.get("text", "")[:200]} for r in results],
        }


# ============================================================ ADE 工具
class ProjectContext(object):
    """全上下文感知：项目结构、Git、本地预览。"""

    @staticmethod
    def structure(root, max_depth=3, max_entries=200):
        """生成目录树摘要（跳过依赖/构建目录），供 agent 理解项目结构。"""
        lines = []
        count = [0]

        def walk(d, depth, prefix=""):
            if depth > max_depth or count[0] >= max_entries:
                return
            try:
                entries = sorted(os.listdir(d))
            except Exception:
                return
            dirs = [e for e in entries if os.path.isdir(os.path.join(d, e))
                    and e not in _SKIP_DIRS]
            files = [e for e in entries if os.path.isfile(os.path.join(d, e))]
            for e in dirs + files:
                if count[0] >= max_entries:
                    return
                count[0] += 1
                lines.append("%s%s" % (prefix, e) + ("/" if e in dirs else ""))
                if e in dirs:
                    walk(os.path.join(d, e), depth + 1, prefix + "  ")

        lines.append(os.path.basename(root.rstrip("/\\")) + "/")
        walk(root, 1)
        return "\n".join(lines)

    @staticmethod
    def _git_exe():
        """解析 git：先 PATH，再常见安装目录（当前精简 PATH 环境兜底）。"""
        found = shutil.which("git")
        if found:
            return found
        for c in (r"C:\Program Files\Git\cmd\git.exe",
                  r"C:\Program Files (x86)\Git\cmd\git.exe"):
            if os.path.isfile(c):
                return c
        return "git"

    @staticmethod
    def _git(root, args, timeout=30):
        git_exe = ProjectContext._git_exe()
        try:
            r = subprocess.run([git_exe] + args, cwd=root,
                               capture_output=True, text=True, timeout=timeout,
                               creationflags=_NO_WINDOW)
            return {"ok": r.returncode == 0, "returncode": r.returncode,
                    "stdout": r.stdout.strip(), "stderr": r.stderr.strip()}
        except Exception as e:
            return {"ok": False, "error": "%r" % e}

    @classmethod
    def git_status(cls, root):
        return cls._git(root, ["status", "--short"])

    @classmethod
    def git_diff(cls, root):
        return cls._git(root, ["diff"])

    @classmethod
    def git_commit(cls, root, message, add_all=True):
        if add_all:
            cls._git(root, ["add", "-A"])
        return cls._git(root, ["commit", "-m", message])

    @staticmethod
    def serve(root, port=8000):
        """起本地静态服务器用于实时预览，返回 Popen（守护，无窗口）。"""
        py = sys.executable
        proc = subprocess.Popen(
            [py, "-m", "http.server", str(port), "--bind", "127.0.0.1"],
            cwd=root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW)
        return {"pid": proc.pid, "url": "http://127.0.0.1:%d" % port,
                "proc": proc}
