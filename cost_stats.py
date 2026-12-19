# -*- coding: utf-8 -*-
"""
w7 成本/回合效率 · 静态 token 统计脚本（先量后改）
====================================================
离线、不调模型：量系统提示与各工具 schema 的 token 占比、重复片段、
动态元素落点（前缀稳定性）。输出 JSON 供报告前后对比。

用法：
  python cost_stats.py <out_json> [--tag baseline|after]
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 抑制 deepbuddy 导入期的 stdout/stderr 重定向（与各测试一致）
_saved_out, _saved_err = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
import ctx_budget  # noqa: E402
import fc_protocol as fc  # noqa: E402
import tool_args  # noqa: E402
sys.stdout, sys.stderr = _saved_out, _saved_err


def tok(text):
    return ctx_budget.estimate_text(str(text or ""))


def schema_tokens(schema):
    total = 0
    per = {}
    for t in schema:
        fn = t.get("function", {})
        body = json.dumps(fn, ensure_ascii=False)
        n = tok(body)
        per[fn.get("name", "?")] = n
        total += n
    return total, per


def split_prose_tools():
    """从 SYSTEM_PROMPT 里切出「【可用工具】…【受限内容】」散文工具表。"""
    m = re.search(r"【可用工具】\n(.*?)【受限内容】", db.SYSTEM_PROMPT, re.S)
    return m.group(1) if m else ""


def prose_vs_schema_overlap():
    """散文工具表与 TOOL_DESC 之间重复的句子（按句切，做包含匹配）。"""
    prose = split_prose_tools()
    sents = [s.strip() for s in re.split(r"[\n。；]", prose) if s.strip()]
    hits = []
    for name, desc in fc.TOOL_DESC.items():
        for s in sents:
            if len(s) >= 12 and (s in desc or desc in s):
                hits.append({"tool": name, "prose": s[:120], "schema": desc[:120]})
    return hits


def dynamic_prefix_check():
    """模拟 run_task 拼消息，检查动态元素落在哪条消息。

    理想：system 消息逐字节稳定；日期/OS/工作目录/项目文档等动态内容
    只能出现在最后一条 user turn（尾部），不破坏前缀缓存。
    """
    sys_content = (db.SYSTEM_PROMPT_FC + db.EXPERTS["general"]["prompt"]
                   + db._MODE_PROMPTS_FC.get("agent", ""))
    ctx = db._system_context()
    dynamic_markers = {
        "date": str(db.__dict__.get("datetime", None) and ""),
        "workdir": db.WORK_DIR,
    }
    markers = []
    for label, val in dynamic_markers.items():
        if val:
            markers.append({"kind": label, "in_system": val in sys_content,
                            "in_tail": val in ctx})
    # 项目文档可能在 ctx 尾部
    return {
        "system_len_tokens": tok(sys_content),
        "system_has_dynamic_workdir": any(m["in_system"] for m in markers),
        "markers": markers,
        "context_tail_tokens": tok(ctx),
    }


def main():
    out_json = sys.argv[1] if len(sys.argv) > 1 else "cost_stats.json"
    tag = "after" if "--tag" in sys.argv and sys.argv[sys.argv.index("--tag") + 1] == "after" else "baseline"

    prose = split_prose_tools()
    schema_core = db._schema_now("agent")
    schema_all = db._schema_now("agent", list(db._TOOL_GROUPS))
    core_tok, core_per = schema_tokens(schema_core)
    all_tok, all_per = schema_tokens(schema_all)

    result = {
        "tag": tag,
        "source": HERE,
        "system_prompt_tokens": {
            "json_full": tok(db.SYSTEM_PROMPT),
            "fc_native": tok(db.SYSTEM_PROMPT_FC),
            "brief_block": tok(db._BRIEF),
            "fc_rules_block": tok(db._FC_RULES),
            "prose_tool_table": tok(prose),
        },
        "schema_tokens": {
            "core_agent_default": core_tok,
            "all_groups": all_tok,
            "tools_core": core_per,
            "tools_all": all_per,
            "tool_count_core": len(schema_core),
            "tool_count_all": len(schema_all),
        },
        "prose_schema_overlap": prose_vs_schema_overlap(),
        "prefix_stability": dynamic_prefix_check(),
        "tool_args_specs": len(tool_args.SPECS),
    }

    os.makedirs(os.path.dirname(os.path.abspath(out_json)), exist_ok=True)
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    print("== %s ==" % tag)
    print("system json_full=%d  fc_native=%d  prose_table=%d" % (
        result["system_prompt_tokens"]["json_full"],
        result["system_prompt_tokens"]["fc_native"],
        result["system_prompt_tokens"]["prose_tool_table"]))
    print("schema core=%d (%d tools)  all=%d (%d tools)" % (
        core_tok, len(schema_core), all_tok, len(schema_all)))
    print("prose/schema 重复句: %d" % len(result["prose_schema_overlap"]))
    print("prefix: system 含动态工作目录=%s" % result["prefix_stability"]["system_has_dynamic_workdir"])
    print("written: %s" % out_json)


if __name__ == "__main__":
    main()
