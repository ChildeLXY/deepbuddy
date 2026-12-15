# -*- coding: utf-8 -*-
"""
fc_protocol 单元测试
====================
直接运行：python test_fc_protocol.py

覆盖「发出去的 schema」与「收回来的 tool_calls」两端，以及 OpenAI 形状
历史与 Ollama 形状历史之间的互转。
"""

import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import fc_protocol as fc
import tool_args

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


ALL_TOOLS = list(tool_args.SPECS.keys())


# ============================================================ schema
def test_schema():
    s = fc.schema_of("read_file")
    check(s and s["type"] == "function", "schema 外形是 function")
    check(s["function"]["name"] == "read_file", "schema 带工具名")
    check(bool(s["function"]["description"]), "schema 带描述")
    p = s["function"]["parameters"]
    check(p["type"] == "object", "parameters 是 object")
    check(p["properties"]["path"]["type"] == "string", "path 是 string")
    check(p["properties"]["max_chars"]["type"] == "integer", "max_chars 是 integer")
    check(p.get("required", []) == [], "path 与 paths 二选一，都不是必填")
    check("description" in p["properties"]["path"], "参数带说明")

    for t in ALL_TOOLS:
        check(fc.schema_of(t) is not None, "%s 有 schema" % t)

    check(fc.schema_of("plan")["function"]["parameters"]["required"] == ["steps"],
          "plan 的 steps 必填")
    check(fc.schema_of("check")["function"]["parameters"]["properties"]["index"]["type"]
          == "integer", "check.index 是 integer")
    fin = fc.schema_of("finish")["function"]["parameters"]
    check(fin["required"] == ["answer"], "finish.answer 必填")
    check(fc.schema_of("不存在的工具") is None, "未知工具无 schema")


def test_schema_for_mode():
    ask = [t["function"]["name"] for t in fc.schema_for("ask")]
    check(sorted(ask) == sorted(fc.READ_ONLY), "ask 模式只发只读工具")
    check("write_file" not in ask and "run_shell" not in ask, "ask 模式不发写/执行类")
    check("finish" in ask, "ask 模式保留 finish")

    plan = [t["function"]["name"] for t in fc.schema_for("plan")]
    check("propose_plan" in plan, "plan 模式才有 propose_plan")
    check(len(plan) == len(ALL_TOOLS) + 4, "plan 模式工具数 = 13 + 4 个协议动作")

    agent = [t["function"]["name"] for t in fc.schema_for("agent")]
    check(len(agent) == len(ALL_TOOLS) + 3, "agent 模式 = 13 + plan/check/finish")
    check("propose_plan" not in agent, "agent 模式不发 propose_plan")
    check(all(n in agent for n in ALL_TOOLS), "agent 模式覆盖全部真实工具")


def test_schema_is_json():
    payload = json.dumps(fc.schema_for("agent"), ensure_ascii=False)
    check(len(payload) > 1000, "schema 可被 json 序列化")
    check(json.loads(payload), "反序列化回来一致")
    # 参数名必须与 tool_args 契约一一对应，不然两边会漂
    for t in ALL_TOOLS:
        s = fc.schema_of(t)
        names = set(s["function"]["parameters"]["properties"])
        check(names == set(tool_args.spec_of(t)["params"]),
              "%s schema 参数与契约一致" % t)


# ============================================================ 返回解析
def test_normalize_calls():
    msg = {"role": "assistant", "content": "", "tool_calls": [
        {"id": "abc", "type": "function",
         "function": {"name": "read_file", "arguments": '{"path": "D:\\\\a.txt"}'}}]}
    calls = fc.normalize_calls(msg)
    check(len(calls) == 1, "解析出 1 个调用")
    check(calls[0]["id"] == "abc", "id 原样保留")
    check(calls[0]["name"] == "read_file", "工具名解析")
    check(calls[0]["args"] == {"path": r"D:\a.txt"}, "arguments 字符串解析成 dict")
    check(calls[0]["parse_error"] is None, "合法 JSON 无报错")

    # 后端直接给对象（Ollama 形状）
    calls = fc.normalize_calls([{"function": {"name": "list_dir", "arguments": {"path": "x"}}}])
    check(calls[0]["args"] == {"path": "x"}, "arguments 已是对象时原样用")
    check(calls[0]["id"] == "call_0", "缺 id 时补 call_0")

    # 三个并行调用
    calls = fc.normalize_calls({"tool_calls": [
        {"id": "1", "function": {"name": "list_dir", "arguments": '{"path":"a"}'}},
        {"id": "2", "function": {"name": "read_file", "arguments": '{"path":"b"}'}},
        {"id": "3", "function": {"name": "run_shell", "arguments": '{"command":"git status"}'}}]})
    check([c["name"] for c in calls] == ["list_dir", "read_file", "run_shell"],
          "三个并行调用全部解析")
    check(len({c["id"] for c in calls}) == 3, "三个 id 互不相同")

    # 坏 JSON
    calls = fc.normalize_calls([{"id": "x", "function": {"name": "read_file",
                                                         "arguments": '{"path": "D:\\a'}}])
    check(calls[0]["args"] == {}, "坏 JSON 退化成空参数")
    check(calls[0]["parse_error"] and "不是合法 JSON" in calls[0]["parse_error"],
          "坏 JSON 给出可读原因")
    check(r"D:\a" in calls[0]["parse_error"], "原因里带原始片段")

    # arguments 是数组 / 缺 name 的调用都应被跳过或标错
    calls = fc.normalize_calls([{"function": {"name": "", "arguments": "{}"}}])
    check(calls == [], "没有工具名的调用被丢弃")
    calls = fc.normalize_calls([{"function": {"name": "read_file", "arguments": "[1,2]"}}])
    check(calls[0]["parse_error"] and "必须是 JSON 对象" in calls[0]["parse_error"],
          "arguments 是数组时标错")


