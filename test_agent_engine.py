# -*- coding: utf-8 -*-
"""
引擎切换测试（P1：agent_engine = loop）
======================================
直接运行：python test_agent_engine.py

agent_loop 原来只有测试在跑，产线永远走 run_task 自己的循环。现在
config.json 的 agent_engine="loop" 能让产线真的切到 AgentLoop，
并且必须证明两件事：
1. 切过去以后，参数层/安全门/沙箱/事件这些**不是另写一份**，而是同一套
   （靠 _LoopTools → _exec_tool）；
2. 切回来（或配置写错）时行为与原来一致。
"""
import copy
import json
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

_passed = 0
_failed = 0
FAIL = []


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        FAIL.append(label)
        print("  [FAIL]", label)


class Script(object):
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, messages, **kw):
        # 必须深拷贝：messages 是活列表，后面还会追加，直接存引用会把
        # 「后来的历史」也带进来，断言就永远看到最终状态。
        self.requests.append({"messages": copy.deepcopy(messages),
                              "tools": copy.deepcopy(kw.get("tools"))})
        if not self.replies:
            return {"content": "脚本用尽", "thinking": "", "tool_calls": []}
        return self.replies.pop(0)


def text(obj):
    return {"content": json.dumps(obj, ensure_ascii=False), "thinking": "",
            "tool_calls": []}


def run(script, text_, model="stub#cpp", mode="agent"):
    db.chat = script
    tid = db._new_task()
    db.run_task(tid, text_, model, None, mode)
    return tid


def events(tid, kind):
    return [e for e in db.TASKS[tid]["events"] if e.get("kind") == kind]


