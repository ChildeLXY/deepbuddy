# -*- coding: utf-8 -*-
"""JSON 截断修复 + 文档分节写的回归测试（不依赖网络/模型）。"""
import json
import os
import sys
import tempfile
import types
import zipfile

# 系统 python 没装 pywebview：先打桩，再把被 deepbuddy 抢走的 stdout 拿回来
_REAL_OUT = sys.stdout
_REAL_ERR = sys.stderr
sys.modules.setdefault("webview", types.ModuleType("webview"))
import deepbuddy as db

sys.stdout = _REAL_OUT
sys.stderr = _REAL_ERR

FAIL = []
PASS = [0]


def check(name, cond, extra=""):
    if cond:
        print("  [PASS] %s" % name)
        PASS[0] += 1
    else:
        print("  [FAIL] %s %s" % (name, extra))
        FAIL.append(name)


# ---------------------------------------------------------------- 1. 截图里的真实残片
TRUNC = (
    '{"thought":"正在生成 DeepBuddy 的自我介绍文档。","tool":"write_docx","args":'
    '{"path":"D:\\\\DeepBuddy\\\\workspace\\\\DeepBuddy_Introduction.docx","title":"DeepBuddy 自我介绍",'
    '"sections":[{"heading":"关于 DeepBuddy","paras":["DeepBuddy 是一个运行在 Windows 电脑上的本地 AI 代理'
    '，专注于真动手干活的本地 Agent。它能读文件、跑命令、写代码、出文档，具备 Agent/Plan/Ask 三种模式和专家中心功能。'
    '",""],"bullets":["主打真动手干活"],"paras":[],"bullets":[],"paras":[],"bullets":[],"paras":'
)

print("[1] 截断 JSON 的修复")
obj = db._extract_json(TRUNC)
check("能解析出对象", isinstance(obj, dict), repr(obj)[:200])
if isinstance(obj, dict):
    check("tool 正确", obj.get("tool") == "write_docx", str(obj.get("tool")))
    check("标了截断", obj.get("_truncated") is True, str(obj.get("_truncated")))
    title, blocks = db._docx_collect(obj.get("args") or {})
    check("标题保留", title == "DeepBuddy 自我介绍", title)
    check("段落有内容", any(k == "p" for k, _ in blocks), str(blocks[:3]))
    check("没有 dict 字符串混进正文",
          all("{" not in t and "'paras'" not in t for _, t in blocks),
          str([t for _, t in blocks][:3]))
    check("空段落被丢掉", all(t.strip() for _, t in blocks))

# ---------------------------------------------------------------- 2. 常规容错
print("[2] 常规容错")
CASES = [
    ('```json\n{"tool":"finish","args":{"answer":"好了"}}\n```', "finish"),
    ('前面废话一堆 {"tool":"list_dir","args":{"path":"D:/"}} 后面还有废话', "list_dir"),
    ('{"tool":"finish","args":{"answer":"x"},}', "finish"),
    ('{"name":"read_file","arguments":"{\\"path\\": \\"D:/a.txt\\"}"}', "read_file"),
    # 真实模型会这么写：工具调用 + finish 塞进同一个对象，标准解析会取到 finish
    ('{"thought":"写文档","tool":"write_docx","args":{"path":"D:/a.docx",'
     '"sections":[{"heading":"H","paras":["P"]}]},"tool":"finish",'
     '"args":{"answer":"文档已创建"}}', "write_docx"),
    # 截断在 args 中间、完全没有闭合
    ('{"thought":"写","tool":"write_docx","args":{"path":"D:/b.docx","sections":['
     '{"heading":"章","paras":["半截段落', "write_docx"),
]
for text, want in CASES:
    got = db._extract_json(text)
    check("解析 %s" % want, got is not None and got.get("tool") == want, repr(text)[:80])
check("纯废话返回 None", db._extract_json("我不会。") is None)
check("非工具 JSON 不当工具调用",
      db._extract_json('{"a":1}') is None)

# args 被字符串化时也要还原成 dict
got = db._extract_json('{"tool":"read_file","args":"{\\"path\\":\\"D:/a.txt\\"}"}')
check("args 字符串还原", isinstance((got or {}).get("args"), dict), repr(got))

# ---------------------------------------------------------------- 3. 文档生成 + 追加
print("[3] write_docx / append_docx")
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "t.docx")
r1 = db.tool_write_docx({"path": path, "title": "测试文档",
                         "sections": [{"heading": "第一节",
                                       "paras": ["第一段", {"text": "第二段（对象写法）"}],
                                       "bullets": ["要点一"]}]})
check("首写成功", os.path.isfile(path) and "已生成" in r1, r1[:120])
check("首写大小合理", os.path.getsize(path) > 800, str(os.path.getsize(path)))

r2 = db.tool_append_docx({"path": path,
                         "sections": [{"heading": "第二节", "paras": ["追加段落"]}]})
check("追加成功", "已追加" in r2, r2[:160])
check("追加后文件变大", os.path.getsize(path) > 800)

with zipfile.ZipFile(path) as z:
    xml = z.read("word/document.xml").decode("utf-8")
check("两节都在", "第一节" in xml and "第二节" in xml)
check("追加内容存在", "追加段落" in xml)
check("对象写法被转成文本", "第二段（对象写法）" in xml and "{&#39;text&#39;" not in xml)
check("没有重复 sectPr", xml.count("<w:sectPr") == 1, str(xml.count("<w:sectPr")))
check("包校验通过", zipfile.ZipFile(path).testzip() is None)

r3 = db.tool_append_docx({"path": os.path.join(tmp, "new.docx"),
                         "sections": [{"heading": "新文档", "paras": ["第一次就 append"]}]})
check("append 到不存在的文件自动新建", "已生成" in r3 and os.path.isfile(os.path.join(tmp, "new.docx")), r3[:120])

# ---------------------------------------------------------------- 4. 截断残片直接产出文档
print("[4] 截图里的残片直接生成文档")
path2 = os.path.join(tmp, "salvage.docx")
r = db.tool_write_docx(dict((obj or {}).get("args") or {}, path=path2))
check("残片能落成文件", os.path.isfile(path2) and "已生成" in r, r[:120])
if os.path.isfile(path2):
    with zipfile.ZipFile(path2) as z:
        xml2 = z.read("word/document.xml").decode("utf-8")
    check("残片里的正文没丢", "专注于真动手干活" in xml2)
    check("残片标题在", "DeepBuddy 自我介绍" in xml2)

# ---------------------------------------------------------------- 5. 谎报成功拦截
print("[5] finish 谎报成功拦截")
check("真没产出时判为谎报",
      db._fake_finish_path("文档已创建，文件地址为：D:\\nope.docx", []) == "D:\\nope.docx")
check("其他产出不能证明目标已完成",
      db._fake_finish_path("文档已创建，文件地址为：D:\\nope.docx", ["D:\\real.docx"]) == r"D:\nope.docx")
check("普通答复不误伤",
      db._fake_finish_path("这个文件不存在，建议先检查 D:\\a.txt", []) is None)
check("finish 不带路径不误伤",
      db._fake_finish_path("已经完成，谢谢", []) is None)

# ---------------------------------------------------------------- 6. 工具注册
print("[6] 注册与白名单")
check("TOOLS 有 append_docx", "append_docx" in db.TOOLS)
check("_brief 支持 append_docx", db._brief("append_docx", {"path": "D:/x.docx"}) == "D:/x.docx")

print("\n结果：%d 项通过，%d 项失败" % (PASS[0], len(FAIL)))
if FAIL:
    print("失败项：" + "、".join(FAIL))
    sys.exit(1)
print("全部通过")
