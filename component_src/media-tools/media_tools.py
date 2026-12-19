# -*- coding: utf-8 -*-
"""
media_tools —— 本地办公/媒体工具（PPT、视频、配音、即梦 AI 视频）
====================================================================
这些工具不依赖 Qt/GUI，能被 DeepBuddy 的工具循环直接调用，也能单独跑测试。

设计取舍：
- PPT 用 python-pptx，版式按「深色封面 + 浅色内容页」做，避免只堆文本框；
- 视频用 Pillow 逐帧渲染 + imageio-ffmpeg 编码，不引入 moviepy 的额外依赖；
- 配音用 edge-tts（在线，失败会明确报错，不静默产出无声片）；
- AI 视频走本机已安装的 dreamina-canvas CLI（Seedance 2.5），生成前由
  DeepBuddy 的确认门拦一次，且给 CLI 传 --credit-ceiling，防止超支。
"""

# ---- 组件自举：把组件目录、vendor、runtime 插入 sys.path 最前（不依赖 venv site-packages）----
import sys as _sys
import os as _os
_HERE = _os.path.dirname(_os.path.abspath(__file__))
for _p in (_HERE, _os.path.join(_HERE, "vendor"), _os.path.join(_HERE, "runtime")):
    if _os.path.isdir(_p) and _p not in _sys.path:
        _sys.path.insert(0, _p)

import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid

# ---------------------------------------------------------------- 基础工具
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
FONT_CN = r"C:\Windows\Fonts\msyh.ttc"
FONT_CN_BOLD = r"C:\Windows\Fonts\msyhbd.ttc"
FONT_FALLBACK = r"C:\Windows\Fonts\simhei.ttf"


def _resolve(base_dir, path, default=""):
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


def _font(size, bold=False):
    from PIL import ImageFont
    for p in ((FONT_CN_BOLD if bold else FONT_CN), FONT_CN, FONT_FALLBACK):
        try:
            if p and os.path.isfile(p):
                return ImageFont.truetype(p, int(size))
        except Exception:
            continue
    return ImageFont.load_default()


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


# ================================================================ PPT
def write_pptx(args, base_dir=None):
    """生成一份有设计感的 .pptx；返回给模型看的文字结果。"""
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


# ================================================================ 视频
def _ffmpeg_exe():
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    for p in (r"E:\Applio\ffmpeg.exe", r"C:\ffmpeg\bin\ffmpeg.exe"):
        if os.path.isfile(p):
            return p
    p = shutil.which("ffmpeg")
    return p or ""


def _probe_duration(path):
    """用 ffmpeg -i 的 stderr 粗略取时长（不依赖 ffprobe）。"""
    try:
        exe = _ffmpeg_exe()
        if not exe:
            return 0.0
        r = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30,
                           creationflags=_NO_WINDOW)
        txt = (r.stderr or "") + (r.stdout or "")
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", txt)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def _grad(w, h, c1, c2):
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (w, h), c1)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        col = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3))
        d.line((0, y, w, y), fill=col)
    return img


def _wrap_text(draw, text, font, max_w):
    """按像素宽度断行；中文逐字断，英文尽量按词断（简化实现）。"""
    text = str(text or "").replace("\r", "")
    lines = []
    for raw in text.split("\n"):
        if not raw:
            lines.append("")
            continue
        line = ""
        for ch in raw:
            cand = line + ch
            try:
                w = draw.textlength(cand, font=font)
            except Exception:
                w = len(cand) * font.size * 0.55
            if w > max_w and line:
                lines.append(line.rstrip())
                line = ch
            else:
                line = cand
        if line:
            lines.append(line.rstrip())
    return lines


def _draw_text_block(draw, text, x, y, max_w, font, fill, line_h=None, max_lines=8):
    lines = _wrap_text(draw, text, font, max_w)[:max_lines]
    lh = line_h or int(font.size * 1.45)
    for line in lines:
        draw.text((x, y), line, font=font, fill=fill)
        y += lh
    return y


