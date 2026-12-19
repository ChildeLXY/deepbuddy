# -*- coding: utf-8 -*-
"""media-tools（图片与视频处理 v1.0.0）组件测试。

覆盖：
1. 打包产物校验（zip / sha256 / component.json / 入口 / 体积文件数 / 无缓存残留）；
2. ComponentManager 本地安装链路（HTTP 源 → install → active_path → verify_integrity → gate）；
3. 隔离加载：剔除 site-packages，仅靠组件目录 + vendor 导入并真实调用；
4. 真实功能：图片缩放/裁剪/信息、PPT 生成、视频合成/信息/抽帧/转码、截图，以及错误路径；
5. 不回归：根目录 D:\\DeepBuddy\\media_tools.py 原有四接口签名与行为未被破坏。

运行：python test_component_media-tools.py  → 末尾打印 N passed, M failed，退出码 0/1。
"""
import ast
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEEP_ROOT = os.path.dirname(HERE)
sys.path.insert(0, DEEP_ROOT)

import components as comp  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

CID = "media-tools"
VERSION = "1.0.0"
ENTRY = "media_tools.py"
ZIP_PATH = os.path.join(DEEP_ROOT, "dist_components", "packages", "%s-%s.zip" % (CID, VERSION))
ENTRY_JSON = os.path.join(DEEP_ROOT, "dist_components", "entries", "%s.json" % CID)

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


# ---------------------------------------------------------------- 隔离子进程工作脚本
WORKER_SRC = r'''
# -*- coding: utf-8 -*-
import sys, os, json, zipfile

here = sys.argv[1]
work = sys.argv[2]
vendor = os.path.join(here, "vendor")
# 剔除 venv site-packages，只保留组件目录 + vendor + 标准库
sys.path[:] = [p for p in sys.path if p and "site-packages" not in p]
sys.path.insert(0, vendor)
sys.path.insert(0, here)

os.makedirs(work, exist_ok=True)
checks = []

def record(name, ok, detail=""):
    checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:300]})

try:
    import media_tools as m
    record("隔离导入 media_tools 成功", True)
except Exception as e:
    record("隔离导入 media_tools 成功", False, repr(e))
    json.dump({"checks": checks, "artifacts": {}}, open(os.path.join(work, "result.json"), "w", encoding="utf-8"))
    sys.exit(0)

# 原有四接口仍在
for fn in ("write_pptx", "make_video", "text_to_speech", "ai_video"):
    record("原有接口 %s 仍存在" % fn, callable(getattr(m, fn, None)))

from PIL import Image

src_png = os.path.join(work, "src.png")
Image.new("RGB", (640, 480), (120, 160, 200)).save(src_png)

# image_info
try:
    info = m.image_info(src_png)
    record("image_info 读取测试图", info["width"] == 640 and info["height"] == 480, info)
except Exception as e:
    record("image_info 读取测试图", False, repr(e))

# image_resize
try:
    rs = m.image_resize(src_png, os.path.join(work, "rs.png"), width=320)
    record("image_resize 等比缩放到 320", rs["width"] == 320 and rs["height"] == 240 and os.path.isfile(rs["path"]), rs)
except Exception as e:
    record("image_resize 等比缩放到 320", False, repr(e))

# image_crop
try:
    cp = m.image_crop(src_png, os.path.join(work, "cp.png"), 10, 20, 200, 200)
    record("image_crop 矩形裁剪", cp["width"] == 190 and cp["height"] == 180 and os.path.isfile(cp["path"]), cp)
except Exception as e:
    record("image_crop 矩形裁剪", False, repr(e))

# write_pptx
pptx_path = os.path.join(work, "t.pptx")
try:
    m.write_pptx({"path": pptx_path, "title": "组件测试",
                  "slides": [{"title": "页 1", "bullets": ["要点 A", "要点 B"]}]})
    ok_pptx = os.path.isfile(pptx_path)
    with zipfile.ZipFile(pptx_path) as zf:
        names = zf.namelist()
    ok_pptx = ok_pptx and any(n.startswith("ppt/") for n in names)
    record("write_pptx 生成合法 pptx", ok_pptx, "entries=%d" % len(names))
except Exception as e:
    record("write_pptx 生成合法 pptx", False, repr(e))

# make_video
mp4_path = os.path.join(work, "v.mp4")
try:
    m.make_video({"output": mp4_path, "width": 640, "height": 360, "fps": 24,
                  "slides": [{"title": "标题", "paras": ["一段测试文字"], "layout": "cover"}],
                  "duration": 1.5})
    record("make_video 合成短 mp4", os.path.isfile(mp4_path) and os.path.getsize(mp4_path) > 0,
           "size=%d" % (os.path.getsize(mp4_path) if os.path.isfile(mp4_path) else -1))
except Exception as e:
    record("make_video 合成短 mp4", False, repr(e))

# video_info
try:
    vi = m.video_info(mp4_path)
    record("video_info 可读合成视频", vi["duration"] > 0 and vi["width"] == 640 and vi["height"] == 360, vi)
except Exception as e:
    record("video_info 可读合成视频", False, repr(e))

# video_frames
frames_dir = os.path.join(work, "frames")
try:
    fr = m.video_frames(mp4_path, frames_dir, count=3)
    ok_frames = len(fr["frames"]) == 3 and all(os.path.isfile(x) for x in fr["frames"])
    if ok_frames:
        for x in fr["frames"]:
            with Image.open(x) as im:
                im.verify()
    record("video_frames 抽 3 帧", ok_frames, "count=%d" % len(fr["frames"]))
except Exception as e:
    record("video_frames 抽 3 帧", False, repr(e))

# video_transcode
tc_path = os.path.join(work, "t.mp4")
try:
    tc = m.video_transcode(mp4_path, tc_path, crf=28, preset="ultrafast", size="320:-2")
    record("video_transcode 转码成功", os.path.isfile(tc["path"]) and tc["size_bytes"] > 0 and tc["width"] == 320, tc)
except Exception as e:
    record("video_transcode 转码成功", False, repr(e))

# screenshot
shot_path = os.path.join(work, "shot.png")
try:
    ss = m.screenshot(shot_path, monitor=0)
    record("screenshot 产出 PNG", os.path.isfile(ss["path"]) and ss["width"] > 0 and ss["height"] > 0, ss)
except Exception as e:
    record("screenshot 产出 PNG", False, repr(e))

# 错误路径：图片不存在
try:
    m.image_info(os.path.join(work, "nope.png"))
    record("错误路径：图片不存在返回中文错误", False, "未抛异常")
except ValueError as e:
    msg = str(e)
    record("错误路径：图片不存在返回中文错误", ("不存在" in msg or "路径" in msg) and any('\u4e00' <= c <= '\u9fff' for c in msg), msg)
except Exception as e:
    record("错误路径：图片不存在返回中文错误", False, repr(e))

# 错误路径：非法缩放参数
try:
    m.image_resize(src_png, os.path.join(work, "bad.png"), width=320, height=-1)
    record("错误路径：非法缩放参数返回中文错误", False, "未抛异常")
except ValueError as e:
    msg = str(e)
    record("错误路径：非法缩放参数返回中文错误", any('\u4e00' <= c <= '\u9fff' for c in msg), msg)
except Exception as e:
    record("错误路径：非法缩放参数返回中文错误", False, repr(e))

# 配音 / AI 视频：只测参数校验，不联网
try:
    r = m.text_to_speech({"text": ""})
    record("text_to_speech 空文本返回中文错误（不联网）", isinstance(r, str) and ("空" in r or "失败" in r), r[:80])
except Exception as e:
    record("text_to_speech 空文本返回中文错误（不联网）", False, repr(e))

try:
    r = m.ai_video({"prompt": ""})
    record("ai_video 空 prompt 返回中文错误（不联网）", isinstance(r, str) and ("空" in r or "失败" in r), r[:80])
except Exception as e:
    record("ai_video 空 prompt 返回中文错误（不联网）", False, repr(e))

json.dump({"checks": checks, "artifacts": {"pptx": pptx_path, "mp4": mp4_path, "transcoded": tc_path}},
          open(os.path.join(work, "result.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
'''


