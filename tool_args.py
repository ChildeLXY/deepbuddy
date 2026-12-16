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
                 '{"paths":["D:\\\\a.py","D:\\\\b.py","D:\\\\c.py"]}',
        "require_any": [("path", "paths")],
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, False, ""),
            # 一次读多个文件：模型改多文件前常要连读 3~5 个，一个个发就是 3~5 趟往返
            "paths": _p(["paths", "files", "file_list", "path_list"], TYPE_LIST, False),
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
    "apply_patch": {
        "usage": '{"patch":"*** Begin Patch\\\\n*** Add File: note.txt\\\\n+hello\\\\n*** End Patch"}',
        "params": {
            "patch": _p(["patch", "input", "diff", "text", "content"], TYPE_STR, True),
        },
    },
    "worktree": {
        "usage": '{"action":"create","path":"D:\\\\proj","name":"fix-ui"}',
        "params": {
            "action": _p(["action", "op", "cmd"], TYPE_STR, False, "create"),
            "path": _p(["path", "repo", "dir", "project"], TYPE_PATH, False, "."),
            "name": _p(["name", "label", "title"], TYPE_STR, False, ""),
            "dest": _p(["dest", "target", "worktree"], TYPE_PATH, False, ""),
            "force": _p(["force", "hard"], TYPE_BOOL, False, False),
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
            # 上下文行：命中行前后各带 N 行，省掉「grep 完再 read_file」的往返
            "context": _p(["context", "ctx", "before_after", "surrounding"],
                          TYPE_INT, False, 0),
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
    # 蜂群：并发子 Agent（可执行子任务；mode=advice 时可退回只读参谋）
    "swarm": {
        "usage": '{"goal":"把官网首页改成 v1.3.2 并验证","mode":"work",'
                 '"roles":[{"name":"执行","focus":"修改页面并验证","icon":"code"},'
                 '{"name":"审查","focus":"核对改动与遗漏","depends_on":["执行"]}],'
                 '"context":"已知信息…","verify":true,"max_workers":4}',
        "params": {
            "goal": _p(["goal", "task", "question", "objective"], TYPE_STR, True),
            "mode": _p(["mode", "execution", "work_mode"], TYPE_STR, False, "work"),
            "roles": _p(["roles", "agents", "branches", "experts"], TYPE_LIST, False),
            "context": _p(["context", "background", "material", "info"], TYPE_STR, False, ""),
            "max_workers": _p(["max_workers", "workers", "parallel", "n"], TYPE_INT, False, 0),
            "merge": _p(["merge", "synthesize", "judge"], TYPE_BOOL, False, True),
            "verify": _p(["verify", "audit", "review"], TYPE_BOOL, False, True),
        },
    },
    # 跨文件字面替换：批量改名/换接口一次改完，省掉「逐文件 read_file + edit_file」
    "bulk_replace": {
        "usage": '{"old_string":"old_name","new_string":"new_name","path":"D:\\\\proj","glob":"*.py"}',
        "params": {
            "old_string": _p(["old_string", "old_text", "old", "from", "find", "source"],
                             TYPE_STR, True),
            "new_string": _p(["new_string", "new_text", "new", "to", "replacement", "replace"],
                             TYPE_STR, True),
            "path": _p(PATH_ALIASES, TYPE_PATH, False, "."),
            "glob": _p(["glob", "filter", "include", "file_pattern"], TYPE_STR, False, ""),
            "dry_run": _p(["dry_run", "preview", "check_only", "simulate"],
                          TYPE_BOOL, False, False),
            "max_files": _p(["max_files", "limit", "max"], TYPE_INT, False, 50),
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
        "usage": '{"command":"python build.py"}',
        "params": {
            "command": _p(COMMAND_ALIASES, TYPE_STR, True),
            "cwd": _p(["cwd", "workdir", "working_dir"], TYPE_PATH, False),
            "allow_gui": _p(["allow_gui", "show_window", "visible"], TYPE_BOOL, False),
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
    # ---------------- 办公 / 媒体 ----------------
    "write_pptx": {
        "usage": '{"path":"D:\\\\资料\\\\演示.pptx","title":"标题","slides":[{"title":"页标题","bullets":["要点"]}]}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, True),
            "title": _p(["title", "name", "heading"], TYPE_STR, False, ""),
            "subtitle": _p(["subtitle", "sub", "tagline"], TYPE_STR, False, ""),
            "slides": _p(["slides", "pages", "sections", "chapters"], TYPE_LIST, False),
            "content": _p(CONTENT_ALIASES, TYPE_STR, False, ""),
            "theme": _p(["theme", "style"], TYPE_STR, False, "light"),
            "aspect": _p(["aspect", "ratio", "size"], TYPE_STR, False, "16:9"),
        },
    },
    "make_video": {
        "usage": '{"output":"D:\\\\资料\\\\视频.mp4","slides":[{"title":"封面","subtitle":"副标题"},{"title":"要点","bullets":["一","二"]}]}',
        "params": {
            "output": _p(["output", "output_path", "out", "path", "file_path", "save_path"],
                         TYPE_PATH, True),
            "slides": _p(["slides", "pages", "scenes"], TYPE_LIST, False),
            "text": _p(["text", "content", "body"], TYPE_STR, False, ""),
            "title": _p(["title", "name", "heading"], TYPE_STR, False, ""),
            "subtitle": _p(["subtitle", "sub", "tagline"], TYPE_STR, False, ""),
            "width": _p(["width", "w"], TYPE_INT, False, 1920),
            "height": _p(["height", "h"], TYPE_INT, False, 1080),
            "fps": _p(["fps", "frame_rate"], TYPE_INT, False, 30),
            "duration": _p(["duration", "seconds", "sec"], TYPE_INT, False, 4),
            "transition": _p(["transition", "fade"], TYPE_STR, False, "0.4"),
            "audio": _p(["audio", "bgm", "music", "soundtrack"], TYPE_PATH, False),
            "voiceover": _p(["voiceover", "narration", "voice_text"], TYPE_STR, False, ""),
            "voice": _p(["voice", "speaker"], TYPE_STR, False, "zh-CN-XiaoxiaoNeural"),
            "rate": _p(["rate", "speed"], TYPE_STR, False, "+0%"),
            "theme": _p(["theme", "style"], TYPE_STR, False, "light"),
        },
    },
    "ai_video": {
        "usage": '{"prompt":"一只鲸鱼娘在雨夜的城市街头回头，电影感","output":"D:\\\\资料\\\\ai.mp4","duration":5}',
        "params": {
            "output": _p(["output", "output_path", "out", "path", "file_path", "save_path"],
                         TYPE_PATH, True),
            "prompt": _p(["prompt", "text", "description", "content"], TYPE_STR, True),
            "model": _p(["model", "model_id"], TYPE_STR, False, "seedance_2.5"),
            "ratio": _p(["ratio", "aspect"], TYPE_STR, False, "16:9"),
            "resolution": _p(["resolution", "quality"], TYPE_STR, False, "720p"),
            "duration": _p(["duration", "seconds", "sec"], TYPE_INT, False, 5),
            "max_credits": _p(["max_credits", "credit_ceiling", "credits"], TYPE_INT, False, 60),
            "title": _p(["title", "name"], TYPE_STR, False, "DeepBuddy AI 视频"),
        },
    },
    "text_to_speech": {
        "usage": '{"text":"欢迎使用 DeepBuddy","output":"D:\\\\资料\\\\配音.mp3"}',
        "params": {
            "output": _p(["output", "output_path", "out", "path", "file_path", "save_path"],
                         TYPE_PATH, True),
            "text": _p(["text", "content", "body"], TYPE_STR, True),
            "voice": _p(["voice", "speaker"], TYPE_STR, False, "zh-CN-XiaoxiaoNeural"),
            "rate": _p(["rate", "speed"], TYPE_STR, False, "+0%"),
        },
    },
    # ---------------- 浏览器 ----------------
    "browser_open": {
        "usage": '{"url":"https://www.baidu.com"}  需要用户看着操作/扫码时：{"url":…,"visible":true}',
        "params": {
            "url": _p(URL_ALIASES + ["address", "site"], TYPE_STR, True),
            "timeout": _p(["timeout", "seconds"], TYPE_INT, False, 30),
            "visible": _p(["visible", "show", "headed"], TYPE_BOOL, False, False),
            "headless": _p(["headless", "hidden", "background"], TYPE_BOOL, False, False),
        },
    },
    "browser_click": {
        "usage": '{"selector":"#kw"}  或  {"text":"登录"}',
        "params": {
            "selector": _p(["selector", "css", "xpath", "locator"], TYPE_STR, False, ""),
            "text": _p(["text", "label", "contains"], TYPE_STR, False, ""),
            "timeout": _p(["timeout", "seconds"], TYPE_INT, False, 15),
        },
    },
    "browser_type": {
        "usage": '{"selector":"#kw","text":"DeepBuddy","enter":true}',
        "params": {
            "text": _p(["text", "content", "value"], TYPE_STR, True),
            "selector": _p(["selector", "css", "xpath", "locator"], TYPE_STR, False, ""),
            "enter": _p(["enter", "submit"], TYPE_BOOL, False, False),
            "clear": _p(["clear", "replace"], TYPE_BOOL, False, False),
            "timeout": _p(["timeout", "seconds"], TYPE_INT, False, 15),
        },
    },
    "browser_extract": {
        "usage": '{"selector":"body","max_chars":6000}',
        "params": {
            "selector": _p(["selector", "css", "xpath", "locator"], TYPE_STR, False, ""),
            "max_chars": _p(["max_chars", "limit", "chars"], TYPE_INT, False, 6000),
        },
    },
    "browser_screenshot": {
        "usage": '{"path":"D:\\\\资料\\\\网页.png","full_page":false}',
        "params": {
            "path": _p(PATH_ALIASES, TYPE_PATH, False),
            "full_page": _p(["full_page", "full", "all"], TYPE_BOOL, False, False),
        },
    },
    "browser_download": {
        "usage": '直链：{"url":"https://example.com/a.zip","path":"a.zip"}；'
                 '点页面按钮：{"selector":"a.download"} 或 {"text":"下载"}',
        "require_any": [("url", "selector", "text")],
        "params": {
            "url": _p(URL_ALIASES + ["download_url", "site"], TYPE_STR, False, ""),
            "selector": _p(["selector", "css", "xpath", "locator"], TYPE_STR, False, ""),
            "text": _p(["text", "label", "contains", "button_text"], TYPE_STR, False, ""),
            "path": _p(PATH_ALIASES, TYPE_PATH, False, ""),
            "timeout": _p(["timeout", "seconds", "wait"], TYPE_INT, False, 60),
        },
    },
    "browser_scroll": {
        "usage": '{"dy":600}',
        "params": {
            "dy": _p(["dy", "y", "amount"], TYPE_INT, False, 600),
            "dx": _p(["dx", "x"], TYPE_INT, False, 0),
        },
    },
    "browser_press": {
        "usage": '{"key":"Enter"}',
        "params": {"key": _p(["key", "keys"], TYPE_STR, True)},
    },
    "browser_back": {"usage": "{}", "params": {}},
    "browser_forward": {"usage": "{}", "params": {}},
    "browser_tabs": {"usage": "{}", "params": {}},
    "browser_switch_tab": {
        "usage": '{"index":0}',
        "params": {"index": _p(["index", "tab", "n"], TYPE_INT, False, 0)},
    },
    "browser_wait": {
        "usage": '{"seconds":2}',
        "params": {
            "selector": _p(["selector", "css", "xpath"], TYPE_STR, False, ""),
            "seconds": _p(["seconds", "sec", "wait"], TYPE_INT, False, 2),
        },
    },
    "browser_close": {"usage": "{}", "params": {}},
    # ---------------- 电脑接管 ----------------
    "computer_screen": {"usage": "{}", "params": {}},
    "computer_screenshot": {
        "usage": '{"path":"D:\\\\资料\\\\桌面.png"}',
        "params": {"path": _p(PATH_ALIASES, TYPE_PATH, False)},
    },
    "computer_windows": {"usage": "{}", "params": {}},
    "computer_activate": {
        "usage": '{"title":"记事本"}',
        "params": {"title": _p(["title", "name", "window"], TYPE_STR, True)},
    },
    "computer_click": {
        "usage": '{"x":100,"y":200,"clicks":1,"button":"left"}',
        "params": {
            "x": _p(["x", "left"], TYPE_INT, True),
            "y": _p(["y", "top"], TYPE_INT, True),
            "clicks": _p(["clicks", "count"], TYPE_INT, False, 1),
            "button": _p(["button", "mouse"], TYPE_STR, False, "left"),
        },
    },
    "computer_move": {
        "usage": '{"x":100,"y":200}',
        "params": {
            "x": _p(["x", "left"], TYPE_INT, True),
            "y": _p(["y", "top"], TYPE_INT, True),
        },
    },
    "computer_type": {
        "usage": '{"text":"你好，DeepBuddy"}',
        "params": {
            "text": _p(["text", "content", "value"], TYPE_STR, True),
            "method": _p(["method", "mode"], TYPE_STR, False, "paste"),
        },
    },
    "computer_hotkey": {
        "usage": '{"keys":["ctrl","s"]}  或  {"keys":"ctrl+s"}',
        "params": {"keys": _p(["keys", "key", "shortcut"], TYPE_LIST, True)},
    },
    "computer_press": {
        "usage": '{"key":"enter"}',
        "params": {"key": _p(["key", "keys"], TYPE_STR, True)},
    },
    "computer_scroll": {
        "usage": '{"amount":3}',
        "params": {"amount": _p(["amount", "clicks", "delta"], TYPE_INT, False, 3)},
    },
    "computer_open": {
        "usage": '{"app":"notepad","allow_gui":true}  或  {"path":"D:\\\\资料","allow_gui":true}',
        "params": {
            "app": _p(["app", "application", "name", "target", "path", "file"], TYPE_STR, True),
            "allow_gui": _p(["allow_gui", "show_window", "visible"], TYPE_BOOL, False),
        },
    },
    "computer_wait": {
        "usage": '{"seconds":1}',
        "params": {"seconds": _p(["seconds", "sec", "wait"], TYPE_INT, False, 1)},
    },
    "computer_clipboard": {
        "usage": '{"text":"要复制的内容"}  或  {} 读取剪贴板',
        "params": {"text": _p(["text", "content", "value"], TYPE_STR, False)},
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

    # 二选一必填（如 read_file 的 path / paths）：至少给一个，否则在参数层就拦住
    for group in spec.get("require_any", []):
        if not any(clean.get(k) not in (None, "", [], {}) for k in group):
            return {}, ("【参数错误】%s 缺少必填参数 %s。\n正确用法：%s"
                        % (tool, " 或 ".join(group), usage_of(tool)))

    # 未识别的额外键保留（不参与执行，但不至于把调用方的其它字段吃掉）
    for k in unknown:
        clean.setdefault(k, raw[k])
    return clean, None