def _render_slide_pil(item, idx, total, width, height, theme, base_dir):
    """把一页内容画成 PIL.Image；视频和 PPT 共用同一套内容结构。"""
    from PIL import Image, ImageDraw, ImageOps

    if theme == "dark":
        BG1, BG2, INK, MUTED, CARD = (17, 19, 24), (25, 28, 35), (243, 244, 246), (154, 163, 178), (29, 33, 41)
        ACCENT, ACCENT2 = (110, 168, 255), (232, 180, 77)
    else:
        BG1, BG2, INK, MUTED, CARD = (247, 246, 243), (238, 236, 231), (22, 24, 27), (107, 114, 128), (255, 255, 255)
        ACCENT, ACCENT2 = (31, 122, 107), (217, 164, 65)

    img = _grad(width, height, BG1, BG2).convert("RGB")
    d = ImageDraw.Draw(img)
    # 背景装饰
    d.line((0, int(height * .12), width, int(height * .12)), fill=(*MUTED, 30), width=2)
    d.ellipse((width - 260, -120, width + 120, 260), fill=(*ACCENT, 16))
    d.ellipse((-140, height - 220, 220, height + 140), fill=(*ACCENT2, 14))

    # 顶部品牌
    f_brand = _font(max(14, int(height * .018)), True)
    d.text((int(width * .055), int(height * .045)), "DEEP BUDDY  /  VIDEO",
           font=f_brand, fill=MUTED)

    kind = (item.get("layout") or "content").lower()
    if kind in ("cover", "title", "封面"):
        # 深色封面覆盖
        img = _grad(width, height, (10, 12, 16), (22, 25, 31)).convert("RGB")
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, int(width * .012), height), fill=ACCENT)
        d.rectangle((int(width * .79), 0, width, height), fill=(15, 18, 23))
        d.rectangle((int(width * .79), 0, int(width * .796), height), fill=ACCENT2)
        f_small = _font(max(15, int(height * .022)), True)
        d.text((int(width * .06), int(height * .1)), "DEEP BUDDY  /  WORKBENCH",
               font=f_small, fill=(170, 178, 192))
        f_title = _font(max(48, int(height * (.075 if len(item.get("title") or "") < 14 else .060))), True)
        y = int(height * .22)
        y = _draw_text_block(d, item.get("title") or "未命名视频", int(width * .06), y,
                             int(width * .68), f_title, (247, 248, 250), max_lines=3)
        if item.get("subtitle"):
            f_sub = _font(max(20, int(height * .032)))
            y = _draw_text_block(d, item["subtitle"], int(width * .065), y + int(height * .045),
                                 int(width * .62), f_sub, (170, 178, 192), max_lines=3)
        d.rectangle((int(width * .065), int(height * .69), int(width * .22), int(height * .695)), fill=ACCENT2)
        d.text((int(width * .065), int(height * .725)), "本地生成 · DeepBuddy",
               font=_font(max(13, int(height * .018))), fill=(170, 178, 192))
        d.text((int(width * .81), int(height * .92)), "AI WORKBENCH",
               font=_font(max(13, int(height * .018)), True), fill=ACCENT2)
        return img

    # 内容页
    d.rectangle((0, 0, width, max(5, int(height * .008))), fill=ACCENT)
    title = item.get("title") or "第 %d 页" % (idx + 1)
    f_title = _font(max(30, int(height * (.055 if len(title) < 20 else .045))), True)
    ty = int(height * .12)
    ty = _draw_text_block(d, title, int(width * .055), ty, int(width * .88), f_title,
                          INK, max_lines=2)
    if item.get("subtitle"):
        f_sub = _font(max(16, int(height * .026)))
        ty = _draw_text_block(d, item["subtitle"], int(width * .058), ty + int(height * .015),
                              int(width * .82), f_sub, MUTED, max_lines=2)
    d.rectangle((int(width * .055), ty + int(height * .015),
                 int(width * .095), ty + int(height * .015) + max(3, int(height * .004))), fill=ACCENT2)

    bullets = item.get("bullets") or []
    paras = item.get("paras") or []
    has_img = bool(item.get("image"))
    left_x = int(width * .065)
    content_w = int(width * (.50 if has_img else .86))
    y = ty + int(height * .075)

    if paras:
        f_para = _font(max(18, int(height * .030)))
        for p in paras[:4]:
            y = _draw_text_block(d, p, left_x, y, content_w, f_para, INK, max_lines=3)
            y += int(height * .018)
        if bullets:
            y += int(height * .010)

    if bullets:
        n = len(bullets)
        fs = int(height * (.034 if n <= 4 else (.029 if n <= 6 else .025)))
        f_b = _font(max(18, fs))
        row_h = int(height * (.070 if n <= 4 else (.060 if n <= 6 else .052)))
        for b in bullets[:7]:
            if y > height - row_h - int(height * .10):
                break
            d.ellipse((left_x, y + int(row_h * .22), left_x + int(height * .008),
                       y + int(row_h * .22) + int(height * .008)), fill=ACCENT)
            y2 = _draw_text_block(d, b, left_x + int(width * .018), y,
                                  content_w - int(width * .025), f_b, INK,
                                  line_h=int(fs * 1.25), max_lines=2)
            y += max(row_h, y2 - y + int(height * .008))

    if has_img:
        p = _resolve(base_dir, item["image"])
        box = (int(width * .655), int(height * .18), int(width * .935), int(height * .82))
        bw, bh = box[2] - box[0], box[3] - box[1]
        try:
            im = Image.open(p).convert("RGB")
            im = ImageOps.exif_transpose(im)
            iw, ih = im.size
            ratio = min(bw / float(iw), bh / float(ih))
            dw, dh = int(iw * ratio), int(ih * ratio)
            im = im.resize((dw, dh), Image.LANCZOS)
            mask = Image.new("L", (dw, dh), 0)
            md = ImageDraw.Draw(mask)
            md.rounded_rectangle((0, 0, dw, dh), radius=int(min(dw, dh) * .035), fill=255)
            px = box[0] + (bw - dw) // 2
            py = box[1] + (bh - dh) // 2
            img.paste(im, (px, py), mask)
            d.rounded_rectangle((px, py, px + dw, py + dh),
                                radius=int(min(dw, dh) * .035), outline=(*MUTED, 90), width=2)
        except Exception:
            d.rounded_rectangle(box, radius=int(height * .025), fill=CARD)
            d.text((box[0] + int(bw * .08), box[1] + int(bh * .42)),
                   "图片未找到", font=_font(max(16, int(height * .026))), fill=MUTED)

    # 页脚
    d.line((int(width * .055), int(height * .925), int(width * .945), int(height * .925)),
           fill=(*MUTED, 55), width=2)
    d.text((int(width * .055), int(height * .945)), "DeepBuddy · 本地 AI 工作台",
           font=_font(max(12, int(height * .017))), fill=MUTED)
    d.text((int(width * .89), int(height * .945)), "%02d / %02d" % (idx + 1, total),
           font=_font(max(12, int(height * .017))), fill=MUTED)
    return img


