# -*- coding: utf-8 -*-
"""
fc_protocol —— 原生工具调用协议层（P0-2）
========================================
前面几轮 agent 循环用的是自造 JSON：``{"thought":..,"tool":..,"args":..}``，
一轮只能调一个工具，结果还得塞进 role=user 的文本里。实测 llama-server 上的
Qwen3.6-35B-A3B 支持标准 ``tools`` 参数，能一次返回多个 ``tool_calls``：

    tools 请求 → 5.2s 返回 tool_calls（带 id）
    一次问三件事 → 同轮返回 3 个并行 tool_calls，参数全对

所以这里补的是「协议层」而不是「换模型」：把 tool_args 的参数契约升成 JSON
Schema 发给后端，再把各家返回的 tool_calls 洗成同一种形状。

纯函数层：不联网、不依赖 GUI、不读文件，可单测。
"""

import json

import tool_args

__all__ = ["TOOL_DESC", "schema_of", "schema_for", "normalize_calls",
           "assistant_turn", "tool_turn", "to_ollama_messages", "READ_ONLY"]

# ask 模式只读白名单（与 deepbuddy.READ_ONLY_TOOLS 同口径，这里独立一份免得循环依赖）
READ_ONLY = ("list_dir", "read_file", "grep", "glob", "web_search",
             "fetch_url", "poll_process", "finish", "swarm",
             "browser_extract", "browser_tabs",
             "computer_screen", "computer_windows")

# 工具描述：一行一个，进 schema 用。写得比散文短，省 token 也够模型判断。
TOOL_DESC = {
    "list_dir": "列出目录内容（含大小）；大目录 offset/limit 分页。",
    "read_file": "读文本；多文件 paths（最多 8）；offset/limit 按行区间，start_char/max_chars 按字符续读。",
    "write_file": "覆盖写入文本；已存在自动备份 .dbak。",
    "append_file": "末尾追加文本。",
    "edit_file": "精确替换一段；old_string 须逐字符一致且唯一，找不到先 read_file。",
    "apply_patch": "补丁式多文件编辑：Add/Update/Delete File，上下文/删/增/@@ 锚点/Move to 改名；原子落盘。",
    "worktree": "git 工作副本：create 开副本，remove 丢弃，list 查看；仅 git 目录有效。",
    "bulk_replace": "跨文件批量替换同一字符串（函数名/接口名/常量）；命中文件一起改，自动备份 .dbak 并复查残留；字面匹配非正则。",
    "grep": "按内容搜索，返回 文件:行号: 命中行；context 前后行。",
    "glob": "按文件名通配符查找（** 递归）。",
    "swarm": "蜂群：复杂任务拆 2–16 子 Agent，depends_on 表达先后，最多 4 并发；结束审计只读核对再汇总裁决。",
    "write_docx": "生成 Word；长文档先骨架，再 append_docx 分次补。",
    "append_docx": "往已存在 .docx 尾部追加章节。",
    "run_python": "执行本机 Python，返回 stdout/stderr 与退出码。",
    "run_shell": "执行一条 cmd 命令行。",
    "start_process": "后台长驻命令，立即返回进程 id。",
    "poll_process": "查看后台进程新输出与存活。",
    "stop_process": "结束后台进程。",
    "web_search": "联网搜索，返回标题/摘要/链接。",
    "fetch_url": "抓取网页正文纯文本。",
    "write_pptx": "生成 PowerPoint（.pptx），真实生成文件。",
    "make_video": "文字卡片/图片合成 MP4，可加 BGM、配音、转场。",
    "ai_video": "调即梦 Seedance 2.5 生成 AI 视频并下载 MP4；受 max_credits 上限保护。",
    "text_to_speech": "edge-tts 生成配音 mp3/wav，可指定音色与语速。",
    "browser_open": "打开 Playwright 浏览器访问网址（保留登录态）；默认后台无头，需要操作才传 visible=true。",
    "browser_click": "在浏览器点击 CSS 选择器或可见文字。",
    "browser_type": "在浏览器输入文字（可按回车提交）。",
    "browser_extract": "读取当前网页可见文字（可按选择器截取）。",
    "browser_screenshot": "网页截图并落盘。",
    "browser_download": "下载文件存工作目录：url 直链或 selector/text 点按钮。",
    "browser_scroll": "滚动网页。",
    "browser_press": "在浏览器按一个键（Enter/Escape）。",
    "browser_back": "浏览器后退。",
    "browser_forward": "浏览器前进。",
    "browser_tabs": "列出浏览器标签页。",
    "browser_switch_tab": "切换到指定标签页。",
    "browser_wait": "等待网页元素或若干秒。",
    "browser_close": "关闭当前网页（窗口保留）。",
    "computer_screen": "读取屏幕尺寸与当前活动窗口。",
    "computer_screenshot": "截取整个桌面并落盘。",
    "computer_windows": "列出可见窗口标题与位置。",
    "computer_activate": "按标题激活窗口。",
    "computer_click": "屏幕坐标点击鼠标（左/右/中键）。",
    "computer_move": "鼠标移动到屏幕坐标。",
    "computer_type": "向当前焦点窗口输入文字（中文走剪贴板）。",
    "computer_hotkey": "组合快捷键，如 ctrl+s。",
    "computer_press": "单个键，如 enter/esc。",
    "computer_scroll": "滚动鼠标滚轮。",
    "computer_open": "打开程序、文件、文件夹或网址。",
    "computer_wait": "等待若干秒。",
    "computer_clipboard": "读取或写入剪贴板。",
    "plan": "建立任务清单（3~6 步），聊天区显示进度。",
    "check": "更新任务清单某项状态（进行中/已完成）。",
    "propose_plan": "提交执行计划，等用户批准后再动手（先审后做）。",
    "finish": "任务结束，给用户最终答复。",
}