def test_legacy_function_call():
    msg = {"content": "", "function_call": {"name": "read_file",
                                            "arguments": '{"path":"a.txt"}'}}
    calls = fc.normalize_calls(msg)
    check(len(calls) == 1 and calls[0]["name"] == "read_file",
          "老式 function_call 也能解析")


# ============================================================ 历史形状
def test_history_shapes():
    calls = fc.normalize_calls({"tool_calls": [
        {"id": "c1", "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"}}]})
    a = fc.assistant_turn("", calls)
    check(a["role"] == "assistant", "assistant 消息角色")
    check(a["content"] == "", "content 允许为空")
    check(isinstance(a["tool_calls"][0]["function"]["arguments"], str),
          "OpenAI 形状要求 arguments 是字符串")

    t = fc.tool_turn("c1", "read_file", "内容")
    check(t == {"role": "tool", "tool_call_id": "c1", "name": "read_file",
                "content": "内容"}, "role:tool 消息形状固定")
    check(fc.tool_turn("c1", "read_file", 42)["content"] == "42", "非字符串结果被转成字符串")

    a2 = fc.assistant_turn("", fc.normalize_calls(
        [{"id": "c1", "function": {"name": "read_file", "arguments": {"path": "a"}}}]))
    check(json.loads(a2["tool_calls"][0]["function"]["arguments"]) == {"path": "a"},
          "对象形式的参数回灌成字符串后仍等价")


def test_to_ollama():
    calls = fc.normalize_calls({"tool_calls": [
        {"id": "c1", "function": {"name": "read_file", "arguments": '{"path":"a"}'}}]})
    history = [{"role": "user", "content": "读一下"},
               fc.assistant_turn("", calls),
               fc.tool_turn("c1", "read_file", "内容")]
    conv = fc.to_ollama_messages(history)
    check(conv[0]["role"] == "user", "user 消息原样")
    check(isinstance(conv[1]["tool_calls"][0]["function"]["arguments"], dict),
          "Ollama 要求 arguments 是对象")
    check("reasoning_content" not in conv[1], "Ollama 不接受 reasoning_content")
    check(conv[2]["role"] == "tool" and conv[2].get("tool_name") == "read_file",
          "tool 消息转成 tool_name")
    check("tool_call_id" not in conv[2], "Ollama 形状不带 tool_call_id")

    # 双向往返不丢信息：把 OpenAI 形状来回转，工具名与内容都还在
    check(conv[2]["content"] == "内容", "tool 内容不丢")
    check(history[1]["tool_calls"][0]["function"]["name"] == "read_file",
          "原历史没被就地改写")


# ============================================================ 与参数层衔接
def test_bridge_to_tool_args():
    calls = fc.normalize_calls({"tool_calls": [
        {"id": "1", "function": {"name": "read_file", "arguments": '{"file_path":"D:\\\\a.txt"}'}}]})
    args, err = tool_args.normalize(calls[0]["name"], calls[0]["args"])
    check(err is None and args["path"] == r"D:\a.txt",
          "tool_calls 的别名参数能过参数层（两层不打架）")

    calls = fc.normalize_calls({"tool_calls": [
        {"id": "1", "function": {"name": "read_file", "arguments": "{}"}}]})
    args, err = tool_args.normalize(calls[0]["name"], calls[0]["args"])
    check(err and "缺少必填参数" in err, "空参数在参数层给缺参提示")


if __name__ == "__main__":
    test_schema()
    test_schema_for_mode()
    test_schema_is_json()
    test_normalize_calls()
    test_legacy_function_call()
    test_history_shapes()
    test_to_ollama()
    test_bridge_to_tool_args()
    print("\n================================")
    print("原生工具协议测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
