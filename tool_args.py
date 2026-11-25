# -*- coding: utf-8 -*-
"""
tool_args —— 工具参数层（P0-1）
==============================
把「模型临时想出来的参数名」翻译成「工具真正认识的参数名」，并且**在工具执行前**
做一次强校验。解决的问题来自实测三连：

1. ``read_file({"file_path": …})`` → 原来报「文件不存在 → 工作区」
   （参数名不认识，工具拿空路径去 ``_abs()``，落回工作区，然后错怪文件）
2. ``list_dir({"dir": …})`` → 原来**不报错**，直接把工作区列给模型
   （静默走错比报错更贵：模型以为看过了 docs，后面全靠错信息推）
3. ``read_file({"max_chars": "8000字"})`` → ``int()`` 裸抛 ValueError，
   外层只剩「工具执行异常：invalid literal for int()」

本模块是纯函数层：不读文件、不调模型、不依赖 GUI，可单测。
对外只有一个入口 :func:`normalize`，返回 ``(clean_args, error_or_None)``；
``error_or_None`` 非空时，调用方应把该字符串当作工具结果回灌给模型
（它是给模型看的话，不是给人看的 traceback）。
"""

import os
import re

__all__ = ["SPECS", "normalize", "spec_of", "usage_of", "PATH_ALIASES"]

TYPE_PATH = "path"
TYPE_STR = "str"
TYPE_INT = "int"
TYPE_BOOL = "bool"
TYPE_LIST = "list"

# 参数名归一：这些写法在各类 agent 协议里都出现过，统一映射到 path
PATH_ALIASES = ["path", "file_path", "filepath", "file", "filename",
                "dir", "dir_path", "folder", "directory", "target", "save_path",
                "output_path", "dest", "destination", "src"]
COMMAND_ALIASES = ["command", "cmd", "shell", "script", "line"]
CODE_ALIASES = ["code", "script", "source", "snippet", "python"]
CONTENT_ALIASES = ["content", "text", "body", "data", "value"]
QUERY_ALIASES = ["query", "q", "keyword", "keywords", "term", "search"]
ID_ALIASES = ["id", "pid", "process_id", "proc", "proc_id", "process", "handle"]
URL_ALIASES = ["url", "link", "uri", "href", "address"]

# 模型顺手塞进来的「想法/解释」，不算参数，不该触发未知参数报错
META_KEYS = {"thought", "reason", "reasoning", "note", "notes", "comment"}

_MISSING = object()


def _p(aliases, type_, required, default=_MISSING, desc=""):
    return {"type": type_, "aliases": aliases, "required": required,
            "default": default, "desc": desc}