# 参数描述：{工具: {参数: 说明}}
PARAM_DESC = {
    "path": "绝对或相对路径（相对路径按工作目录解析）",
    "max_chars": "最多读/取多少个字符",
    "offset": "读文件=行号(从1)，列目录=条目序号(从0)，grep=跳过前 N 处命中",
    "limit": "返回多少条/行（配合 offset 用）",
    "start_char": "超长单行文件从第几个字符续读（从 0 起）",
    "old_string": "要替换的原文，须与文件内容逐字符一致且唯一",
    "new_string": "替换成的新文本；允许为空（等于删除这段）",
    "replace_all": "true 时替换所有出现位置；默认只替换唯一一处",
    "pattern": "搜索正则或普通文本（正则失效按纯文本匹配）",
    "glob": "只搜这些文件，如 *.py 或 *.js,*.ts",
    "max_results": "最多返回多少个结果",
    "max_workers": "最多同时并发的子 Agent 数量（1–6）",
    "mode": "work=真正执行子任务（默认）；advice=只读参谋分析",
    "merge": "是否在子 Agent 完成后做汇总裁决",
    "ignore_case": "忽略大小写",
    "content": "要写入或追加的完整文本",
    "title": "文档标题",
    "sections": "章节数组，每项 {heading, paras[], bullets[]}",
    "paras": "段落数组（每项一句话）",
    "bullets": "要点数组（每项一句话）",
    "code": "要执行的 Python 代码",
    "command": "要执行的命令行",
    "cwd": "工作目录（可选，默认工作区）",
    "id": "进程 id",
    "query": "搜索关键词",
    "url": "http/https 网址",
    "steps": "步骤数组，每项一句可执行的描述",
    "summary": "计划的一句话概述",
    "index": "第几步（从 1 开始）",
    "status": "状态：doing 或 done",
    "answer": "给用户的最终答复",
    "slides": "页数组；每项 {title, subtitle, bullets[], paras[], image, notes, duration, layout}",
    "subtitle": "副标题",
    "theme": "配色：light 或 dark",
    "aspect": "画幅：16:9 或 4:3",
    "output": "输出文件的绝对或相对路径",
    "width": "视频宽度（像素）",
    "height": "视频高度（像素）",
    "fps": "视频帧率",
    "duration": "每页时长（秒）",
    "transition": "转场时长（秒，可用小数）",
    "audio": "背景音乐文件路径",
    "voiceover": "要合成进视频的配音文本",
    "voice": "edge-tts 音色 ID",
    "rate": "语速，例如 +0% / +15%",
    "prompt": "生成提示词 / 动作描述",
    "model": "模型 ID（默认 seedance_2.5）",
    "ratio": "画面比例，例如 16:9 / 9:16",
    "resolution": "分辨率，例如 720p / 1080p",
    "max_credits": "本次最多消耗的积分上限",
    "selector": "CSS 选择器；不传则用可见文字定位",
    "text": "输入/要查找的文字",
    "enter": "输入后是否按回车",
    "clear": "输入前是否清空",
    "timeout": "超时秒数",
    "key": "按键名，如 Enter、Control+S",
    "keys": "组合键数组，如 [\"ctrl\",\"s\"]",
    "dy": "纵向滚动量（正数向下）",
    "dx": "横向滚动量",
    "x": "屏幕 X 坐标",
    "y": "屏幕 Y 坐标",
    "clicks": "点击次数（1~3）",
    "button": "鼠标键：left/right/middle",
    "method": "输入方式：paste（默认，支持中文）或 key",
    "amount": "滚轮格数",
    "app": "程序名、文件/文件夹路径或网址",
    "seconds": "等待秒数",
    "full_page": "是否截整页",
    "path": "保存路径（绝对路径；相对路径按工作目录解析；也可以是目录）",
}

