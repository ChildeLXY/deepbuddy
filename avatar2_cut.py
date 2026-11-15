# -*- coding: utf-8 -*-
"""avatar2：抠图 -> UI 水印/头像素材 + 应用图标。"""
import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage as ndi
from rembg import remove, new_session

SRC = r"D:\DeepBuddy\avatar2_src.jpg"
OUT_FULL = r"D:\DeepBuddy\avatar_ui.png"
OUT_BODY = r"D:\DeepBuddy\avatar_body.png"
OUT_HEAD = r"D:\DeepBuddy\avatar_head.png"
OUT_ICON_PNG = r"D:\DeepBuddy\icon_src.png"
OUT_ICO = r"D:\DeepBuddy\icon.ico"

img = Image.open(SRC).convert("RGBA")
cut = remove(img, session=new_session("u2netp"))

a = np.asarray(cut).copy()
al = a[:, :, 3].astype(np.uint8)

al = np.where(al < 110, 0, al).astype(np.uint8)
al = np.where(al > 195, 255, al).astype(np.uint8)

m = al > 0
lab, n = ndi.label(m)
if n > 1:
    sizes = ndi.sum(m, lab, range(1, n + 1))
    keep = np.zeros(n + 1, bool)
    keep[1:] = sizes >= sizes.max() * 0.12
    al = np.where(keep[lab], al, 0).astype(np.uint8)
    print("components:", n, "-> kept", int(keep.sum()), "sizes:", sorted(sizes.astype(int), reverse=True)[:4])

al = np.where(ndi.binary_erosion(al > 0, iterations=1), al, 0).astype(np.uint8)
al = np.asarray(Image.fromarray(al, "L").filter(ImageFilter.GaussianBlur(0.8)))
a[:, :, 3] = al
out = Image.fromarray(a, "RGBA")

# 裁掉透明边，留 6px 呼吸
ys, xs = np.where(al > 12)
box = (max(0, xs.min() - 6), max(0, ys.min() - 6),
       min(out.width, xs.max() + 7), min(out.height, ys.max() + 7))
out = out.crop(box)
print("cropped:", out.size)

w = 800
full = out.resize((w, round(out.height * w / out.width)), Image.LANCZOS)
full.save(OUT_FULL)
print("full:", full.size)

# 水印版：底部渐隐（无签名，只需收个柔边）
ba = np.asarray(full).copy()
h = ba.shape[0]
fade_from = int(h * 0.9)
ramp = np.linspace(1.0, 0.0, h - fade_from, dtype=np.float32)[:, None]
ba[fade_from:, :, 3] = (ba[fade_from:, :, 3].astype(np.float32) * ramp).astype(np.uint8)
Image.fromarray(ba, "RGBA").save(OUT_BODY)
print("body:", full.size)

# 头像：头部正方裁切（多候选，便于挑）
for i, (fx, fy, fs) in enumerate([(0.66, 0.0, 0.70), (0.62, 0.02, 0.66), (0.58, 0.04, 0.62)]):
    side = int(full.width * fs)
    cx = int(full.width * fx)
    top = int(full.height * fy)
    left = max(0, min(full.width - side, cx - side // 2))
    head = full.crop((left, top, left + side, top + side)).resize((200, 200), Image.LANCZOS)
    head.save(rf"D:\DeepBuddy\_head{i}.png")
print("head candidates written")

# 图标：包围盒垫正方形
sq_side = int(max(full.size) * 1.10)
sq = Image.new("RGBA", (sq_side, sq_side), (0, 0, 0, 0))
sq.paste(full, ((sq_side - full.width) // 2, (sq_side - full.height) // 2), full)
ic = sq.resize((256, 256), Image.LANCZOS)
ic.save(OUT_ICON_PNG)
ic.save(OUT_ICO, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("icon:", OUT_ICO, "opaque%:", round((np.asarray(ic)[:, :, 3] > 16).mean(), 3))
