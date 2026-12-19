# -*- coding: utf-8 -*-
"""
office_tools —— Office 文档处理组件（Word / PowerPoint / Excel 生成与读取）

本模块是 DeepBuddy V1.5.0 官方组件「office-docs」的入口，同时也是 1.4.x 源码回退时
主程序可直接 import 的根目录副本。行为对齐历史内置实现：

  * write_docx / append_docx  移植自 deepbuddy.py 的 tool_write_docx / tool_append_docx
  * write_pptx                移植自 media_tools.write_pptx
  * write_xlsx                新增 Excel 生成（vendor 内置 xlsxwriter）
  * read_docx / read_pptx / read_xlsx  标准库 zipfile + XML 提取文本，不依赖第三方

面向模型/用户的返回值：
  * 写接口返回中文结果字符串（失败时是可操作的中文报错，不抛裸 traceback）；
  * 读接口返回结构化 dict：成功 {"ok": True, ...}，失败 {"ok": False, "error": "中文报错"}。
"""

import json
import os
import re
import shutil
import sys
import time
import zipfile

# ---------------------------------------------------------------- 自举：自身目录 + vendor 插到 sys.path 最前
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
_VENDOR = os.path.join(_HERE, "vendor")
if os.path.isdir(_VENDOR) and _VENDOR not in sys.path:
    sys.path.insert(0, _VENDOR)


# ================================================================ 路径与基础工具
def _resolve(base_dir, path, default=""):
    """把相对路径解析到 base_dir 工作目录；绝对路径原样保留。"""
    p = str(path or default or "").strip().strip('"').strip("'")
    if not p:
        p = default
    if not p:
        return ""
    if not os.path.isabs(p):
        p = os.path.join(base_dir or os.getcwd(), p)
    return os.path.normpath(p)


def _ensure_parent(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def _fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % n)
        n /= 1024.0
    return "%.1f GB" % n


# ================================================================ Word 辅助
def _xml_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _as_text(item):
    """把模型可能塞进数组里的各种东西统一成字符串。

    本地模型经常把 paras/bullets 写成 [{"text":"..."}] 甚至混进 {"paras":[]} 这类
    键值对；直接 str(dict) 会往文档里打印一堆 Python 字典，所以这里认 key。
    """
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, (int, float)):
        return str(item)
    if isinstance(item, dict):
        for k in ("text", "content", "para", "value", "t", "item", "point"):
            if isinstance(item.get(k), str) and item[k].strip():
                return item[k].strip()
        return ""
    if isinstance(item, list):
        return " ".join(_as_text(x) for x in item if _as_text(x))
    return ""


def _docx_collect(args):
    """把模型的参数规整成 [(kind, text), …]；kind: h=小标题 p=段落 b=要点"""
    title = str(args.get("title") or "").strip()
    blocks = []
    secs = args.get("sections")
    if isinstance(secs, dict):
        secs = [secs]
    if isinstance(secs, list):
        for s in secs:
            if isinstance(s, str):
                if s.strip():
                    blocks.append(("h", s.strip()))
                continue
            if not isinstance(s, dict):
                continue
            h = _as_text(s.get("heading") or s.get("title") or s.get("h"))
            if h:
                blocks.append(("h", h))
            for t in (s.get("paras") or s.get("paragraphs") or []):
                txt = _as_text(t)
                if txt:
                    blocks.append(("p", txt))
            for t in (s.get("bullets") or s.get("points") or []):
                txt = _as_text(t)
                if txt:
                    blocks.append(("b", txt))
            # 有的模型把正文直接写在 section["content"] 里
            c = _as_text(s.get("content"))
            if c:
                for t in re.split(r"\n\s*\n", c):
                    if t.strip():
                        blocks.append(("p", t.strip()))
    paras = args.get("paras")
    if isinstance(paras, list):
        for t in paras:
            txt = _as_text(t)
            if txt:
                blocks.append(("p", txt))
    elif isinstance(paras, str) and paras.strip():
        blocks.append(("p", paras.strip()))
    content = args.get("content")
    if isinstance(content, str) and content.strip():
        for t in re.split(r"\n\s*\n|\r\n\s*\r\n", content.strip()):
            if t.strip():
                blocks.append(("p", t.strip()))
    return title, blocks