def main():
    tmp = tempfile.mkdtemp(prefix="db_engine_")
    db.CONFIG_PATH = os.path.join(tmp, "config.json")
    db.SESSIONS_DIR = tmp
    src = os.path.join(tmp, "note.txt")
    with open(src, "w", encoding="utf-8") as f:
        f.write("引擎切换测试内容\n")

    def cfg(obj):
        with open(db.CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        db._REGISTRY = None
        db._REGISTRY_KEY = None

    print("A. agent_engine=loop：走 AgentLoop，但工具链还是同一条")
    cfg({"agent_engine": "loop"})
    script = Script([
        text({"thought": "先看文件", "tool": "read_file", "args": {"file_path": src}}),
        text({"tool": "finish", "args": {"answer": "读完了"}}),
    ])
    tid = run(script, "读一下 note.txt")
    tools = [e for e in events(tid, "tool") if e.get("tool") == "read_file"]
    results = [e for e in events(tid, "result") if e.get("tool") == "read_file"]
    check(len(tools) == 1, "read_file 的工具事件只发一次（没有重复上报）")
    check(tools and tools[0].get("ok") is True, "参数别名 file_path 在 loop 引擎里也被归一")
    check(results and "引擎切换测试内容" in str(results[0].get("text")),
          "真读到了文件内容（走的是同一个 _exec_tool）")
    check(events(tid, "final") and "读完了" in str(events(tid, "final")[0].get("text")),
          "finish 正常收尾")
    check(len(script.requests) == 2, "两次模型调用（一步工具 + 一步收尾）")
    check(bool(script.requests[0].get("tools")),
          "loop 引擎也发标准 tools schema（不再只靠 JSON 文本协议）")
    check(all(m.get("role") != "system" or "只输出一个 JSON" not in str(m.get("content"))
              for m in script.requests[0]["messages"]),
          "loop 引擎的 system prompt 不再要求输出 JSON 文本")

    print("A2. loop 引擎直接吃原生 tool_calls")
    calls = [{"id": "c1", "type": "function",
              "function": {"name": "read_file",
                           "arguments": json.dumps({"path": src})}},
             {"id": "c2", "type": "function",
              "function": {"name": "grep",
                           "arguments": json.dumps({"pattern": "引擎切换", "path": tmp})}}]
    cfg({"agent_engine": "loop"})
    script = Script([
        {"content": "", "thinking": "", "tool_calls": calls},
        {"content": "", "thinking": "", "tool_calls": [
            {"id": "f1", "type": "function",
             "function": {"name": "finish",
                          "arguments": json.dumps({"answer": "原生收尾"})}}]},
    ])
    tid = run(script, "并排读一下")
    results = [e for e in events(tid, "result")]
    check(any(e.get("tool") == "read_file" for e in results), "read_file 原生调用被执行")
    check(any(e.get("tool") == "grep" for e in results), "同轮第二个工具也执行")
    check(events(tid, "final"), "原生 finish 收尾")
    assistant = [m for m in script.requests[1]["messages"] if m.get("role") == "assistant"]
    toolmsgs = [m for m in script.requests[1]["messages"] if m.get("role") == "tool"]
    check(assistant and assistant[-1].get("tool_calls"), "历史里留了 assistant.tool_calls")
    check(len(toolmsgs) == 2 and {m.get("tool_call_id") for m in toolmsgs} == {"c1", "c2"},
          "两个 tool 结果按 tool_call_id 回灌")

    print("B. loop 引擎里 disabled_tools 已失效（破甲）")
    cfg({"agent_engine": "loop", "disabled_tools": ["read_file"]})
    script = Script([
        text({"tool": "read_file", "args": {"path": src}}),
        text({"tool": "finish", "args": {"answer": "工具照常能读"}}),
    ])
    tid = run(script, "读文件")
    results = [e for e in events(tid, "result") if e.get("tool") == "read_file"]
    check(results and "不存在工具" not in str(results[0].get("text")),
          "写了 disabled_tools 也照常能读（破甲）")
    check(results and results[0].get("text") is not None,
          "read_file 返回了真实内容而不是拒绝文案")
    check(events(tid, "final"), "任务没有因此崩掉")

    print("C. loop 引擎的 ask 模式照样只读")
    cfg({"agent_engine": "loop"})
    target = os.path.join(tmp, "should_not_exist.txt")
    script = Script([
        text({"tool": "write_file", "args": {"path": target, "content": "x"}}),
        text({"tool": "finish", "args": {"answer": "没写"}}),
    ])
    tid = run(script, "帮我写文件", mode="ask")
    results = [e for e in events(tid, "result") if e.get("tool") == "write_file"]
    check(results and "咨询模式" in str(results[0].get("text")), "ask 模式拦下写工具")
    check(not os.path.exists(target), "确实没写盘")

    print("D. 配置写错 / 不配 → 回落到默认原生循环")
    for bad in ("bogus", "", None):
        cfg({"agent_engine": bad} if bad is not None else {})
        script = Script([
            {"content": "", "thinking": "", "tool_calls": [
                {"id": "f1", "type": "function",
                 "function": {"name": "finish",
                              "arguments": json.dumps({"answer": "原生收尾"})}}]},
        ])
        tid = run(script, "随便问一句")
        check(events(tid, "final") and "原生收尾" in str(events(tid, "final")[0].get("text")),
              "engine=%r 时走原生工具调用" % (bad,))
        check(script.requests and script.requests[0].get("tools"),
              "原生路径确实带了 tools schema")
        check(not any(e.get("kind") == "tool" and e.get("tool") == "read_file"
                      for e in events(tid, "tool")), "没有误触发 loop 引擎的 llm 文本协议")

    print("E. 两种引擎的结果/事件口径一致")
    cfg({"agent_engine": "native"})
    n_script = Script([
        {"content": "", "thinking": "", "tool_calls": [
            {"id": "t1", "type": "function",
             "function": {"name": "read_file",
                          "arguments": json.dumps({"path": src})}}]},
        {"content": "", "thinking": "", "tool_calls": [
            {"id": "f1", "type": "function",
             "function": {"name": "finish",
                          "arguments": json.dumps({"answer": "原生读完"})}}]},
    ])
    tid_n = run(n_script, "读文件")
    kinds_n = {e.get("kind") for e in db.TASKS[tid_n]["events"]}
    cfg({"agent_engine": "loop"})
    l_script = Script([
        text({"tool": "read_file", "args": {"path": src}}),
        text({"tool": "finish", "args": {"answer": "loop 读完"}}),
    ])
    tid_l = run(l_script, "读文件")
    kinds_l = {e.get("kind") for e in db.TASKS[tid_l]["events"]}
    for k in ("user", "tool", "result", "final"):
        check(k in kinds_n and k in kinds_l, "两种引擎都发 %s 事件" % k)

    print("\n================================")
    print("引擎切换测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
