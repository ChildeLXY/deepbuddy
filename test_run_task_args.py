# -*- coding: utf-8 -*-
"""
run_task 参数链路端到端测试（stub 模型，不联网）
================================================
只替换模型调用（db.chat），其余全部走真实代码：run_task 主循环、参数层、
安全门、沙箱门、工具本体、事件流。验证两件事：

1. 模型输出 file_path / dir 这类别名时，任务能真的做完（原来会失败或走错）；
2. 模型参数写错（max_chars="8000字"）时，任务不会崩，错误以工具结果回灌，
   模型下一步改对参数就能继续 —— 这是「自动纠错」能否成立的前提。

不占端口、不启动 GUI，可当门禁跑。
"""
import json
import os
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


def run_script(steps, text="测试任务"):
    """用脚本化的模型响应跑一遍 run_task，返回 (事件列表, 每步看到的 messages)。

    本文件专测 JSON 协议的参数链路（P0-1），所以显式把协议钉成 json：
    P0-2 之后 #cpp 默认走原生工具调用，不钉住这里就测不到旧路径了。
    """
    db._pick_protocol = lambda model, cfg=None: "json"
    tid = db._new_task()
    replies = list(steps)
    seen = []

    def fake_chat(messages, **kw):
        seen.append(messages)
        if not replies:
            return {"content": json.dumps({"tool": "finish",
                                           "args": {"answer": "脚本已用尽"}},
                                          ensure_ascii=False), "thinking": ""}
        obj, thought = replies.pop(0)
        return {"content": json.dumps(obj, ensure_ascii=False), "thinking": thought or ""}

    db.chat = fake_chat
    try:
        db.run_task(tid, text, "stub#cpp")
    finally:
        pass
    return db.TASKS[tid]["events"], seen


def ev(events, kind):
    return [e for e in events if e.get("kind") == kind]


def main():
    # 会话文件写到临时目录，别污染真会话列表
    tmp = tempfile.mkdtemp(prefix="db_test_sessions_")
    db.SESSIONS_DIR = tmp

    print("A. 别名路径：list_dir(dir) → read_file(file_path) → finish")
    steps = [
        ({"thought": "列目录", "tool": "list_dir", "args": {"dir": DOCS}}, ""),
        ({"thought": "读文档", "tool": "read_file", "args": {"file_path": DRAFT}}, ""),
        ({"thought": "收尾", "tool": "finish", "args": {"answer": "看完了"}}, ""),
    ]
    events, seen = run_script(steps)
    tools = ev(events, "tool")
    results = ev(events, "result")
    check(len(seen) == 3, "三步跑完，没有多余往返")
    check(len(tools) == 2, "两次工具调用都上报")
    check(all(t.get("ok") for t in tools), "两次调用都判成功")
    joined = "\n".join(str(r.get("text")) for r in results)
    check("architecture-v132.md" in joined, "list_dir 结果里有 docs 的文件名")
    check("DeepBuddy v1.3.2 架构说明" in joined, "read_file 真的读到了正文")
    check(not joined.lstrip().startswith("错误"), "没有把参数错怪到文件头上")
    check("_attachments" not in joined, "没有静默回落到工作区")
    check(ev(events, "final"), "任务正常 finish")

    print("B. 参数写错：错误回灌 → 模型改对 → 任务继续")
    steps = [
        ({"thought": "读文档", "tool": "read_file",
          "args": {"path": DRAFT, "max_chars": "8000字"}}, ""),
        ({"thought": "改参数", "tool": "read_file",
          "args": {"path": DRAFT, "max_chars": 3000}}, ""),
        ({"thought": "收尾", "tool": "finish", "args": {"answer": "读完"}}, ""),
    ]
    events, seen = run_script(steps)
    results = ev(events, "result")
    first = str(results[0].get("text")) if results else ""
    check("参数错误" in first, "第一步把参数错误回灌给模型")
    check("正确用法" in first, "错误里带正确用法")
    check("invalid literal" not in first, "没有把 Python 异常丢给模型")
    check(results[0].get("truncated") is False, "参数错误不算截断")
    second = str(results[1].get("text")) if len(results) > 1 else ""
    check("DeepBuddy v1.3.2 架构说明" in second, "第二步用正确参数读到了内容")
    check(ev(events, "final"), "改对后任务正常收尾")
    check(not ev(events, "error"), "全程没有 error 事件")

    print("C. 推理轨迹里不回显错误参数以外的噪音")
    # 第一条 assistant 消息原样保留模型当时的写法（便于复盘），但工具结果里是
    # 参数错误说明 —— 两者都在，且顺序正确
    last = seen[-1]
    check(any(m.get("role") == "assistant" and '"max_chars": "8000字"' in str(m.get("content"))
             for m in last), "历史里保留了模型原始写法（可复盘）")
    check(any("【工具 read_file 的执行结果】" in str(m.get("content"))
             for m in last if m.get("role") == "user"), "工具结果按既有协议回灌")

    print("\n================================")
    if FAIL:
        print("run_task 参数链路测试：失败 %d 项" % len(FAIL))
        for f in FAIL:
            print("  - " + f)
        print("================================")
        sys.exit(1)
    print("run_task 参数链路测试：全部通过")
    print("===============================")


if __name__ == "__main__":
    main()