def _docx_python_docx(path, title, blocks):
    from docx import Document
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn

    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "等线"
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), "等线")
    if title:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(12)
        r = p.add_run(title)
        r.bold = True
        r.font.size = Pt(18)
        r.font.name = "黑体"
        r.element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
    for kind, text in blocks:
        if kind == "h":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(10)
            p.paragraph_format.space_after = Pt(6)
            r = p.add_run(text)
            r.bold = True
            r.font.size = Pt(14)
            r.font.name = "黑体"
            r.element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
        elif kind == "b":
            p = doc.add_paragraph(style="List Bullet")
            p.add_run(text)
        else:
            p = doc.add_paragraph()
            p.paragraph_format.first_line_indent = Pt(24)
            p.paragraph_format.line_spacing = 1.5
            p.add_run(text)
    doc.save(path)


def _docx_minimal(path, title, blocks):
    """python-docx 不可用时的兜底：标准库手写一份最小合法的 .docx。"""
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

    def para(text, bold=False, size=24, center=False, bullet=False, indent=False):
        pr = ""
        if center or indent or bullet:
            jc = '<w:jc w:val="center"/>' if center else ""
            ind = '<w:ind w:firstLineChars="200"/>' if indent else ""
            ind = '<w:ind w:left="420" w:hanging="210"/>' if bullet else ind
            pr = "<w:pPr>%s%s%s</w:pPr>" % (jc, ind,
                                            '<w:spacing w:after="120"/>' if (center or bold) else "")
        rpr = ('<w:rPr>%s<w:sz w:val="%d"/><w:szCs w:val="%d"/></w:rPr>'
               % ("<w:b/>" if bold else "", size, size))
        return "<w:p>%s<w:r>%s<w:t>%s</w:t></w:r></w:p>" % (pr, rpr, _xml_escape(text))

    parts = []
    if title:
        parts.append(para(title, bold=True, size=36, center=True))
    for kind, text in blocks:
        if kind == "h":
            parts.append(para(text, bold=True, size=28))
        elif kind == "b":
            parts.append(para("• " + text, bullet=True))
        else:
            parts.append(para(text, indent=True))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document %s><w:body>%s'
                '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                '<w:pgMar w:top="1440" w:right="1800" w:bottom="1440" w:left="1800"/></w:sectPr>'
                '</w:body></w:document>' % (W, "".join(parts)))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/word/document.xml" ContentType='
                   '"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                   "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type='
                   '"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                   'Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", document)


def _docx_append_python_docx(path, title, blocks):
    """往已有 .docx 尾部追加段落（长文档分节写时用），不动原有内容。"""
    from docx import Document
    from docx.shared import Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn

    doc = Document(path)
    if title:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(title)
        r.bold = True
        r.font.size = Pt(16)
    for kind, text in blocks:
        if kind == "h":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(10)
            r = p.add_run(text)
            r.bold = True
            r.font.size = Pt(14)
            r.font.name = "黑体"
            r.element.rPr.rFonts.set(qn("w:eastAsia"), "黑体")
        elif kind == "b":
            doc.add_paragraph(text, style="List Bullet")
        else:
            p = doc.add_paragraph()
            p.paragraph_format.first_line_indent = Pt(24)
            p.paragraph_format.line_spacing = 1.5
            p.add_run(text)
    doc.save(path)