_JSON_TYPE = {
    tool_args.TYPE_PATH: "string",
    tool_args.TYPE_STR: "string",
    tool_args.TYPE_INT: "integer",
    tool_args.TYPE_BOOL: "boolean",
    tool_args.TYPE_LIST: "array",
}

# 协议动作（不是 TOOLS 里的真实工具，但同一套 schema 发出去）
_PROTOCOL_PARAMS = {
    "plan": {"steps": tool_args._p(["steps"], tool_args.TYPE_LIST, True)},
    "check": {"index": tool_args._p(["index"], tool_args.TYPE_INT, True),
              "status": tool_args._p(["status"], tool_args.TYPE_STR, False, "done")},
    "propose_plan": {"summary": tool_args._p(["summary"], tool_args.TYPE_STR, False, ""),
                     "steps": tool_args._p(["steps"], tool_args.TYPE_LIST, True)},
    "finish": {"answer": tool_args._p(["answer"], tool_args.TYPE_STR, True)},
}


def _params_of(tool):
    spec = tool_args.spec_of(tool)
    if spec:
        return spec["params"]
    return _PROTOCOL_PARAMS.get(tool)


def _prop(param, p):
    t = _JSON_TYPE.get(p["type"], "string")
    prop = {"type": t}
    desc = p.get("desc") or PARAM_DESC.get(param)
    if desc:
        prop["description"] = desc
    if t == "array":
        prop["items"] = {"type": "string"}
    return prop


def schema_of(tool):
    """单个工具的 JSON Schema；未知工具返回 None。"""
    params = _params_of(tool)
    if params is None:
        return None
    props = {name: _prop(name, p) for name, p in params.items()}
    if tool in ("write_pptx", "make_video"):
        # 嵌套对象不能按普通 string 数组发，否则模型会把整页内容压成一行。
        props["slides"] = {
            "type": "array",
            "description": TOOL_DESC.get(tool, ""),
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "页标题"},
                    "subtitle": {"type": "string", "description": "副标题"},
                    "bullets": {"type": "array", "items": {"type": "string"},
                                "description": "要点，每项一句"},
                    "paras": {"type": "array", "items": {"type": "string"},
                              "description": "正文段落，每项一段"},
                    "image": {"type": "string", "description": "配图路径（可选）"},
                    "notes": {"type": "string", "description": "演讲者备注（可选）"},
                    "duration": {"type": "number", "description": "视频里这一页的秒数（可选）"},
                    "layout": {"type": "string",
                               "description": "cover/content/section，默认 content"},
                },
            },
        }
    if tool == "swarm":
        # 子 Agent 要能分别指定名字、职责、只读/执行模式与依赖（DAG 波次）
        props["roles"] = {
            "type": "array",
            "description": "2–16 个子 Agent；给 name（名字）、focus（子任务）、depends_on（上游子 Agent 名字，可空）",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "子 Agent 名字，如 执行/验证/审查"},
                    "focus": {"type": "string", "description": "这位子 Agent 具体负责什么"},
                    "mode": {"type": "string", "enum": ["work", "advice"],
                             "description": "work=可读写执行；advice=只读参谋（可选，默认 work）"},
                    "icon": {"type": "string",
                             "description": "code/search/review/risk/write/data/plan/general"},
                    "tier":{"type":"string","enum":["auto","main","worker"]},
                    "priority":{"type":"integer","minimum":0,"maximum":9},
                    "depends_on": {"type": "array", "items": {"type": "string"},
                                   "description": "依赖的上游子 Agent 名字；为空则第一波并发执行"},
                },
                "required": ["name", "focus"],
            },
        }
        props["mode"] = {
            "type": "string", "enum": ["work", "advice"],
            "description": "整体模式：work=子 Agent 真正干活（默认）；advice=只读分析",
        }
        props["verify"] = {
            "type": "boolean",
            "description": "是否在子 Agent 结束后运行只读质量审计 Agent（默认 true）",
        }
    req = [name for name, p in params.items() if p["required"]]
    fn = {"name": tool,
          "description": TOOL_DESC.get(tool, tool),
          "parameters": {"type": "object", "properties": props}}
    if req:
        fn["parameters"]["required"] = req
    return {"type": "function", "function": fn}