def make_video(args, base_dir=None):
    """把文字卡片/图片合成 MP4；可选 BGM 和 edge-tts 配音。"""
    args = args or {}
    base_dir = base_dir or os.getcwd()
    out = _resolve(base_dir, args.get("output") or args.get("path"),
                   "DeepBuddy_视频_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
    if not out.lower().endswith(".mp4"):
        out = os.path.splitext(out)[0] + ".mp4"
    _ensure_parent(out)

    try:
        width = int(args.get("width") or 1920)
        height = int(args.get("height") or 1080)
        fps = int(args.get("fps") or 30)
    except Exception:
        return "生成视频失败：width/height/fps 必须是整数。"
    width = max(320, min(width, 3840)) // 2 * 2
    height = max(240, min(height, 2160)) // 2 * 2
    fps = max(12, min(fps, 60))
    theme = str(args.get("theme") or "light").strip().lower()

    slides = _norm_slides(args.get("slides"), str(args.get("title") or ""),
                          str(args.get("subtitle") or ""))
    if not slides:
        text = str(args.get("text") or "").strip()
        if not text:
            return "生成视频失败：slides 为空，也没有 text。"
        slides = [{"title": "DeepBuddy", "subtitle": "", "bullets": [],
                   "paras": [text], "image": "", "duration": None, "layout": "cover"}]
    if len(slides) > 30:
        return "生成视频失败：单次最多 30 页（slides=%d）。" % len(slides)

    default_dur = args.get("duration") or 3.5
    try:
        default_dur = float(default_dur)
    except Exception:
        default_dur = 3.5
    default_dur = max(1.0, min(default_dur, 30.0))

    durs = []
    for s in slides:
        try:
            d = float(s.get("duration") if s.get("duration") is not None else default_dur)
        except Exception:
            d = default_dur
        durs.append(max(1.0, min(d, 30.0)))

    try:
        trans = float(args.get("transition") if args.get("transition") is not None else 0.4)
    except Exception:
        trans = 0.4
    trans = max(0.0, min(trans, 1.2))
    if len(slides) == 1:
        trans = 0.0

    tmp = tempfile.mkdtemp(prefix="deepbuddy_video_", dir=base_dir)
    frames = []
    try:
        for i, s in enumerate(slides):
            im = _render_slide_pil(s, i, len(slides), width, height, theme, base_dir)
            fp = os.path.join(tmp, "frame_%03d.png" % i)
            im.save(fp, "PNG")
            frames.append(fp)

        # 先处理音频（有配音就生成临时 mp3）
        audio_inputs = []
        bgm = args.get("audio") or args.get("bgm")
        if bgm:
            bp = _resolve(base_dir, bgm)
            if not os.path.isfile(bp):
                raise RuntimeError("BGM 文件不存在：%s" % bp)
            audio_inputs.append(("bgm", bp))
        voice_text = str(args.get("voiceover") or "").strip()
        if voice_text:
            vp = os.path.join(tmp, "voice.mp3")
            try:
                _tts_save(voice_text, vp, str(args.get("voice") or "zh-CN-XiaoxiaoNeural"),
                          str(args.get("rate") or "+0%"))
                audio_inputs.append(("voice", vp))
            except Exception as e:
                raise RuntimeError("配音生成失败：%s" % e)

        ff = _ffmpeg_exe()
        if not ff:
            raise RuntimeError("找不到 ffmpeg（可安装 imageio-ffmpeg，或把 ffmpeg.exe 放进 PATH）")

        cmd = [ff, "-hide_banner", "-y"]
        for i, fp in enumerate(frames):
            cmd += ["-loop", "1", "-framerate", str(fps), "-t", "%.3f" % durs[i], "-i", fp]
        for _, ap in audio_inputs:
            cmd += ["-i", ap]

        n = len(frames)
        filters = []
        for i in range(n):
            filters.append(
                "[%d:v]scale=%d:%d:force_original_aspect_ratio=decrease,"
                "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=%d,format=yuv420p,"
                "settb=AVTB,setpts=PTS-STARTPTS[v%d]"
                % (i, width, height, width, height, fps, i))
        if n == 1:
            filters.append("[v0]null[vout]")
        else:
            cur = "v0"
            offset = 0.0
            for i in range(1, n):
                offset += durs[i - 1] - trans
                lab = "vx%d" % i
                filters.append("[%s][v%d]xfade=transition=fade:duration=%.3f:offset=%.3f[%s]"
                               % (cur, i, trans, max(0.0, offset), lab))
                cur = lab
            filters.append("[%s]null[vout]" % cur)

        total = max(0.5, sum(durs) - trans * (n - 1))
        if audio_inputs:
            ai = n
            if len(audio_inputs) == 1:
                filters.append("[%d:a]anull[aout]" % ai)
            else:
                # 第一个当 BGM 降到 0.75，第二个当人声保持 1.0
                filters.append("[%d:a]volume=0.75[bgm]" % ai)
                filters.append("[%d:a]volume=1.0[vo]" % (ai + 1))
                filters.append("[bgm][vo]amix=inputs=2:duration=longest:dropout_transition=2[aout]")

        cmd += ["-filter_complex", ";".join(filters), "-map", "[vout]"]
        if audio_inputs:
            cmd += ["-map", "[aout]"]
        cmd += ["-t", "%.3f" % total, "-r", str(fps),
                "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
        if audio_inputs:
            cmd += ["-c:a", "aac", "-b:a", "160k"]
        cmd += [out]

        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=900, creationflags=_NO_WINDOW)
        if r.returncode != 0 or not os.path.isfile(out):
            tail = ((r.stderr or "") + (r.stdout or ""))[-1200:]
            raise RuntimeError("ffmpeg 编码失败（exit %s）：%s" % (r.returncode, tail))

        size = os.path.getsize(out)
        return ("已生成视频：%s\n%d 页 / %.1f 秒 / %dx%d / %dfps / %s\n%s"
                % (out, n, total, width, height, fps, _fmt_size(size),
                   ("含 BGM 与配音" if len(audio_inputs) > 1 else
                    ("含 BGM" if audio_inputs else "无音轨"))))
    except Exception as e:
        return "生成视频失败：%s" % e
    finally:
        # 失败时保留帧目录方便排查；成功则清掉
        if os.path.isfile(out):
            shutil.rmtree(tmp, ignore_errors=True)


# ================================================================ 配音
def _tts_save(text, path, voice="zh-CN-XiaoxiaoNeural", rate="+0%"):
    import edge_tts
    _ensure_parent(path)

    async def _run():
        com = edge_tts.Communicate(str(text), str(voice), rate=str(rate))
        await com.save(path)

    asyncio.run(_run())
    if not os.path.isfile(path) or os.path.getsize(path) < 200:
        raise RuntimeError("edge-tts 没有产出有效音频")


def text_to_speech(args, base_dir=None):
    args = args or {}
    text = str(args.get("text") or "").strip()
    if not text:
        return "配音失败：text 为空。"
    if len(text) > 8000:
        return "配音失败：单次最多 8000 字（当前 %d）。" % len(text)
    out = _resolve(base_dir, args.get("output") or args.get("path"),
                   "DeepBuddy_配音_%s.mp3" % time.strftime("%Y%m%d_%H%M%S"))
    ext = os.path.splitext(out)[1].lower()
    if ext not in (".mp3", ".wav", ".m4a"):
        out += ".mp3"
        ext = ".mp3"
    _ensure_parent(out)
    voice = str(args.get("voice") or "zh-CN-XiaoxiaoNeural")
    rate = str(args.get("rate") or "+0%")
    try:
        tmp = out
        if ext != ".mp3":
            tmp = os.path.join(tempfile.gettempdir(), "db_tts_%s.mp3" % uuid.uuid4().hex)
        _tts_save(text, tmp, voice, rate)
        if ext != ".mp3":
            ff = _ffmpeg_exe()
            if not ff:
                return "配音失败：要输出 %s 需要 ffmpeg。" % ext
            r = subprocess.run([ff, "-hide_banner", "-y", "-i", tmp, "-ar", "44100",
                                "-ac", "1", out], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=120,
                               creationflags=_NO_WINDOW)
            try:
                os.remove(tmp)
            except Exception:
                pass
            if r.returncode != 0 or not os.path.isfile(out):
                return "配音转码失败：%s" % ((r.stderr or "")[-600:])
    except Exception as e:
        return "配音失败：%s" % e
    return ("已生成配音：%s\n音色：%s / 时长约 %.1f 秒 / %s"
            % (out, voice, _probe_duration(out), _fmt_size(os.path.getsize(out))))


# ================================================================ 即梦 AI 视频
def _dreamina_exe():
    p = shutil.which("dreamina-canvas")
    if p:
        return p
    for c in (os.path.expandvars(r"%LOCALAPPDATA%\Doubao\User Data\Default\connector_runtime\artifacts\dreamina-canvas.exe"),):
        if os.path.isfile(c):
            return c
    return ""


def _run_cli(exe, argv, timeout=180):
    r = subprocess.run([exe] + argv, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout, creationflags=_NO_WINDOW)
    txt = (r.stdout or "").strip()
    obj = _json_load(txt)
    if obj is None:
        # CLI 可能把回执写 stderr
        obj = _json_load((r.stderr or "").strip())
    return r.returncode, obj, txt, (r.stderr or "")


def _find_project_id(obj):
    if not isinstance(obj, dict):
        return ""
    for path in (("data", "project", "projectId"),
                 ("data", "currentCanvas", "canvas", "projectId"),
                 ("data", "projectId")):
        cur = obj
        ok = True
        for k in path:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                ok = False
                break
        if ok and isinstance(cur, str) and cur.strip():
            return cur.strip()
    return ""


def _find_resource_id(obj):
    """广度优先找第一个 resourceId；跳过明显不是产物的字段。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "resourceId" and isinstance(v, str) and v.strip():
                return v.strip()
        for k, v in obj.items():
            if k in ("resources", "submission", "node", "data"):
                got = _find_resource_id(v)
                if got:
                    return got
        for v in obj.values():
            got = _find_resource_id(v)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _find_resource_id(v)
            if got:
                return got
    return ""


def _canvas_for(base_dir):
    """取一个专用画布，避免把用户的其它创作项目混在一起。"""
    marker = os.path.join(base_dir, ".dreamina_canvas.json")
    try:
        if os.path.isfile(marker):
            with open(marker, "r", encoding="utf-8") as f:
                pid = str((json.load(f) or {}).get("project_id") or "").strip()
            if pid:
                return pid, ""
    except Exception:
        pass
    exe = _dreamina_exe()
    if not exe:
        return "", "找不到 dreamina-canvas CLI"
    code, obj, out, err = _run_cli(exe, ["canvas", "create", "DeepBuddy 创作", "--use",
                                        "--non-interactive", "--format", "json"], timeout=120)
    if code != 0 or not obj or not obj.get("ok"):
        return "", ("新建即梦画布失败（exit %s）：%s"
                    % (code, (out or err or "")[-800:]))
    pid = _find_project_id(obj)
    if not pid:
        return "", "新建画布成功但没拿到 projectId：%s" % (out[-500:])
    try:
        with open(marker, "w", encoding="utf-8") as f:
            json.dump({"project_id": pid, "name": "DeepBuddy 创作"}, f, ensure_ascii=False)
    except Exception:
        pass
    return pid, ""


def ai_video(args, base_dir=None):
    """调用即梦 Seedance 2.5 生成一段 AI 视频并下载到本地。"""
    args = args or {}
    base_dir = base_dir or os.getcwd()
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return "生成 AI 视频失败：prompt 为空。"
    if len(prompt) > 15000:
        return "生成 AI 视频失败：prompt 最多 15000 字。"
    out = _resolve(base_dir, args.get("output") or args.get("path"),
                   "DeepBuddy_AI视频_%s.mp4" % time.strftime("%Y%m%d_%H%M%S"))
    if not out.lower().endswith(".mp4"):
        out = os.path.splitext(out)[0] + ".mp4"
    _ensure_parent(out)

    exe = _dreamina_exe()
    if not exe:
        return ("生成 AI 视频失败：找不到 dreamina-canvas CLI。"
                "请确认即梦插件已安装，或把 dreamina-canvas 放进 PATH。")

    model = str(args.get("model") or "seedance_2.5").strip()
    ratio = str(args.get("ratio") or "16:9").strip()
    resolution = str(args.get("resolution") or "720p").strip()
    try:
        duration = int(args.get("duration") or 5)
    except Exception:
        duration = 5
    duration = max(4, min(duration, 30))
    try:
        max_credits = int(args.get("max_credits") or 60)
    except Exception:
        max_credits = 60
    max_credits = max(1, min(max_credits, 200))

    project_id, err = _canvas_for(base_dir)
    if not project_id:
        return "生成 AI 视频失败：%s" % err

    title = str(args.get("title") or "DeepBuddy AI 视频").strip()[:80] or "DeepBuddy AI 视频"
    argv = ["node", "create", "video",
            "--project-id", project_id,
            "--mode", "t2v",
            "--model", model,
            "--ratio", ratio,
            "--resolution", resolution,
            "--duration", str(duration),
            "--prompt", prompt,
            "--title", title,
            "--run",
            "--credit-ceiling", str(max_credits),
            "--wait", "--timeout", "10m", "--interval", "5s",
            "--non-interactive", "--format", "json"]
    try:
        code, obj, outtxt, errtxt = _run_cli(exe, argv, timeout=700)
    except subprocess.TimeoutExpired:
        return "生成 AI 视频失败：即梦 CLI 等待超时（10 分钟）。任务可能仍在云端运行，可稍后到即梦画布查看。"
    except Exception as e:
        return "生成 AI 视频失败：%s" % e

    if code != 0 or not obj or not obj.get("ok"):
        detail = ""
        if isinstance(obj, dict):
            e = obj.get("error") or {}
            if isinstance(e, dict):
                detail = str(e.get("message") or e.get("reason") or "")
                if e.get("diagnostics"):
                    detail += "；" + "；".join(str(x.get("detail") or "") for x in e["diagnostics"][:3])
        return ("生成 AI 视频失败（exit %s）：%s\n%s"
                % (code, detail or "即梦没有返回成功回执",
                   (outtxt or errtxt or "")[-1200:]))

    rid = _find_resource_id(obj)
    if not rid:
        return ("生成 AI 视频失败：即梦回执里没有 resourceId。"
                "可能仍在生成中，请到画布查看。\n%s" % (outtxt[-1000:]))

    code2, obj2, out2, err2 = _run_cli(
        exe, ["resource", "download", rid, "--project-id", project_id,
              "--output", out, "--format", "json"], timeout=300)
    if code2 != 0 or not os.path.isfile(out):
        return ("AI 视频已生成，但下载失败（resourceId=%s）：%s\n%s"
                % (rid, (out2 or err2 or "")[-900:], out))
    return ("已生成 AI 视频：%s\n模型：%s / %s / %s / %d 秒 / %s\n画布：%s"
            % (out, model, ratio, resolution, duration, _fmt_size(os.path.getsize(out)),
               "https://jimeng.jianying.com/ai-tool/ai-canvas/%s" % project_id))


# ================================================================ 图片增强（纯函数 API）
def _need_image(path, base_dir=None):
    p = _resolve(base_dir, path)
    if not p:
        raise ValueError("图片路径为空：请传入有效的图片文件路径。")
    if not os.path.isfile(p):
        raise ValueError("图片不存在：%s（请检查路径是否正确，或先准备好该图片文件）。" % p)
    try:
        from PIL import Image, ImageOps
        im = Image.open(p)
        fmt = im.format
        im = ImageOps.exif_transpose(im)
        im.format = fmt
        return p, im
    except Exception as e:
        raise ValueError("无法打开图片 %s：%s（文件可能已损坏或不是受支持的图片格式）。" % (p, e))


def _image_save(im, out_path, base_dir=None):
    out = _resolve(base_dir, out_path)
    if not out:
        raise ValueError("输出路径为空：请传入保存图片的目标路径。")
    _ensure_parent(out)
    ext = os.path.splitext(out)[1].lower().lstrip(".")
    fmt = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "bmp": "BMP",
           "gif": "GIF", "webp": "WEBP", "tiff": "TIFF"}.get(ext, "PNG")
    if fmt == "JPEG" and im.mode in ("RGBA", "P", "LA"):
        im = im.convert("RGB")
    im.save(out, fmt)
    return out, fmt


def image_resize(path, out_path, width=0, height=0, keep_ratio=True, base_dir=None):
    """缩放图片；keep_ratio=True 时按比例适配给定宽/高，否则拉伸到指定宽高。

    返回 dict：path / width / height / format / size_bytes。
    """
    p, im = _need_image(path, base_dir)
    src_w, src_h = im.size
    try:
        width = int(width or 0)
        height = int(height or 0)
    except (TypeError, ValueError):
        raise ValueError("width/height 必须是整数像素值，收到的是：%r / %r。" % (width, height))
    if width < 0 or height < 0:
        raise ValueError("宽高不能为负数：width=%d, height=%d。" % (width, height))

    if keep_ratio:
        if width and height:
            ratio = min(width / float(src_w), height / float(src_h))
            dw, dh = max(1, round(src_w * ratio)), max(1, round(src_h * ratio))
        elif width:
            ratio = width / float(src_w)
            dw, dh = width, max(1, round(src_h * ratio))
        elif height:
            ratio = height / float(src_h)
            dw, dh = max(1, round(src_w * ratio)), height
        else:
            dw, dh = src_w, src_h
    else:
        if not width or not height:
            raise ValueError("不保持比例时必须同时指定 width 和 height。")
        dw, dh = width, height

    from PIL import Image
    im2 = im.resize((dw, dh), Image.LANCZOS)
    out, fmt = _image_save(im2, out_path, base_dir)
    return {"path": out, "width": dw, "height": dh, "format": fmt,
            "size_bytes": os.path.getsize(out)}


def image_crop(path, out_path, left, top, right, bottom, base_dir=None):
    """按像素矩形裁剪图片，坐标为 (左, 上, 右, 下)。返回 dict 同 image_resize。"""
    p, im = _need_image(path, base_dir)
    src_w, src_h = im.size
    try:
        left, top, right, bottom = int(left), int(top), int(right), int(bottom)
    except (TypeError, ValueError):
        raise ValueError("裁剪坐标必须是整数，收到的是：%r,%r,%r,%r。" % (left, top, right, bottom))
    if not (0 <= left < right <= src_w and 0 <= top < bottom <= src_h):
        raise ValueError("裁剪范围越界：图片为 %dx%d，给定矩形为 (%d,%d)-(%d,%d)。"
                         % (src_w, src_h, left, top, right, bottom))
    im2 = im.crop((left, top, right, bottom))
    out, fmt = _image_save(im2, out_path, base_dir)
    return {"path": out, "width": right - left, "height": bottom - top,
            "format": fmt, "size_bytes": os.path.getsize(out)}


def image_info(path, base_dir=None):
    """读取图片元信息：尺寸、模式、格式、字节数、通道。"""
    p, im = _need_image(path, base_dir)
    return {"path": p, "width": im.size[0], "height": im.size[1],
            "mode": im.mode, "format": (im.format or ""),
            "bands": len(im.getbands()), "size_bytes": os.path.getsize(p)}


def screenshot(out_path, monitor=0, base_dir=None):
    """全屏或指定显示器截图，输出 PNG。monitor=0 为所有显示器合并的虚拟屏幕，
    1..N 对应第 N 块显示器。返回 dict：path / width / height / monitor。
    """
    try:
        from mss import mss
    except Exception as e:
        raise ValueError("缺少截图组件 mss（%s）。请确认组件 vendor 目录完整。" % e)
    try:
        monitor = int(monitor)
    except (TypeError, ValueError):
        raise ValueError("monitor 必须是整数显示器序号，收到的是：%r。" % (monitor,))

    out = _resolve(base_dir, out_path)
    if not out:
        raise ValueError("截图保存路径为空：请传入目标 PNG 路径。")
    if not out.lower().endswith(".png"):
        out += ".png"
    _ensure_parent(out)

    with mss() as sct:
        monitors = sct.monitors
        if monitor < 0 or monitor >= len(monitors):
            raise ValueError("显示器序号越界：共检测到 %d 块屏幕（序号 0~%d），收到的是 %d。"
                             % (len(monitors), len(monitors) - 1, monitor))
        shot = sct.grab(monitors[monitor])
        from mss.tools import to_png
        to_png(shot.rgb, shot.size, output=out)
    return {"path": out, "width": shot.size[0], "height": shot.size[1], "monitor": monitor}


# ================================================================ 视频增强（纯函数 API）
def _ffmpeg_or_raise():
    exe = _ffmpeg_exe()
    if not exe:
        raise ValueError("找不到 ffmpeg：请确认 imageio-ffmpeg 已随组件打包，或把 ffmpeg.exe 加入 PATH。")
    return exe


def _probe_video(path):
    """用 ffmpeg -i 的 stderr 解析时长、分辨率、帧率、编码。"""
    exe = _ffmpeg_or_raise()
    r = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=30,
                       creationflags=_NO_WINDOW)
    txt = (r.stderr or "") + (r.stdout or "")
    info = {"path": path, "duration": 0.0, "width": 0, "height": 0,
            "fps": 0.0, "codec": ""}
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.?\d*)", txt)
    if m:
        info["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    m = re.search(r"Video:\s*([A-Za-z0-9_]+)[^\n]*?,?\s*(\d{2,5})x(\d{2,5})", txt)
    if m:
        info["codec"], info["width"], info["height"] = m.group(1), int(m.group(2)), int(m.group(3))
    m = re.search(r"(\d+(?:\.\d+)?)\s*fps", txt)
    if m:
        info["fps"] = float(m.group(1))
    return info


def _check_video_input(path, base_dir=None):
    p = _resolve(base_dir, path)
    if not p:
        raise ValueError("视频路径为空：请传入有效的视频文件路径。")
    if not os.path.isfile(p):
        raise ValueError("视频不存在：%s（请检查路径是否正确，或先准备好该视频文件）。" % p)
    return p


def video_info(path, base_dir=None):
    """读取视频元信息：时长、分辨率、帧率、编码、字节数。"""
    p = _check_video_input(path, base_dir)
    info = _probe_video(p)
    info["size_bytes"] = os.path.getsize(p)
    return info


def video_frames(path, out_dir, count=4, base_dir=None):
    """均匀抽取视频帧到目录，输出 frame_001.png 序列。返回 dict：out_dir / frames / count。"""
    p = _check_video_input(path, base_dir)
    try:
        count = int(count)
    except (TypeError, ValueError):
        raise ValueError("count 必须是整数帧数，收到的是：%r。" % (count,))
    if not (1 <= count <= 300):
        raise ValueError("抽帧数需在 1~300 之间，收到的是：%d。" % count)

    out = _resolve(base_dir, out_dir)
    if not out:
        raise ValueError("帧输出目录为空：请传入保存截图帧的目录。")
    os.makedirs(out, exist_ok=True)

    info = _probe_video(p)
    duration = info["duration"]
    if duration <= 0:
        raise ValueError("无法读取视频时长：%s（文件可能已损坏或编码不被支持）。" % p)
    fps = count / duration  # fps 滤波器：整体均匀采样

    exe = _ffmpeg_or_raise()
    pattern = os.path.join(out, "frame_%03d.png")
    cmd = [exe, "-hide_banner", "-y", "-i", p, "-vf", "fps=%.6f" % fps,
           "-fps_mode", "vfr", pattern]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=300, creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError("抽帧失败（exit %s）：%s" % (r.returncode, ((r.stderr or "") + (r.stdout or ""))[-1000:]))

    frames = sorted(os.path.join(out, n) for n in os.listdir(out)
                    if n.lower().endswith(".png") and n.startswith("frame_"))
    if not frames:
        raise RuntimeError("抽帧完成但没有产出图片：%s。" % out)
    if len(frames) > count:
        for extra in frames[count:]:
            try:
                os.remove(extra)
            except OSError:
                pass
        frames = frames[:count]
    return {"out_dir": out, "frames": frames, "count": len(frames)}


def video_transcode(path, out_path, crf=23, preset="medium", size="", base_dir=None):
    """转码为 H.264/AAC MP4。crf 0~51（越小越清晰），preset 见 ffmpeg 预设，
    size 形如 "1280x720" 或 "1280:-2"（留 -2 保持比例）。返回 dict：path / duration / size_bytes / crf / preset。
    """
    p = _check_video_input(path, base_dir)
    try:
        crf = int(crf)
    except (TypeError, ValueError):
        raise ValueError("crf 必须是整数（0~51），收到的是：%r。" % (crf,))
    if not (0 <= crf <= 51):
        raise ValueError("crf 需在 0~51 之间，收到的是：%d。" % crf)
    preset = str(preset or "medium").strip().lower()
    allowed = ("ultrafast", "superfast", "veryfast", "faster", "fast",
               "medium", "slow", "slower", "veryslow")
    if preset not in allowed:
        raise ValueError("preset 必须是 ffmpeg 预设之一：%s；收到的是：%r。" % (", ".join(allowed), preset))

    out = _resolve(base_dir, out_path)
    if not out:
        raise ValueError("输出路径为空：请传入保存 MP4 的目标路径。")
    if not out.lower().endswith(".mp4"):
        out = os.path.splitext(out)[0] + ".mp4"
    _ensure_parent(out)

    exe = _ffmpeg_or_raise()
    cmd = [exe, "-hide_banner", "-y", "-i", p]
    if size:
        size = str(size).strip()
        ms = re.match(r"^(\d{2,5})[x:](-?\d{1,3})$", size)
        if not ms:
            raise ValueError("size 格式应为 WxH（如 1280x720 或 1280:-2），收到的是：%r。" % size)
        size = "%s:%s" % (ms.group(1), ms.group(2))
        cmd += ["-vf", "scale=%s" % size]
    cmd += ["-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", out]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=900, creationflags=_NO_WINDOW)
    if r.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError("转码失败（exit %s）：%s" % (r.returncode, ((r.stderr or "") + (r.stdout or ""))[-1000:]))
    info = _probe_video(out)
    return {"path": out, "duration": info["duration"],
            "width": info["width"], "height": info["height"],
            "size_bytes": os.path.getsize(out), "crf": crf, "preset": preset}
