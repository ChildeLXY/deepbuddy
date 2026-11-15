# -*- coding: utf-8 -*-
"""从 avatar 原图抠出透明人物图，供 UI 做半透明水印与头像使用。"""
import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage as ndi
from rembg import remove, new_session

SRC = r"C:\Users\lxy\.workbuddy\clipboard-images\clipboard-2026-10-26T22-11-13-386Z-bab9677e.jpg"
OUT_FULL = r"D:\DeepBuddy\avatar_ui.png"      # 全身（含水印文字）
OUT_BODY = r"D:\DeepBuddy\avatar_body.png"    # 只留人物，切掉底部签名，UI 水印用
OUT_HEAD = r"D:\DeepBuddy\avatar_head.png"    # 头部方图，sidebar/消息头像用

img = Image.open(SRC).convert("RGBA")
cut = remove(img, session=new_session("u2netp"))

a = np.asarray(cut).copy()
al = a[:, :, 3].astype(np.uint8)

# 1) 收紧阈值，去掉软边残影
al = np.where(al < 110, 0, al).astype(np.uint8)
al = np.where(al > 195, 255, al).astype(np.uint8)

# 2) 连通域过滤：只留主成分（去零星噪点与底部文字残片）
m = al > 0
lab, n = ndi.label(m)
if n > 1:
    sizes = ndi.sum(m, lab, range(1, n + 1))
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= sizes.max() * 0.15
    al = np.where(keep[lab], al, 0).astype(np.uint8)
    print("components:", n, "-> kept", int(keep.sum()), "sizes:", sorted(sizes.astype(int), reverse=True)[:5])

# 3) 收缩 1px 去白边 + 羽化
al = np.where(ndi.binary_erosion(al > 0, iterations=1), al, 0).astype(np.uint8)
al = np.asarray(Image.fromarray(al, "L").filter(ImageFilter.GaussianBlur(0.8)))
a[:, :, 3] = al
out = Image.fromarray(a, "RGBA")

# 4) 裁掉纯透明边（保留一点呼吸空间），并清掉最底部残留的括号笔画
a[:, :, 3][int(a.shape[0] * 0.86):] = 0
al = a[:, :, 3]
ys, xs = np.where(al > 12)
box = (max(0, xs.min() - 8), max(0, ys.min() - 8),
       min(out.width, xs.max() + 9), min(out.height, ys.max() + 9))
out = Image.fromarray(a, "RGBA").crop(box)
print("cropped:", out.size)

# 5) 全身图缩到宽 640
w = 640
full = out.resize((w, round(out.height * w / out.width)), Image.LANCZOS)
full.save(OUT_FULL)
print("full:", full.size)

# 5b) 去掉底部 "Ciallo~" 签名的版本，给界面做水印（签名在低透明度下会显得脏）
body = full.crop((0, 0, full.width, int(full.height * 0.74)))
ba = np.asarray(body).copy()
h = ba.shape[0]
fade_from = int(h * 0.86)
ramp = np.linspace(1.0, 0.0, h - fade_from, dtype=np.float32)[:, None]
ba[fade_from:, :, 3] = (ba[fade_from:, :, 3].astype(np.float32) * ramp).astype(np.uint8)
body = Image.fromarray(ba, "RGBA")
body.save(OUT_BODY)
print("body:", body.size)

# 6) 头部特写：取上方 58% 高度、水平居中的区域
side = int(full.width * 0.58)
head = full.crop(((full.width - side) // 2, 0, (full.width + side) // 2, side))
head = head.resize((160, 160), Image.LANCZOS)
head.save(OUT_HEAD)
print("head:", head.size)

# 7) alpha 质量自检
arr = np.asarray(full)
print("opaque%%: %.3f  half%%: %.3f  transparent%%: %.3f" % (
    (arr[:, :, 3] > 250).mean(), ((arr[:, :, 3] > 30) & (arr[:, :, 3] <= 250)).mean(),
    (arr[:, :, 3] <= 30).mean()))