def _docx_minimal_append(path, title, blocks):
    """内置引擎的追加：直接在 word/document.xml 的 sectPr 之前插段落再重打包。"""
    with zipfile.ZipFile(path) as z:
        items = [(n, z.read(n)) for n in z.namelist()]
        doc_xml = z.read("word/document.xml").decode("utf-8")

    def para(text, bold=False, size=24, center=False, bullet=False, indent=False):
        pr = ""
        if center or indent or bullet:
            jc = '<w:jc w:val="center"/>' if center else ""
            ind = '<w:ind w:firstLineChars="200"/>' if indent else ""
            ind = '<w:ind w:left="420" w:hanging="210"/>' if bullet else ind
            pr = "<w:pPr>%s%s%s</w:pPr>" % (jc, ind,
                                            '<w:spacing w:after="120"/>' if (center or bold) else "")
        rpr = ('<w:rPr>%s<w:sz w:val="%d"/><w:szCs w:val="%d"/></w:rPr>'
               % ("<w:b/>" if bold else "", size, size))
        return "<w:p>%s<w:r>%s<w:t>%s</w:t></w:r></w:p>" % (pr, rpr, _xml_escape(text))

    parts = []
    if title:
        parts.append(para(title, bold=True, size=32, center=True))
    for kind, text in blocks:
        if kind == "h":
            parts.append(para(text, bold=True, size=28))
        elif kind == "b":
            parts.append(para("• " + text, bullet=True))
        else:
            parts.append(para(text, indent=True))
    marker = "<w:sectPr"
    if marker in doc_xml:
        head, tail = doc_xml.split(marker, 1)
        doc_xml = head + "".join(parts) + marker + tail
    else:
        doc_xml = doc_xml.replace("</w:body>", "".join(parts) + "</w:body>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, data in items:
            if n == "word/document.xml":
                z.writestr(n, doc_xml.encode("utf-8"))
            else:
                z.writestr(n, data)


def _write_docx_impl(args, base_dir, append):
    p = _resolve(base_dir, args.get("path", ""))
    if not p or p.endswith("\\") or p.endswith("/"):
        return "错误：缺少 path（要生成 .docx 文件的完整路径）"
    if not p.lower().endswith(".docx"):
        p += ".docx"
    title, blocks = _docx_collect(args)
    if append and not os.path.exists(p):
        append = False          # 目标还不存在，直接新建，别报错打断模型
    if not blocks and not title and not append:
        return ("错误：缺少内容。请提供 title + paras（简单文档）或 sections（分章文档），"
                "也可以只给 content 纯文本。")
    try:
        os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
        backup = ""
        if os.path.exists(p) and not append:
            bak = p + ".dbak"
            try:
                shutil.copy2(p, bak)
                backup = "（原文件已备份为 %s）" % os.path.basename(bak)
            except Exception:
                pass
        engine = "python-docx"
        if append:
            try:
                _docx_append_python_docx(p, title, blocks)
            except ImportError:
                _docx_minimal_append(p, title, blocks)
                engine = "内置引擎"
        else:
            try:
                _docx_python_docx(p, title, blocks)
            except ImportError:
                _docx_minimal(p, title, blocks)
                engine = "内置引擎"
        # 验证确实是合法的 docx 包
        with zipfile.ZipFile(p) as z:
            if z.testzip() is not None or "word/document.xml" not in z.namelist():
                raise RuntimeError("生成的文件不是有效的 docx 结构")
        n_h = sum(1 for k, _ in blocks if k == "h")
        n_b = sum(1 for k, _ in blocks if k == "b")
        n_p = len(blocks) - n_h - n_b
        verb = "已追加到 Word 文档" if append else "已生成 Word 文档"
        return ("%s %s（现 %d 字节；本次标题 %d 个、段落 %d 段、要点 %d 条；引擎 %s）%s"
                % (verb, p, os.path.getsize(p), n_h, n_p, n_b, engine, backup))
    except Exception as e:
        return "生成 Word 文档失败：%s" % e


def write_docx(args, base_dir=None):
    """新建 Word 文档。参数语义对齐历史 tool_write_docx。"""
    args = dict(args or {})
    args["append"] = False
    return _write_docx_impl(args, base_dir, append=False)


def append_docx(args, base_dir=None):
    """往已有 Word 文档尾部追加（分节续写）；目标不存在时自动新建。"""
    args = dict(args or {})
    args["append"] = True
    return _write_docx_impl(args, base_dir, append=True)


# ================================================================ PowerPoint 辅助
def _json_load(text):
    """模型有时把数组/对象塞成字符串，尽量救回来。"""
    if isinstance(text, (dict, list)):
        return text
    s = str(text or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        pass
    # 去掉 ```json 围栏
    s2 = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s2 = re.sub(r"\s*```$", "", s2)
    try:
        return json.loads(s2)
    except Exception:
        return None


def _norm_slides(raw, title="", subtitle=""):
    """把 slides 洗成 [{title, subtitle, bullets, paras, image, notes, duration, layout}]。

    兼容三种模型常见写法：
    1) 标准数组：[{"title":"...","bullets":[...]}]
    2) JSON 字符串："[{...}]"
    3) 简写字符串："标题|要点1;要点2" / "标题：要点1、要点2"
    """
    raw = _json_load(raw)
    if isinstance(raw, list):
        # 模型可能把整个数组再塞进一个字符串：["[{...}]"]
        if len(raw) == 1 and isinstance(raw[0], str):
            parsed = _json_load(raw[0])
            if isinstance(parsed, (list, dict)):
                raw = parsed
        else:
            fixed = []
            for it in raw:
                if isinstance(it, str) and it.strip().startswith(("{", "[")):
                    parsed = _json_load(it)
                    if isinstance(parsed, dict):
                        fixed.append(parsed)
                        continue
                    if isinstance(parsed, list):
                        fixed.extend(parsed)
                        continue
                fixed.append(it)
            raw = fixed
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        raw = []
    out = []
    for item in raw:
        if isinstance(item, str):
            line = item.strip()
            if not line:
                continue
            sep = "|" if "|" in line else ("：" if "：" in line else ":")
            if sep in line:
                t, body = line.split(sep, 1)
            else:
                t, body = line, ""
            bullets = [x.strip(" -·•\t") for x in re.split(r"[;；、\n]", body)
                       if x.strip(" -·•\t")]
            item = {"title": t.strip(), "bullets": bullets}
        if not isinstance(item, dict):
            continue
        bullets = item.get("bullets") or item.get("points") or item.get("items") or []
        if isinstance(bullets, str):
            bullets = [x.strip() for x in re.split(r"[;；\n]", bullets) if x.strip()]
        paras = item.get("paras") or item.get("paragraphs") or []
        if isinstance(paras, str):
            paras = [x.strip() for x in re.split(r"\n+", paras) if x.strip()]
        bullets = [str(x).strip() for x in bullets if str(x).strip()][:8]
        paras = [str(x).strip() for x in paras if str(x).strip()][:5]
        layout = str(item.get("layout") or item.get("kind") or "").strip().lower()
        out.append({
            "title": str(item.get("title") or item.get("heading") or "").strip(),
            "subtitle": str(item.get("subtitle") or "").strip(),
            "bullets": bullets,
            "paras": paras,
            "image": str(item.get("image") or item.get("img") or "").strip(),
            "notes": str(item.get("notes") or "").strip(),
            "duration": item.get("duration"),
            "layout": layout,
        })
    if not out and (title or subtitle):
        out = [{"title": title, "subtitle": subtitle, "bullets": [], "paras": [],
                "image": "", "notes": "", "duration": None, "layout": "content"}]
    return out


def write_pptx(args, base_dir=None):
    """生成一份有设计感的 .pptx；返回给模型看的文字结果。行为对齐 media_tools.write_pptx。"""
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
        from pptx.dml.color import RGBColor
        from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.oxml.ns import qn
    except Exception as e:
        return "生成 PPT 失败：缺少 python-pptx（%s）。请先安装 python-pptx。" % e

    args = args or {}
    path = _resolve(base_dir, args.get("path"), "DeepBuddy_演示.pptx")
    if not path.lower().endswith(".pptx"):
        path = os.path.splitext(path)[0] + ".pptx"
    _ensure_parent(path)

    title = str(args.get("title") or "").strip() or "未命名演示"
    subtitle = str(args.get("subtitle") or "").strip()
    theme = str(args.get("theme") or "light").strip().lower()
    aspect = str(args.get("aspect") or "16:9").strip()
    slides = _norm_slides(args.get("slides"), title, subtitle)
    if not slides:
        slides = [{"title": title, "subtitle": subtitle, "bullets": [],
                   "paras": ["（这里还没有内容，请在 slides 里补充每一页的标题和要点。）"],
                   "image": "", "notes": "", "duration": None, "layout": "content"}]

    # 调色板
    if theme == "dark":
        BG, CARD, INK, MUTED = "111318", "1B1E25", "F3F4F6", "9AA3B2"
        ACCENT, ACCENT2 = "6EA8FF", "E8B44D"
        COVER_BG, COVER_INK, COVER_MUTED = "0C0E12", "F7F8FA", "AAB2C0"
    else:
        BG, CARD, INK, MUTED = "F7F6F3", "FFFFFF", "16181B", "6B7280"
        ACCENT, ACCENT2 = "1F7A6B", "D9A441"
        COVER_BG, COVER_INK, COVER_MUTED = "121417", "F7F8FA", "AAB2C0"

    def rgb(hexs):
        return RGBColor(int(hexs[0:2], 16), int(hexs[2:4], 16), int(hexs[4:6], 16))

    prs = Presentation()
    if aspect.replace(" ", "") in ("4:3", "4x3"):
        prs.slide_width, prs.slide_height = Inches(10), Inches(7.5)
    else:
        prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    SW, SH = prs.slide_width, prs.slide_height
    prs.core_properties.title = title
    prs.core_properties.author = "DeepBuddy"
    prs.core_properties.subject = "DeepBuddy 本地生成"
    prs.core_properties.comments = "由 DeepBuddy 使用 python-pptx 生成"

    def new_slide(bg):
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.background.fill.solid()
        s.background.fill.fore_color.rgb = rgb(bg)
        return s

    def rect(s, x, y, w, h, fill, line=None, shape=MSO_SHAPE.RECTANGLE):
        sh = s.shapes.add_shape(shape, Inches(x), Inches(y), Inches(w), Inches(h))
        sh.fill.solid()
        sh.fill.fore_color.rgb = rgb(fill)
        if line:
            sh.line.color.rgb = rgb(line)
        else:
            sh.line.fill.background()
        return sh

    def set_run_font(run, size, color, bold=False, italic=False, font="Microsoft YaHei"):
        run.font.name = font
        run.font.size = Pt(size)
        run.font.bold = bool(bold)
        run.font.italic = bool(italic)
        run.font.color.rgb = rgb(color)
        try:
            rPr = run._r.get_or_add_rPr()
            rPr.set("lang", "zh-CN")
            ea = rPr.find(qn("a:ea"))
            if ea is None:
                ea = rPr.makeelement(qn("a:ea"), {})
                rPr.append(ea)
            ea.set("typeface", font)
        except Exception:
            pass

    def text(s, val, x, y, w, h, size=18, color=None, bold=False,
             align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, spacing=1.15):
        box = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = box.text_frame
        tf.word_wrap = True
        tf.margin_left = 0
        tf.margin_right = 0
        tf.margin_top = 0
        tf.margin_bottom = 0
        tf.vertical_anchor = anchor
        lines = str(val or "").split("\n")
        for i, line in enumerate(lines):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.alignment = align
            p.line_spacing = spacing
            r = p.add_run()
            r.text = line
            set_run_font(r, size, color or INK, bold)
        return box

    def fit_image(s, img, x, y, w, h, radius=False):
        try:
            from PIL import Image
            p = _resolve(base_dir, img)
            if not os.path.isfile(p):
                return False
            im = Image.open(p)
            iw, ih = im.size
            ratio = min(w / float(iw), h / float(ih))
            dw, dh = iw * ratio, ih * ratio
            s.shapes.add_picture(p, Inches(x + (w - dw) / 2), Inches(y + (h - dh) / 2),
                                 Inches(dw), Inches(dh))
            return True
        except Exception:
            return False

    # 封面
    has_cover = bool(slides and slides[0].get("layout") in ("cover", "title", "封面"))
    total = len(slides) + (0 if has_cover else 1)
    if not has_cover:
        s = new_slide(COVER_BG)
        rect(s, 0.0, 0.0, 0.18, 7.5, ACCENT)
        # 右侧大色块，压住空
        rect(s, 10.55, 0.0, 2.78, 7.5, "0F1217")
        rect(s, 10.55, 0.0, 0.05, 7.5, ACCENT2)
        text(s, "DEEP BUDDY  /  WORKBENCH", 0.85, 0.75, 7.2, 0.35, 10, COVER_MUTED, True)
        text(s, title, 0.85, 1.85, 9.2, 2.2, 42, COVER_INK, True, spacing=1.08)
        if subtitle:
            text(s, subtitle, 0.9, 4.18, 8.5, 0.9, 17, COVER_MUTED, False, spacing=1.25)
        rect(s, 0.9, 5.15, 2.2, 0.045, ACCENT2)
        text(s, "本地生成 · %s" % time.strftime("%Y.%m.%d"), 0.9, 5.42, 5.0, 0.4, 10.5, COVER_MUTED)
        text(s, "AI WORKBENCH", 10.9, 6.35, 2.1, 0.45, 11, ACCENT2, True, align=PP_ALIGN.RIGHT)

    # 内容页
    page_no = 1 if has_cover else 2
    for item in slides:
        kind = item.get("layout") or "content"
        if kind in ("cover", "title", "封面"):
            s = new_slide(COVER_BG)
            rect(s, 0.0, 0.0, 0.18, 7.5, ACCENT)
            text(s, item.get("title") or title, 0.9, 2.0, 10.8, 1.6, 40, COVER_INK, True, spacing=1.1)
            if item.get("subtitle"):
                text(s, item["subtitle"], 0.92, 3.75, 9.2, 0.9, 16, COVER_MUTED)
            continue

        if kind in ("section", "divider", "章节"):
            s = new_slide(COVER_BG)
            num = "%02d" % max(1, len([x for x in slides[:slides.index(item) + 1]
                                       if (x.get("layout") or "") in ("section", "divider")]))
            text(s, num, 0.85, 1.55, 3.2, 2.0, 80, ACCENT2, True)
            text(s, item.get("title") or "章节", 3.9, 2.25, 8.6, 1.2, 34, COVER_INK, True)
            if item.get("subtitle"):
                text(s, item["subtitle"], 3.95, 3.55, 8.2, 0.8, 15, COVER_MUTED)
            rect(s, 3.95, 3.42, 1.9, 0.04, ACCENT)
            continue

        s = new_slide(BG)
        rect(s, 0.0, 0.0, 13.333, 0.09, ACCENT)
        text(s, item.get("title") or title, 0.78, 0.62, 11.8, 0.8, 28, INK, True)
        if item.get("subtitle"):
            text(s, item["subtitle"], 0.82, 1.32, 11.2, 0.5, 12.5, MUTED)
        rect(s, 0.82, 1.92, 0.62, 0.045, ACCENT2)

        has_img = bool(item.get("image"))
        content_x, content_w = 0.82, (6.3 if has_img else 11.7)
        content_y = 2.25
        bullets = item.get("bullets") or []
        paras = item.get("paras") or []
        # 卡片底
        if bullets or paras:
            rect(s, 0.68, 2.12, content_w + 0.3,
                 min(4.65, 0.9 + len(bullets) * 0.78 + len(paras) * 0.62),
                 CARD, "E5E7EB" if theme != "dark" else "2A2F38",
                 MSO_SHAPE.ROUNDED_RECTANGLE)

        y = content_y
        if paras:
            for para in paras[:4]:
                text(s, para, content_x, y, content_w - 0.25, 0.62, 14.5, INK, False,
                     spacing=1.35)
                y += 0.62
            if bullets:
                y += 0.1
        if bullets:
            n = len(bullets)
            size = 16.5 if n <= 4 else (14.5 if n <= 6 else 13)
            row_h = 0.72 if n <= 4 else (0.62 if n <= 6 else 0.55)
            for b in bullets:
                rect(s, content_x, y + 0.11, 0.09, 0.09, ACCENT, ACCENT, MSO_SHAPE.OVAL)
                text(s, b, content_x + 0.25, y, content_w - 0.35, row_h, size, INK,
                     False, spacing=1.18)
                y += row_h
        if not bullets and not paras:
            text(s, "（这一页还没有正文，可在 slides 里补充 bullets 或 paras。）",
                 content_x, content_y + 0.2, content_w, 0.6, 13, MUTED)

        if has_img:
            img_x = 7.45 if not bullets and not paras else 7.45
            img_w = 5.1
            img_h = 4.6
            if not fit_image(s, item["image"], img_x, 1.95, img_w, img_h):
                rect(s, img_x, 1.95, img_w, img_h, CARD, "E5E7EB",
                     MSO_SHAPE.ROUNDED_RECTANGLE)
                text(s, "图片未找到\n%s" % item["image"], img_x + 0.25, 3.75,
                     img_w - 0.5, 1.0, 10, MUTED, align=PP_ALIGN.CENTER)

        # 页脚
        rect(s, 0.82, 6.92, 11.7, 0.012, "E5E7EB" if theme != "dark" else "2A2F38")
        text(s, "DeepBuddy  ·  本地 AI 工作台", 0.82, 7.03, 5.0, 0.28, 8.5, MUTED)
        text(s, "%02d / %02d" % (page_no, total), 11.3, 7.03, 1.25, 0.28, 8.5, MUTED,
             align=PP_ALIGN.RIGHT)
        if item.get("notes"):
            s.notes_slide.notes_text_frame.text = item["notes"]
        page_no += 1

    try:
        prs.save(path)
    except Exception as e:
        return "生成 PPT 失败：%s" % e
    if not os.path.isfile(path):
        return "生成 PPT 失败：文件没有落盘 → %s" % path
    return ("已生成 PPT：%s\n共 %d 页，大小 %s。\n封面：%s"
            % (path, len(prs.slides), _fmt_size(os.path.getsize(path)), title))


# ================================================================ Excel 生成
def _cell_text(v):
    """把单元格值规整成 xlsxwriter 可写的类型。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = v.strip()
        # 纯数字字符串尽量转成数值，便于表格排序/计算
        try:
            if re.fullmatch(r"-?\d+", s):
                return int(s)
            if re.fullmatch(r"-?\d*\.\d+", s):
                return float(s)
        except ValueError:
            pass
        return s
    return str(v)


def _normalize_sheets(args):
    """规整成 [{"name","headers":[...],"rows":[[...]],"widths":[...]}]。

    兼容单表简写：{"path","headers","rows"}；也接受 sheets 为 JSON 字符串。
    """
    sheets_raw = args.get("sheets")
    if sheets_raw is None:
        # 单表简写
        if "headers" in args or "rows" in args:
            sheets_raw = [{
                "name": str(args.get("sheet_name") or args.get("name") or "Sheet1"),
                "headers": args.get("headers") or [],
                "rows": args.get("rows") or [],
                "widths": args.get("widths") or [],
            }]
        else:
            sheets_raw = []
    if isinstance(sheets_raw, str):
        sheets_raw = _json_load(sheets_raw)
    if isinstance(sheets_raw, dict):
        sheets_raw = [sheets_raw]
    if not isinstance(sheets_raw, list):
        return []

    out = []
    for i, s in enumerate(sheets_raw):
        if not isinstance(s, dict):
            continue
        headers = [_as_text(h) for h in (s.get("headers") or [])]
        rows = []
        for row in (s.get("rows") or []):
            if isinstance(row, dict):
                row = [row.get(k) for k in headers]
            if isinstance(row, (list, tuple)):
                rows.append([_cell_text(c) for c in row])
            elif row is None:
                rows.append([])
            else:
                rows.append([_cell_text(row)])
        widths = s.get("widths") or []
        out.append({
            "name": str(s.get("name") or s.get("sheet_name") or ("Sheet%d" % (i + 1))),
            "headers": headers,
            "rows": rows,
            "widths": [float(w) for w in widths if isinstance(w, (int, float))],
        })
    return out


def write_xlsx(args, base_dir=None):
    """生成 Excel（.xlsx）。返回中文摘要；失败返回可操作的中文报错。"""
    args = args or {}
    path = _resolve(base_dir, args.get("path", ""))
    if not path:
        return "错误：缺少 path（要生成 .xlsx 文件的完整路径）"
    if not path.lower().endswith(".xlsx"):
        path += ".xlsx"
    sheets = _normalize_sheets(args)
    if not sheets:
        return "错误：缺少内容。请提供 sheets（多表）或 headers + rows（单表简写）。"
    try:
        from xlsxwriter import Workbook
    except Exception as e:
        return "生成 Excel 失败：缺少 xlsxwriter（%s）。" % e
    try:
        _ensure_parent(path)
        wb = Workbook(path, {"nan_inf_to_errors": True})
        total_rows = 0
        for s in sheets:
            ws = wb.add_worksheet(s["name"][:31] or "Sheet1")
            header_fmt = wb.add_format({"bold": True, "border": 1, "bg_color": "#F2F2F2"})
            col_count = len(s["headers"])
            for r in s["rows"]:
                col_count = max(col_count, len(r))
            if s["headers"]:
                for c, h in enumerate(s["headers"]):
                    ws.write(0, c, h, header_fmt)
            for r, row in enumerate(s["rows"]):
                for c, val in enumerate(row):
                    ws.write(r + (1 if s["headers"] else 0), c, val)
                total_rows += 1
            for c in range(col_count):
                width = 12
                if c < len(s["widths"]):
                    width = s["widths"][c]
                ws.set_column(c, c, width)
        wb.close()
        size = os.path.getsize(path)
        names = "、".join(s["name"] for s in sheets)
        return ("已生成 Excel：%s\n共 %d 个工作表（%s），合计 %d 行数据，大小 %s。"
                % (path, len(sheets), names, total_rows, _fmt_size(size)))
    except Exception as e:
        return "生成 Excel 失败：%s" % e


# ================================================================ 读取（标准库）
def _read_zip_text(path):
    if not os.path.isfile(path):
        return None, "文件不存在：%s" % path
    try:
        return zipfile.ZipFile(path), None
    except zipfile.BadZipFile:
        return None, "文件不是有效的 Office 压缩包（%s），可能已损坏或格式不对。" % path


def _strip_ns(tag):
    return tag.split("}", 1)[-1] if "}" in tag else tag


def read_docx(path):
    """读取 .docx 段落文本。返回 {"ok": True, "paragraphs": [...], "text": "..."}。"""
    import xml.etree.ElementTree as ET
    zf, err = _read_zip_text(path)
    if err:
        return {"ok": False, "error": err}
    try:
        with zf:
            if "word/document.xml" not in zf.namelist():
                return {"ok": False, "error": "该 docx 缺少 word/document.xml，不是有效的 Word 文档。"}
            root = ET.fromstring(zf.read("word/document.xml"))
        paragraphs = []
        for p in root.iter():
            if _strip_ns(p.tag) != "p":
                continue
            texts = [t.text or "" for t in p.iter() if _strip_ns(t.tag) == "t"]
            line = "".join(texts).strip()
            if line:
                paragraphs.append(line)
        return {"ok": True, "paragraphs": paragraphs, "text": "\n".join(paragraphs)}
    except Exception as e:
        return {"ok": False, "error": "读取 Word 文档失败：%s" % e}


def read_pptx(path):
    """读取 .pptx 各页文本。返回 {"ok": True, "slides": [{"index", "texts": [...]}]}。"""
    import xml.etree.ElementTree as ET
    zf, err = _read_zip_text(path)
    if err:
        return {"ok": False, "error": err}
    try:
        with zf:
            names = [n for n in zf.namelist()
                     if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
            names.sort(key=lambda n: int(re.search(r"\d+", n).group()))
            if not names:
                return {"ok": False, "error": "该 pptx 缺少幻灯片页（ppt/slides/），不是有效的 PPT 文档。"}
            slides = []
            for idx, name in enumerate(names, start=1):
                root = ET.fromstring(zf.read(name))
                texts = [t.text or "" for t in root.iter() if _strip_ns(t.tag) == "t"]
                texts = [x.strip() for x in texts if x.strip()]
                slides.append({"index": idx, "texts": texts})
        return {"ok": True, "slides": slides}
    except Exception as e:
        return {"ok": False, "error": "读取 PPT 失败：%s" % e}


def read_xlsx(path):
    """读取 .xlsx 各表单元格文本。返回 {"ok": True, "sheets": [{"name", "rows": [[...]]}]}。"""
    import xml.etree.ElementTree as ET
    zf, err = _read_zip_text(path)
    if err:
        return {"ok": False, "error": err}
    NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    try:
        with zf:
            names = set(zf.namelist())
            if "xl/workbook.xml" not in names:
                return {"ok": False, "error": "该 xlsx 缺少 xl/workbook.xml，不是有效的 Excel 文档。"}

            # 共享字符串
            shared = []
            if "xl/sharedStrings.xml" in names:
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.iter(NS + "si"):
                    shared.append("".join(t.text or "" for t in si.iter(NS + "t")))

            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            # rId -> sheet 目标
            rel_targets = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                for rel in rel_root:
                    rel_targets[rel.get("Id")] = rel.get("Target")

            def col_index(ref):
                m = re.match(r"([A-Z]+)", ref)
                col = 0
                if m:
                    for ch in m.group(1):
                        col = col * 26 + (ord(ch) - ord("A") + 1)
                return col - 1

            sheets = []
            for sheet in wb_root.iter(NS + "sheet"):
                sname = sheet.get("name") or "Sheet1"
                rid = sheet.get(RNS + "id")
                target = rel_targets.get(rid, "")
                if not target:
                    continue
                if not target.startswith("xl/"):
                    target = "xl/" + target.lstrip("/")
                if target not in names:
                    continue
                ws_root = ET.fromstring(zf.read(target))
                rows = []
                for row in ws_root.iter(NS + "row"):
                    cells = {}
                    max_col = -1
                    for c in row.iter(NS + "c"):
                        ref = c.get("r") or ""
                        col = col_index(ref)
                        max_col = max(max_col, col)
                        t = c.get("t")
                        v = c.find(NS + "v")
                        if t == "s" and v is not None:
                            val = shared[int(v.text)] if v.text is not None else ""
                        elif t == "inlineStr":
                            val = "".join(x.text or "" for x in c.iter(NS + "t"))
                        elif v is not None:
                            val = v.text or ""
                        else:
                            val = ""
                        cells[col] = val
                    if max_col >= 0:
                        rows.append([cells.get(i, "") for i in range(max_col + 1)])
                sheets.append({"name": sname, "rows": rows})
        return {"ok": True, "sheets": sheets}
    except Exception as e:
        return {"ok": False, "error": "读取 Excel 失败：%s" % e}


# 模块级便利别名（保持与历史工具名一致）
tool_write_docx = write_docx
tool_append_docx = append_docx
tool_write_pptx = write_pptx
tool_write_xlsx = write_xlsx

if __name__ == "__main__":
    # 无参数自检测：列出公开 API，便于排障（不弹窗、不联网）
    print("office-docs 组件入口已加载；公开 API："
          "write_docx, append_docx, write_pptx, write_xlsx, "
          "read_docx, read_pptx, read_xlsx")