# ---------------------------------------------------------------- 本地 HTTP 源
class _Srv:
    def __init__(self, routes):
        self.routes = routes
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                item = outer.routes.get(path)
                if item is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(item)))
                self.end_headers()
                try:
                    self.wfile.write(item)
                except Exception:
                    pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        try:
            self.httpd.shutdown()
        except Exception:
            pass


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(262144)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def main():
    tmp = tempfile.mkdtemp(prefix="db_media_test_")
    srv = None
    try:
        # ============ 1. 打包产物校验 ============
        check("zip 包存在", os.path.isfile(ZIP_PATH), ZIP_PATH)
        check("条目 json 存在", os.path.isfile(ENTRY_JSON), ENTRY_JSON)

        with open(ENTRY_JSON, "r", encoding="utf-8") as f:
            entry = json.load(f)

        zip_bytes = open(ZIP_PATH, "rb").read()
        check("zip 大小在硬上限 250MB 内", len(zip_bytes) <= 250 * 1024 * 1024,
              "%.1f MB" % (len(zip_bytes) / 1024 / 1024))
        check("zip 大小在目标 150MB 内", len(zip_bytes) <= 150 * 1024 * 1024,
              "%.1f MB" % (len(zip_bytes) / 1024 / 1024))

        sha = _sha256_file(ZIP_PATH)
        check("zip sha256 与条目 json 一致", sha == entry.get("sha256"),
              "zip=%s entry=%s" % (sha[:16], str(entry.get("sha256"))[:16]))
        check("条目 id/version 正确", entry.get("id") == CID and entry.get("version") == VERSION, entry)
        check("条目入口文件正确", entry.get("entry") == ENTRY, entry.get("entry"))
        check("条目权限正确", entry.get("permissions") == ["screen.capture", "file.write"], entry.get("permissions"))
        check("条目分类正确", entry.get("category") == "media", entry.get("category"))

        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            names = zf.namelist()
            bad = [n for n in names if "__pycache__" in n or n.endswith((".pyc", ".pyo"))]
            check("包内无 __pycache__ / *.pyc 残留", not bad, bad[:5])
            check("文件数 < 20000", len(names) < 20000, "count=%d" % len(names))
            unpacked = sum(i.file_size for i in zf.infolist())
            check("解压后大小 < 2GB", unpacked < 2 * 1024 * 1024 * 1024,
                  "%.1f MB" % (unpacked / 1024 / 1024))
            check("component.json 存在于包内", "component.json" in names)
            check("入口文件存在于包内", ENTRY in names)
            try:
                manifest = json.loads(zf.read("component.json").decode("utf-8"))
                check("component.json id/version 与条目一致",
                      manifest.get("id") == CID and manifest.get("version") == VERSION, manifest)
            except Exception as e:
                check("component.json id/version 与条目一致", False, repr(e))

        # ============ 2. ComponentManager 本地安装链路 ============
        _priv = Ed25519PrivateKey.generate()
        priv_hex = _priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                       serialization.NoEncryption()).hex()
        pub_hex = _priv.public_key().public_bytes(serialization.Encoding.Raw,
                                                  serialization.PublicFormat.Raw).hex()
        test_keys = {"test-key": pub_hex}

        payload = {"schema": 1, "generated_at": "2026-12-19T00:00:00Z",
                   "components": [entry]}
        signed = comp.sign_index(payload, priv_hex, "test-key")

        srv = _Srv({"/index.json": json.dumps(signed).encode("utf-8"),
                    "/" + entry["urls"][0]: zip_bytes})
        src = {"id": "local", "name": "本地测试源", "url": srv.base if hasattr(srv, "base")
               else "http://127.0.0.1:%d/" % srv.port, "enabled": True}

        root1 = os.path.join(tmp, "c1")
        mgr = comp.ComponentManager(root=root1, app_version="1.5.0", sources=[src],
                                    public_keys=test_keys, timeout=10.0)
        payload_back, meta = mgr.refresh_index()
        check("本地源签名索引刷新成功", meta.get("source_id") == "local" and len(payload_back["components"]) == 1, meta)

        res = mgr.install(CID)
        vdir = os.path.join(root1, "packages", CID, VERSION)
        check("安装 media-tools 成功并落地版本目录", res.get("ok") and os.path.isfile(os.path.join(vdir, ENTRY)), res)
        check("active_path 指向已启用组件目录", mgr.active_path(CID) == vdir, mgr.active_path(CID))
        check("installed_version 正确", mgr.installed_version(CID) == VERSION, mgr.installed_version(CID))
        integ = mgr.verify_integrity(CID)
        check("verify_integrity 通过", integ.get("ok") is True, integ)
        gate = mgr.gate(CID)
        check("门禁放行已安装组件", gate.get("ok") is True and gate.get("installed") is True, gate)

        # ============ 3. 隔离加载 + 4. 真实功能调用 ============
        iso_dir = os.path.join(tmp, "isolated")
        os.makedirs(iso_dir, exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            zf.extractall(iso_dir)

        worker = os.path.join(tmp, "worker.py")
        with open(worker, "w", encoding="utf-8") as f:
            f.write(WORKER_SRC)
        work_dir = os.path.join(tmp, "work")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run([sys.executable, "-I", worker, iso_dir, work_dir],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", env=env, timeout=600)
        result_path = os.path.join(work_dir, "result.json")
        check("隔离子进程正常退出（result.json 已产出）", proc.returncode == 0 and os.path.isfile(result_path),
              "rc=%s stderr=%s" % (proc.returncode, (proc.stderr or "")[-300:]))

        if os.path.isfile(result_path):
            with open(result_path, "r", encoding="utf-8") as f:
                result = json.load(f)
            for c in result.get("checks", []):
                check(c["name"], c["ok"], c.get("detail", ""))

        # ============ 5. 根目录模块不回归 ============
        root_mod = os.path.join(DEEP_ROOT, "media_tools.py")
        check("根目录原模块文件存在", os.path.isfile(root_mod), root_mod)
        if os.path.isfile(root_mod):
            src_text = open(root_mod, encoding="utf-8").read()
            tree = ast.parse(src_text)
            funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)}
            for name in ("write_pptx", "make_video", "text_to_speech", "ai_video"):
                check("根目录保留原接口 %s" % name, name in funcs)
            for name in ("write_pptx", "make_video", "text_to_speech", "ai_video"):
                if name in funcs:
                    args = [a.arg for a in funcs[name].args.args]
                    check("根目录 %s 签名未变" % name, args[:2] == ["args", "base_dir"], args)
            for name in ("image_resize", "image_crop", "image_info", "screenshot",
                          "video_info", "video_frames", "video_transcode"):
                check("根目录未混入新接口 %s" % name, name not in funcs)

    except Exception as e:
        import traceback
        traceback.print_exc()
        check("测试主流程未抛异常", False, repr(e))
    finally:
        if srv is not None:
            srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