# 13 个真实工具的参数契约（与 deepbuddy.TOOLS 一一对应）
SPECS = {
    "list_dir": {
        "usage": '{"path":"D:\\\\资料","offset":0,"limit":50}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, False, "."),
            # 大目录分页（P2）：offset 是条目序号，不是行号
            "offset": _p(["offset", "start", "skip", "from"], TYPE_INT, False, 0),
            "limit": _p(["limit", "max", "count", "num", "top"], TYPE_INT, False, 200),
        },
    },
    "read_file": {
        "usage": '{"path":"D:\\\\资料\\\\a.txt","offset":101,"limit":80}  或  '
                 '{"path":"D:\\\\big.json","start_char":100000,"max_chars":8000}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "max_chars": _p(["max_chars", "limit_chars", "chars", "max_length"],
                            TYPE_INT, False, 8000),
            # 行区间读取（P0-3）：offset 从 1 开始；两者都不给就按老行为读头部
            "offset": _p(["offset", "start", "from_line", "start_line", "line"],
                         TYPE_INT, False, 0),
            "limit": _p(["limit", "lines", "line_count", "num_lines", "count"],
                        TYPE_INT, False, 0),
            # 字符续读（P2 收尾）：单行超长文件（压缩后的 JSON/日志）按字符位置接着读
            "start_char": _p(["start_char", "char_offset", "from_char", "char_pos",
                              "pos"], TYPE_INT, False, 0),
        },
    },
    "edit_file": {
        "usage": '{"path":"D:\\\\proj\\\\a.py","old_string":"旧的一段","new_string":"新的一段"}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "old_string": _p(["old_string", "old", "old_text", "find", "search",
                              "target", "before"], TYPE_STR, True),
            "new_string": _p(["new_string", "new", "new_text", "replace",
                              "replacement", "after", "with"], TYPE_STR, True),
            "replace_all": _p(["replace_all", "all", "global"], TYPE_BOOL, False, False),
        },
    },
    "grep": {
        "usage": '{"pattern":"def run_task","path":"D:\\\\proj","glob":"*.py"}',
        "params": {
            "pattern": _p(["pattern", "regex", "query", "keyword", "search", "text",
                           "q"], TYPE_STR, True),
            "path": _p(PATH_ALIASES, TYPE_PATH, False, "."),
            "glob": _p(["glob", "filter", "include", "file_pattern"], TYPE_STR, False, ""),
            "max_results": _p(["max_results", "limit", "max", "top"], TYPE_INT, False, 50),
            # 结果分页（P2 收尾）：跳过前 N 处命中，配合 max_results 往后翻
            "offset": _p(["offset", "skip", "from_hit", "start_hit"], TYPE_INT, False, 0),
            "ignore_case": _p(["ignore_case", "case_insensitive", "icase"],
                              TYPE_BOOL, False, False),
        },
    },
    "glob": {
        "usage": '{"pattern":"**/*.py","path":"D:\\\\proj"}',
        "params": {
            "pattern": _p(["pattern", "glob", "name", "match", "files"], TYPE_STR, True),
            "path": _p(PATH_ALIASES, TYPE_PATH, False, "."),
            "max_results": _p(["max_results", "limit", "max", "top"], TYPE_INT, False, 200),
        },
    },
    "write_file": {
        "usage": '{"path":"D:\\\\资料\\\\a.txt","content":"完整内容"}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "content": _p(CONTENT_ALIASES, TYPE_STR, True),
        },
    },
    "append_file": {
        "usage": '{"path":"D:\\\\资料\\\\a.txt","content":"追加内容"}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "content": _p(CONTENT_ALIASES, TYPE_STR, True),
        },
    },
    "write_docx": {
        "usage": '{"path":"D:\\\\资料\\\\a.docx","title":"标题","sections":[{"heading":"章","paras":["段"]}]}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "title": _p(["title", "name", "heading"], TYPE_STR, False, ""),
            "sections": _p(["sections", "chapters", "parts"], TYPE_LIST, False),
            "paras": _p(["paras", "paragraphs", "content_list"], TYPE_LIST, False),
            "bullets": _p(["bullets", "points", "list"], TYPE_LIST, False),
            "content": _p(["content", "text", "body"], TYPE_STR, False),
            "append": _p(["append", "mode"], TYPE_BOOL, False, False),
        },
    },
    "append_docx": {
        "usage": '{"path":"D:\\\\资料\\\\a.docx","sections":[{"heading":"章","paras":["段"]}]}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "title": _p(["title", "name", "heading"], TYPE_STR, False, ""),
            "sections": _p(["sections", "chapters", "parts"], TYPE_LIST, False),
            "paras": _p(["paras", "paragraphs", "content_list"], TYPE_LIST, False),
            "bullets": _p(["bullets", "points", "list"], TYPE_LIST, False),
            "content": _p(["content", "text", "body"], TYPE_STR, False),
        },
    },
    "run_python": {
        "usage": '{"code":"print(1+1)"}',
        "params": {"code": _p(CODE_ALIASES, TYPE_STR, True)},
    },
    "run_shell": {
        "usage": '{"command":"explorer D:\\\\资料"}',
        "params": {
            "command": _p(COMMAND_ALIASES, TYPE_STR, True),
            "cwd": _p(["cwd", "workdir", "working_dir"], TYPE_PATH, False),
        },
    },
    "start_process": {
        "usage": '{"command":"python server.py","cwd":"D:\\\\proj"}',
        "params": {
            "command": _p(COMMAND_ALIASES, TYPE_STR, True),
            "cwd": _p(["cwd", "workdir", "working_dir"], TYPE_PATH, False),
        },
    },
    "poll_process": {
        "usage": '{"id":"a1b2c3d4","max_chars":4000}',
        "params": {
            "id": _p(ID_ALIASES, TYPE_STR, True),
            "max_chars": _p(["max_chars", "limit", "chars"], TYPE_INT, False, 4000),
        },
    },
    "stop_process": {
        "usage": '{"id":"a1b2c3d4"}',
        "params": {"id": _p(ID_ALIASES, TYPE_STR, True)},
    },
    "web_search": {
        "usage": '{"query":"pywebview create_window"}',
        "params": {"query": _p(QUERY_ALIASES, TYPE_STR, True)},
    },
    "fetch_url": {
        "usage": '{"url":"https://example.com"}',
        "params": {"url": _p(URL_ALIASES, TYPE_STR, True)},
    },
}


def spec_of(tool):
    return SPECS.get(str(tool or ""))


def usage_of(tool):
    s = spec_of(tool)
    return (s or {}).get("usage") or "{}"


# ---------------------------------------------------------------- 类型强转
def _err_msg(kind, value):
    return "需要%s，收到 %r" % (kind, value)


def _coerce_path(value):
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8", "replace")
        except Exception:
            return None, _err_msg("字符串路径", value)
    if hasattr(value, "__fspath__") and not isinstance(value, str):
        value = os.fspath(value)
    if not isinstance(value, str):
        return None, _err_msg("字符串路径", value)
    v = value.strip().strip('"').strip("'")
    if not v:
        return None, "不能为空（收到空字符串或纯空白）"
    return v, None


