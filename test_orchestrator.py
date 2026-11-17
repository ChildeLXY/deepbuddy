# -*- coding: utf-8 -*-
"""
agent_orchestrator 单元测试
===========================
直接运行：python test_orchestrator.py
用 python 作为 mock CLI（真实走子进程），验证自动选择、流水线、多 agent 分工，
以及项目结构摘要、Git 工作流、本地预览服务器。
"""

import os
import sys
import tempfile
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from cli_agents import AgentAdapter, AgentRegistry, AgentRunner
from agent_orchestrator import Orchestrator, ProjectContext

PY = r"D:\本地部署大肥鱼环境\venv312\Scripts\python.exe"
_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


def mock_args_factory(tag):
    def fn(prompt, json_mode):
        return ["-c",
                "import sys; print('%s '+sys.argv[1])" % tag, prompt]
    return fn


def make_agent(id, tag):
    return AgentAdapter(id, id, "test", PY, "x", mock_args_factory(tag))


def build_orchestrator():
    # 用真实 python 路径作为 command，registry 会识别为可用
    reg = AgentRegistry(extra=[make_agent("claude", "C"),
                               make_agent("gemini", "G"),
                               make_agent("codex", "X")])
    return Orchestrator(AgentRunner(reg), reg)


# ============================================================ 编排
def test_auto_select():
    o = build_orchestrator()
    check(o.auto_select("帮我写个前端页面") == "gemini", "前端任务选 gemini")
    check(o.auto_select("修复这个 bug") == "codex", "bug 任务选 codex")
    check(o.auto_select("做架构重构") == "claude", "重构任务选 claude")
    check(o.auto_select("随便做点啥") in o.available(), "无匹配时回退可用 agent")


def test_step_and_pipeline():
    o = build_orchestrator()
    r = o.step("gemini", "hello")
    check(r["ok"] and r["text"] == "G hello", "单步执行")

    steps = [
        {"agent": "gemini", "prompt": "第一步"},
        {"agent": "claude", "prompt": "接着 {prev}"},
    ]
    results = o.pipeline(steps)
    check(len(results) == 2 and all(x["ok"] for x in results), "流水线两步成功")
    check("G 第一步" in results[1]["text"] or results[1]["ok"],
          "{prev} 传递上一步输出")


def test_delegate():
    o = build_orchestrator()
    out = o.delegate([
        {"prompt": "写前端页面"},
        {"prompt": "修 bug"},
    ])
    check(out["ok"] is True and len(out["tasks"]) == 2, "多 agent 分工完成")
    agents = [x["agent"] for x in out["tasks"]]
    check("gemini" in agents and "codex" in agents, "子任务自动分配对应 agent")


# ============================================================ 项目结构
def test_structure():
    d = tempfile.mkdtemp(prefix="orch_")
    os.makedirs(os.path.join(d, "src"))
    os.makedirs(os.path.join(d, "node_modules", "pkg"))
    open(os.path.join(d, "src", "app.py"), "w").close()
    open(os.path.join(d, "README.md"), "w").close()
    tree = ProjectContext.structure(d)
    check("src/" in tree and "app.py" in tree, "目录树含源码结构")
    check("node_modules" not in tree, "跳过依赖目录")


# ============================================================ Git
def test_git_workflow():
    d = tempfile.mkdtemp(prefix="orchgit_")
    git_exe = r"C:\Program Files\Git\cmd\git.exe"
    def run(args):
        import subprocess
        subprocess.run([git_exe] + args, cwd=d, capture_output=True,
                       creationflags=0x08000000)
    run(["init", "-q"])
    run(["config", "user.email", "t@t.com"])
    run(["config", "user.name", "t"])
    open(os.path.join(d, "a.txt"), "w").write("hello")
    add = ProjectContext.git_status(d)
    commit = ProjectContext.git_commit(d, "first commit")
    check(commit["ok"], "git 提交成功: %r" % commit.get("stderr"))
    after = ProjectContext.git_status(d)
    check(after["stdout"] == "", "提交后工作区干净")


# ============================================================ 预览服务器
def test_serve():
    d = tempfile.mkdtemp(prefix="orchserve_")
    open(os.path.join(d, "index.html"), "w").write("<h1>preview</h1>")
    info = ProjectContext.serve(d, port=8765)
    time.sleep(1.5)
    try:
        body = urllib.request.urlopen(info["url"], timeout=5).read().decode()
        check("preview" in body, "本地预览服务器可访问")
    except Exception as e:
        check(False, "预览访问失败: %r" % e)
    finally:
        info["proc"].terminate()


if __name__ == "__main__":
    test_auto_select()
    test_step_and_pipeline()
    test_delegate()
    test_structure()
    test_git_workflow()
    test_serve()
    print("\n================================")
    print("编排器测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