def schema_for(mode="agent", names=None, extra=None):
    """按模式给工具子集：ask 只发只读，plan 多一个 propose_plan。

    这不是为了省 token 而省——ask 模式下模型看不到写类工具，就不会去试，
    比「试了被拦下再解释」省一整轮。

    @param names: 允许出现的工具名（来自注册表，已扣掉 disabled_tools）；
                  默认按 tool_args.SPECS 全集。
    @param extra: 额外 schema（MCP 等外部工具，已是完整 {"type":"function"} 结构）。
    """
    base = list(names) if names is not None else list(tool_args.SPECS)
    if mode == "ask":
        allowed = [n for n in base if n in READ_ONLY] + ["finish"]
    elif mode == "plan":
        allowed = base + ["propose_plan", "plan", "check", "finish"]
    else:
        allowed = base + ["plan", "check", "finish"]
    out = []
    for n in allowed:
        s = schema_of(n)
        if s:
            out.append(s)
    for s in (extra or []):
        if isinstance(s, dict) and s.get("function", {}).get("name"):
            out.append(s)
    return out


# ---------------------------------------------------------------- 返回解析
def _load_args(raw):
    """tool_calls.function.arguments：可能是 JSON 字符串，也可能已经是对象。"""
    if isinstance(raw, dict):
        return raw, None
    if raw is None or raw == "":
        return {}, None
    if not isinstance(raw, str):
        return {}, "arguments 类型异常：%s" % type(raw).__name__
    try:
        obj = json.loads(raw)
    except Exception as e:
        return {}, "arguments 不是合法 JSON（%s）：%s" % (str(e)[:60], raw[:80])
    if not isinstance(obj, dict):
        return {}, "arguments 必须是 JSON 对象，收到 %s：%s" % (
            type(obj).__name__, raw[:80])
    return obj, None


def normalize_calls(message):
    """把各家返回的 tool_calls 洗成统一形状。

    @param message: 模型响应里的 message（dict），或直接是 tool_calls 列表
    @returns [{id, name, args, raw_args, parse_error}]
      - id：后端没给就补一个稳定的 call_<序号>，用于和 role:tool 配对
      - parse_error：参数 JSON 坏了时给一句给模型看的话（args 退化成 {}）
    """
    if isinstance(message, dict):
        calls = message.get("tool_calls")
        if calls is None:
            calls = (message.get("function_call") and [message["function_call"]]) or []
    else:
        calls = message or []

    out = []
    for i, c in enumerate(calls or []):
        if not isinstance(c, dict):
            continue
        fn = c.get("function") if isinstance(c.get("function"), dict) else c
        name = str(fn.get("name") or "").strip()
        if not name:
            continue
        raw = fn.get("arguments", fn.get("args"))
        args, bad = _load_args(raw)
        out.append({
            "id": str(c.get("id") or ("call_%d" % i)),
            "name": name,
            "args": args,
            "raw_args": raw,
            "parse_error": bad,
        })
    return out


def assistant_turn(content, calls, thinking=""):
    """回灌历史用的 assistant 消息（OpenAI 形状：arguments 是字符串）。

    即使后端返回的 arguments 已是对象，这里也统一成字符串：llama.cpp/OpenAI
    都要求字符串，Ollama 那边由 to_ollama_messages 反向转回去。
    """
    msg = {"role": "assistant", "content": content or ""}
    if thinking:
        msg["reasoning_content"] = thinking
    if calls:
        msg["tool_calls"] = [{
            "id": c["id"],
            "type": "function",
            "function": {
                "name": c["name"],
                "arguments": (c["raw_args"] if isinstance(c["raw_args"], str)
                              else json.dumps(c["args"] or {}, ensure_ascii=False)),
            },
        } for c in calls]
    return msg


def tool_turn(call_id, name, text):
    """role:tool 的结果消息。content 一律字符串（各家都这么要求）。"""
    return {"role": "tool", "tool_call_id": call_id, "name": name,
            "content": str(text)}


def to_ollama_messages(messages):
    """OpenAI 形状的历史 → Ollama /api/chat 形状（云端代理也是这个协议）。

    Ollama 的差异：assistant.tool_calls[].function.arguments 要对象；
    tool 消息用 tool_name 而不是 tool_call_id。
    """
    id_to_name = {}
    out = []
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        m2 = dict(m)
        calls = m2.get("tool_calls")
        if calls:
            new_calls = []
            for c in calls:
                c2 = {"type": "function",
                      "function": {"name": c["function"]["name"],
                                   "arguments": _load_args(
                                       c["function"].get("arguments"))[0]}}
                new_calls.append(c2)
                id_to_name[c.get("id")] = c["function"]["name"]
            m2["tool_calls"] = new_calls
            m2.pop("reasoning_content", None)
        if m2.get("role") == "tool":
            name = m2.get("name") or id_to_name.get(m2.get("tool_call_id"), "")
            m2.pop("tool_call_id", None)
            m2.pop("name", None)
            if name:
                m2["tool_name"] = name
        out.append(m2)
    return out