def _coerce_int(value):
    if isinstance(value, bool):
        return None, _err_msg("整数", value)
    if isinstance(value, int):
        return value, None
    if isinstance(value, float):
        if value.is_integer():
            return int(value), None
        return None, _err_msg("整数", value)
    if isinstance(value, str):
        s = value.strip()
        if re.fullmatch(r"[+-]?\d+", s):
            return int(s), None
        return None, ("需要整数，收到 %r（应传数字，如 8000，不要带单位）" % value)
    return None, _err_msg("整数", value)


def _coerce_bool(value):
    if isinstance(value, bool):
        return value, None
    if isinstance(value, int):
        return bool(value), None
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "1", "yes", "on", "y", "是", "追加"):
            return True, None
        if s in ("false", "0", "no", "off", "n", "否", "新建"):
            return False, None
    return None, _err_msg("布尔值（true/false）", value)


def _coerce_list(value):
    if value is None:
        return [], None
    if isinstance(value, list):
        return value, None
    if isinstance(value, tuple):
        return list(value), None
    if isinstance(value, dict):
        return [value], None       # 单节写成对象，不该整段丢掉
    if isinstance(value, str):
        return ([value] if value.strip() else []), None
    if isinstance(value, (int, float)):
        return [str(value)], None
    return [value], None


def _coerce_str(value):
    if isinstance(value, str):
        return value, None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value), None
    if isinstance(value, (dict, list)):
        return None, _err_msg("字符串（不要传对象/数组）", value)
    return str(value), None


_COERCE = {
    TYPE_PATH: _coerce_path,
    TYPE_STR: _coerce_str,
    TYPE_INT: _coerce_int,
    TYPE_BOOL: _coerce_bool,
    TYPE_LIST: _coerce_list,
}


# ---------------------------------------------------------------- 主入口
def _lookup(args, param, alias_index):
    """按「正名优先，其次任一别名」取值；都没有返回 _MISSING。"""
    if param in args and args[param] is not None:
        return args[param], param
    for a in alias_index.get(param, ()):
        if a != param and a in args and args[a] is not None:
            return args[a], a
    return _MISSING, None


def normalize(tool, args):
    """把模型给的参数洗成工具认识的形状。

    @returns (clean_args, error)：error 为 None 表示校验通过；
      error 非空时是**给模型看**的中文说明（含正确用法示例），调用方应
      直接把它当工具结果回灌，并跳过工具执行。
    """
    spec = spec_of(tool)
    if not spec:
        # 未登记的工具（外部注册的）不动它，保持向后兼容
        return (args if isinstance(args, dict) else {}), None

    raw = args if isinstance(args, dict) else {}
    if not isinstance(args, dict) and args not in (None, {}):
        return {}, ("【参数错误】%s 的 args 必须是 JSON 对象，收到 %s。\n正确用法：%s"
                    % (tool, type(args).__name__, usage_of(tool)))

    params = spec["params"]
    alias_index = {k: v["aliases"] for k, v in params.items()}
    alias_to_param = {}
    for canon, p in params.items():
        for a in p["aliases"]:
            alias_to_param.setdefault(a, canon)

    clean = {}
    unknown = []
    consumed = set()
    for key, value in raw.items():
        if key in META_KEYS:
            consumed.add(key)
            continue
        canon = alias_to_param.get(key)
        if canon is None:
            unknown.append(key)
            continue
        consumed.add(key)
        # 正名已在 clean 里，别名冲突时让正名赢
        if canon in clean:
            continue
        clean[canon] = value

    # 一个正名/别名都没命中，却塞了别的键：先把「参数名不对」说出来，
    # 这比报「缺少 path」更接近模型的真实错误（它以为 foler 就是 path）。
    if unknown and not clean:
        return {}, ("【参数错误】%s 无法识别的参数：%s。本工具只接受 %s。\n正确用法：%s"
                    % (tool, "、".join(sorted(unknown)),
                       "、".join(sorted(params)), usage_of(tool)))

    # 逐参数校验：缺必填 / 类型不对 / 补默认值
    for canon, p in params.items():
        value = clean.get(canon, _MISSING)
        if value is _MISSING:
            if p["required"]:
                return {}, ("【参数错误】%s 缺少必填参数 %s。\n正确用法：%s"
                            % (tool, canon, usage_of(tool)))
            if p["default"] is not _MISSING:
                clean[canon] = p["default"]
            continue
        fn = _COERCE.get(p["type"])
        if fn is None:
            continue
        got, bad = fn(value)
        if bad:
            return {}, ("【参数错误】%s 的 %s %s。\n正确用法：%s"
                        % (tool, canon, bad, usage_of(tool)))
        if p["type"] in (TYPE_STR, TYPE_PATH) and p["required"] and not got.strip():
            return {}, ("【参数错误】%s 的 %s 不能为空。\n正确用法：%s"
                        % (tool, canon, usage_of(tool)))
        clean[canon] = got

    # 未识别的额外键保留（不参与执行，但不至于把调用方的其它字段吃掉）
    for k in unknown:
        clean.setdefault(k, raw[k])
    return clean, None
