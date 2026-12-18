# -*- coding: utf-8 -*-
"""
run_task 原生工具调用端到端测试（P0-2，stub 模型，不联网）
==========================================================
只替换模型调用（db.chat），其余全走真实代码：run_task → _run_native_loop →
参数层 → 安全门 → 沙箱 → 工具本体 → 事件流 → 上下文裁剪。

验的四件事：
1. 一轮回来 3 个 tool_calls 时，3 个都执行、都回灌 role:tool，模型调用只花 2 次
   （原来 JSON 协议要 3 次往返）；
2. 请求真的带了 tools schema，且 ask 模式只发只读子集；
3. 并行调用里有一个参数坏掉，不影响其它两个；
4. finish 的「谎报产出」拦截、以及模型绕过 tools 写 JSON 时的回退都正常。
"""
import copy
import json
import os
import re
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

FAIL = []
DOCS = os.path.join(BASE, "docs")
DRAFT = os.path.join(DOCS, "architecture-v132.md")


def check(cond, label):
    if cond:
        print("  [ OK ] " + label)
    else:
        FAIL.append(label)
        print("  [FAIL] " + label)


class Script(object):
    """按顺序吐出预设的原生响应，并把每次请求的 messages / tools 存下来。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, messages, **kw):
        self.requests.append({"messages": copy.deepcopy(messages),
                              "tools": copy.deepcopy(kw.get("tools") or [])})
        if not self.replies:
            return {"content": "脚本已用尽", "thinking": "", "tool_calls": []}
        return self.replies.pop(0)


def run(script, text="测试任务", mode="agent"):
    tid = db._new_task()
    db.chat = script
    db.run_task(tid, text, "stub#cpp", None, mode)
    return tid


def events(tid, kind):
    return [e for e in db.TASKS[tid]["events"] if e.get("kind") == kind]


def native(content, calls, thinking=""):
    return {"content": content, "thinking": thinking, "tool_calls": calls}


def call(cid, name, args):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def main():
    tmp = tempfile.mkdtemp(prefix="db_native_sessions_")
    db.SESSIONS_DIR = tmp

    print("A. 一轮 3 个并行 tool_calls → 2 次模型调用做完")
    script = Script([
        native("", [call("t1", "list_dir", {"path": DOCS}),
                    call("t2", "read_file", {"file_path": DRAFT}),
                    call("t3", "run_shell", {"cmd": "cd /d D:\\DeepBuddy && git rev-parse HEAD"})]),
        native("", [call("f1", "finish", {"answer": "三件事都做完了"})]),
    ])
    tid = run(script)
    tools = events(tid, "tool")
    results = events(tid, "result")
    check(len(script.requests) == 2, "3 个工具只花了 2 次模型调用")
    check(len([t for t in tools if t.get("ok") and t.get("tool") != "finish"]) == 3,
          "3 个工具都判成功")
    check(len(results) == 4, "3 条工具结果 + finish 回执")
    joined = "\n".join(str(r.get("text")) for r in results)
    check("architecture-v132.md" in joined, "list_dir 结果进历史")
    check("DeepBuddy v1.3.2 架构说明" in joined, "read_file 真读到正文")
    check(re.search(r"\b[0-9a-f]{40}\b", joined) is not None, "run_shell 真跑了 git")
    check(events(tid, "final"), "finish 收尾")

    print("B. 历史形状：assistant.tool_calls + role:tool 且 id 对得上")
    last = script.requests[-1]["messages"]
    assistants = [m for m in last if m.get("role") == "assistant" and m.get("tool_calls")]
    tool_msgs = [m for m in last if m.get("role") == "tool"]
    check(len(assistants) == 1, "历史里有一条带 tool_calls 的 assistant")
    check(len(assistants[0]["tool_calls"]) == 3, "那条 assistant 记着 3 个调用")
    check(all(isinstance(c["function"]["arguments"], str)
              for c in assistants[0]["tool_calls"]), "回灌时 arguments 是字符串（OpenAI 形状）")
    check(sorted(m["tool_call_id"] for m in tool_msgs) == ["t1", "t2", "t3"],
          "3 条 role:tool 的 tool_call_id 与调用一一对应")
    check(all(t["name"] in ("list_dir", "read_file", "run_shell") for t in tool_msgs),
          "role:tool 带 name，便于后端匹配")
    check(not any(m.get("role") == "user" and str(m.get("content")).startswith("【工具 ")
                  for m in last), "原生路径不再往 user 消息里塞工具结果")

    print("C. 请求真的带了 tools schema，且按模式取子集")
    check(len(script.requests[0]["tools"]) == 54, "agent 模式发 51 工具 + plan/check/finish")
    names = [t["function"]["name"] for t in script.requests[0]["tools"]]
    check("write_file" in names and "finish" in names, "schema 里有写类工具与 finish")
    check(all("parameters" in t["function"] for t in script.requests[0]["tools"]),
          "每个工具都带 parameters")

    script_ask = Script([native("", [call("f1", "finish", {"answer": "只答不动手"})])])
    run(script_ask, mode="ask")
    ask_names = [t["function"]["name"] for t in script_ask.requests[0]["tools"]]
    check(sorted(ask_names) == sorted(["list_dir", "read_file", "grep", "glob",
                                       "web_search", "fetch_url", "poll_process",
                                       "finish", "swarm", "browser_extract", "browser_tabs",
                                       "computer_screen", "computer_windows"]),
          "ask 模式只发 13 个只读工具")
    check("write_docx" not in ask_names, "ask 模式不含写文档工具")

    print("D. 并行调用里有一个参数坏掉，不影响另外两个")
    script = Script([
        native("", [call("b1", "read_file", {"max_chars": "8000字"}),          # 缺 path + 单位
                    call("b2", "list_dir", {"dir": DOCS}),
                    call("b3", "read_file", {"path": DRAFT, "max_chars": 3000})]),
        native("", [call("f1", "finish", {"answer": "好了"})]),
    ])
    tid = run(script)
    results = [str(r.get("text")) for r in events(tid, "result")]
    check("参数错误" in results[0], "坏参数的那条给参数错误")
    check("architecture-v132.md" in results[1], "同批的 list_dir 照常成功")
    check("DeepBuddy v1.3.2 架构说明" in results[2], "同批的 read_file 照常成功")
    check(events(tid, "final"), "整批之后任务正常收尾")
    check(not events(tid, "error"), "没有 error 事件")

    print("E. arguments 不是合法 JSON：标错但循环不崩")
    bad = [{"id": "x1", "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "D:\\a'}}]
    script = Script([native("", bad), native("", [call("f1", "finish", {"answer": "改好了"})])])
    tid = run(script)
    res = [str(r.get("text")) for r in events(tid, "result")]
    check("参数错误" in res[0] and "不是合法 JSON" in res[0], "坏 JSON 被明确标错")
    check(events(tid, "final"), "下一步正常收尾")
    # 原始坏参数要留在历史里，便于复盘 / 模型自己改
    hist = script.requests[-1]["messages"]
    check(any(m.get("role") == "assistant" and 'D:\\\\a' in str(m.get("tool_calls"))
              or any("D:\\\\a" in str(c.get("function", {}).get("arguments"))
                     for c in (m.get("tool_calls") or []))
              for m in hist if m.get("role") == "assistant"), "坏参数原文保留在历史里")

    print("F. 防伪 finish：说生成了但文件不在 → 打回一次")
    answer = "已生成文档：" + os.path.join(db.WORK_DIR, "_native_t.docx")
    script = Script([
        native("", [call("f1", "finish", {"answer": answer})]),
        native("", [call("d1", "write_docx", {"path": os.path.join(db.WORK_DIR, "_native_t.docx"),
                                              "title": "测试", "paras": ["内容"]})]),
        native("", [call("f2", "finish", {"answer": "文档已生成，请查看卡片"})]),
    ])
    tid = run(script)
    check(len(script.requests) == 3, "第一次 finish 被打回，补做后才收尾")
    st = [e.get("text") for e in events(tid, "status")]
    check(any("文件并不存在" in str(x) for x in st), "打回理由清楚")
    check(events(tid, "final"), "补做后正常 finish")

    print("G. 模型绕过 tools 又写 JSON → 按单步 JSON 回退，历史仍合法")
    script = Script([
        {"content": json.dumps({"thought": "列目录", "tool": "list_dir",
                                "args": {"path": DOCS}}, ensure_ascii=False),
         "thinking": "", "tool_calls": []},
        {"content": json.dumps({"thought": "收尾", "tool": "finish",
                                "args": {"answer": "看到了"}}, ensure_ascii=False),
         "thinking": "", "tool_calls": []},
    ])
    tid = run(script)
    res = [str(r.get("text")) for r in events(tid, "result")]
    check("architecture-v132.md" in res[0], "回退路径照样执行了工具")
    check(events(tid, "final"), "回退路径也能收尾")
    hist = script.requests[-1]["messages"]
    check(any(m.get("role") == "user" and "【工具 list_dir 的执行结果】" in str(m.get("content"))
              for m in hist), "回退路径用文本形状回灌（后端不认 tool_calls 也合法）")
    check(not any(m.get("role") == "tool" for m in hist), "回退路径不混 role:tool")

    print("H. 协议选择")
    check(db._pick_protocol("x#cpp") == "native", "llama-server 默认原生")
    check(db._pick_protocol("qwen3:8b") == "native", "Ollama 默认原生")
    check(db._pick_protocol("glm#cloud") == "json", "云端代理默认 JSON")
    check(db._pick_protocol("x#cpp", {"agent_protocol": "json"}) == "json", "配置可强制 JSON")
    check(db._pick_protocol("x#cloud", {"agent_protocol": "native"}) == "native", "配置可强制原生")

    print("I. 上下文裁剪不拆散原生工具对")
    hist = [{"role": "system", "content": "s"}, {"role": "user", "content": "任务"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"x"}'}}]},
            {"role": "tool", "tool_call_id": "a", "name": "read_file", "content": "很长" * 3000},
            {"role": "assistant", "content": "中间", "tool_calls": [
                {"id": "b", "type": "function",
                 "function": {"name": "list_dir", "arguments": '{"path":"y"}'}}]},
            {"role": "tool", "tool_call_id": "b", "name": "list_dir", "content": "也很长" * 3000}]
    trimmed = db.ctx_budget.trim_messages(hist, budget_tokens=400)
    orphans = 0
    for i, m in enumerate(trimmed):
        if m.get("role") == "tool":
            # 往前找最近的 assistant，必须带同名 tool_call
            j = i - 1
            while j >= 0 and trimmed[j].get("role") == "tool":
                j -= 1
            if j < 0 or not any(c["id"] == m["tool_call_id"]
                                for c in (trimmed[j].get("tool_calls") or [])):
                orphans += 1
    check(orphans == 0, "裁剪后没有孤立 role:tool")
    check(db.ctx_budget.count_tokens(hist) > db.ctx_budget.count_tokens(trimmed),
          "确实裁掉了内容")

    print("J. 步数上限解除：连续 20 次工具调用仍能收尾")
    old_limit = db._step_limit_now
    old_guard = db._guard_on
    db._step_limit_now = lambda *a, **k: 0
    db._guard_on = lambda: False   # 本项只验步数上限；重复动作监控另有测试
    try:
        script = Script(
            [native("", [call("t%d" % i, "list_dir", {"path": DOCS})]) for i in range(20)]
            + [native("", [call("f1", "finish", {"answer": "20 步之后收尾"})])])
        tid = run(script)
        check(len(script.requests) == 21, "20 个工具步 + finish = 21 次模型调用")
        check(events(tid, "final"), "超过原 15 步后仍能正常收尾")
        check(not events(tid, "error"), "没有触达最大步数错误")
    finally:
        db._step_limit_now = old_limit
        db._guard_on = old_guard

    print("\n================================")
    if FAIL:
        print("原生工具调用端到端测试：失败 %d 项" % len(FAIL))
        for f in FAIL:
            print("  - " + f)
        print("================================")
        sys.exit(1)
    print("原生工具调用端到端测试：全部通过")
    print("===============================")


if __name__ == "__main__":
    main()
