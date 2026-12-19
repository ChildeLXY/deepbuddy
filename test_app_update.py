# -*- coding: utf-8 -*-
"""应用内更新测试：直链解析、进度下载、SHA256 校验、取消、替换脚本与 API 边界。"""
import hashlib
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db
import app_updater
sys.stdout, sys.stderr = _out, _err

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


FAKE = b"MZ" + (b"DeepBuddy-test-payload-" * 90000)  # ~2 MB
FAKE_SHA = hashlib.sha256(FAKE).hexdigest()


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/good.exe"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(FAKE)))
            self.end_headers()
            try:
                self.wfile.write(FAKE)
            except Exception:
                pass
        elif self.path.startswith("/slow.exe"):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(FAKE)))
            self.end_headers()
            try:
                for i in range(0, len(FAKE), 65536):
                    self.wfile.write(FAKE[i:i + 65536])
                    self.wfile.flush()
                    time.sleep(0.04)
            except Exception:
                pass
        elif self.path.startswith("/html.exe"):
            body = b"<html>not an exe</html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/404.exe"):
            self.send_response(404)
            self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = "http://127.0.0.1:%d" % port
tmp = tempfile.mkdtemp(prefix="db_upd_test_")

try:
    # ---------- 版本号与直链解析 ----------
    check("当前版本为 1.5.0-preview", db.APP_VERSION == "1.5.0-preview", db.APP_VERSION)
    check("1.5.0 高于 1.4.0", db._version_tuple("1.5.0") > db._version_tuple("1.4.0"))

    body = ("DeepBuddy V1.5.1 正式版\n"
            "下载：\n"
            "- 安装包直链：https://dabaifan.cn/download/DeepBuddy-v1.5.1.exe\n"
            "SHA256: " + ("a" * 64) + "\n")
    info = db._release_info({"tag_name": "v1.5.1", "name": "DeepBuddy V1.5.1", "body": body, "assets": []})
    check("无附件时从正文提取 exe 直链", info["download_url"] == "https://dabaifan.cn/download/DeepBuddy-v1.5.1.exe", info)
    check("标记为直接下载", info["direct_download"] is True, info)
    check("从正文提取 SHA256", info["sha256"] == "a" * 64, info)
    check("新版 tag 判定为有更新", info["has_update"] is True, info)

    info2 = db._release_info({
        "tag_name": "v1.5.1", "body": "直链 https://dabaifan.cn/download/DeepBuddy-v1.5.1.exe。\nSHA-256：" + "b" * 64 + "。",
        "assets": [{"name": "DeepBuddy.exe", "browser_download_url": "https://gitee.com/x/DeepBuddy.exe"}]})
    check("有 exe 附件时优先用附件", info2["download_url"] == "https://gitee.com/x/DeepBuddy.exe", info2)
    check("附件 + 正文哈希同时解析", info2["sha256"] == "b" * 64, info2)

    info3 = db._release_info({"tag_name": "v1.5.1", "body": "只有说明文字，没有安装包链接", "assets": [
        {"name": "v1.5.1.zip", "browser_download_url": "https://gitee.com/x/v1.5.1.zip"}]})
    check("无 exe 直链时退回发行版页面", info3["direct_download"] is False and info3["download_url"].endswith("/releases/tag/v1.5.1"), info3)
    check("正文链接过滤非 exe", db._extract_exe_url_from_text("看这里 https://dabaifan.cn/deepbuddy/index.html 和 https://dabaifan.cn/doc.txt") == "")
    check("正文链接去掉末尾标点", db._extract_exe_url_from_text("（https://dabaifan.cn/download/a.exe）") == "https://dabaifan.cn/download/a.exe")

    # ---------- 下载核心 ----------
    up = app_updater.AppUpdater(os.path.join(tmp, "dl1"))
    check("非法地址拒绝开始", up.start("file:///C:/x.exe", "1.3.2")["ok"] is False)
    s0 = up.start(BASE + "/good.exe", "1.3.2", FAKE_SHA)
    check("开始下载立即返回状态", s0.get("ok") is True and s0.get("state") in ("downloading", "verifying", "ready"), s0)
    sf = up.wait(20)
    check("下载完成 state=ready", sf["state"] == "ready", sf)
    check("进度到达 100%", sf["percent"] == 100.0, sf)
    check("文件落盘且内容一致", os.path.isfile(sf["file"]) and open(sf["file"], "rb").read() == FAKE)
    check("文件名带版本号", os.path.basename(sf["file"]) == "DeepBuddy-v1.3.2.exe", sf["file"])
    check("无残留 .part", not os.path.exists(sf["file"] + ".part"))
    check("ready 标记正确", sf["ready"] is True and sf["active"] is False, sf)

    up_bad = app_updater.AppUpdater(os.path.join(tmp, "dl2"))
    up_bad.start(BASE + "/good.exe", "1.3.2", "0" * 64)
    sb = up_bad.wait(20)
    check("SHA256 不匹配进入 error", sb["state"] == "error", sb)
    check("校验失败提示明确", "SHA256" in sb["error"] and "校验" in sb["error"], sb)
    check("校验失败不留下最终文件", sb["file"] == "" and not os.path.exists(os.path.join(tmp, "dl2", "DeepBuddy-v1.3.2.exe")))

    up_html = app_updater.AppUpdater(os.path.join(tmp, "dl3"))
    up_html.start(BASE + "/html.exe", "1.3.2", FAKE_SHA)
    sh = up_html.wait(20)
    check("HTML 响应被识别为错误", sh["state"] == "error" and "网页" in sh["error"], sh)

    up_404 = app_updater.AppUpdater(os.path.join(tmp, "dl4"))
    up_404.start(BASE + "/404.exe", "1.3.2", FAKE_SHA)
    s4 = up_404.wait(20)
    check("HTTP 404 提示明确", s4["state"] == "error" and "404" in s4["error"], s4)

    up_cancel = app_updater.AppUpdater(os.path.join(tmp, "dl5"))
    up_cancel.start(BASE + "/slow.exe", "1.3.2", FAKE_SHA)
    t0 = time.time()
    while time.time() - t0 < 5:
        sc = up_cancel.snapshot()
        if sc["state"] == "downloading" and sc["downloaded"] > 0:
            break
        time.sleep(0.05)
    check("慢速下载能拿到中间进度", sc["downloaded"] > 0, sc)
    up_cancel.cancel()
    sx = up_cancel.wait(15)
    check("取消下载 state=cancelled", sx["state"] == "cancelled", sx)
    check("取消后清理临时文件", not os.path.exists(os.path.join(tmp, "dl5", "DeepBuddy-v1.3.2.exe.part")))
    check("取消后可重新开始", up_cancel.start(BASE + "/good.exe", "1.3.2", FAKE_SHA).get("ok") is True)
    check("重新下载完成", up_cancel.wait(20)["state"] == "ready")

    up_ver = app_updater.AppUpdater(os.path.join(tmp, "dl6"))
    up_ver.start(BASE + "/good.exe", "../../坏版本", FAKE_SHA)
    sv = up_ver.wait(20)
    check("异常版本号不会穿越目录", sv["state"] == "ready" and os.path.dirname(sv["file"]) == os.path.join(tmp, "dl6"), sv)
    check("异常版本号落成 latest", os.path.basename(sv["file"]) == "DeepBuddy-vlatest.exe", sv)

    # ---------- 替换脚本 ----------
    weird_src = os.path.join(tmp, "更新 '测试'", "new.exe")
    weird_dst = os.path.join(tmp, "目标 '目录'", "DeepBuddy.exe")
    script_text = app_updater.build_install_script(weird_src, weird_dst, wait_pid=4321, log_path=os.path.join(tmp, "u.log"))
    check("脚本包含原子替换", "[IO.File]::Replace($file,$dst,$save)" in script_text)
    check("重启环境与回滚", "PYINSTALLER_RESET_ENVIRONMENT" in script_text and "Swap-File $backup $stage" in script_text and "Stop-Process" not in script_text)
    check("脚本包含等待旧进程退出", "Get-Process -Id $oldPid" in script_text and "$oldPid = 4321" in script_text)
    check("脚本含隐藏重启逻辑", "Start-Process -FilePath $dst" in script_text and "$relaunch = $true" in script_text)
    check("中文与单引号路径正确转义", "更新 ''测试''" in script_text and "目标 ''目录''" in script_text)
    script_no_relaunch = app_updater.build_install_script(weird_src, weird_dst, relaunch=False)
    check("可关闭自动重启用于测试", "$relaunch = $false" in script_no_relaunch)

    real_dir = os.path.join(tmp, "真实 更新's")
    src_real = os.path.join(real_dir, "DeepBuddy-new.exe")
    dst_real = os.path.join(real_dir, "DeepBuddy.exe")
    log_real = os.path.join(real_dir, "update.log")
    os.makedirs(real_dir, exist_ok=True)
    with open(dst_real, "wb") as f:
        f.write(b"MZ-old-version")
    with open(src_real, "wb") as f:
        f.write(b"MZ-new-version-123")
    ps1 = os.path.join(real_dir, "apply_test.ps1")
    with open(ps1, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(app_updater.build_install_script(src_real, dst_real, wait_pid=9999999, log_path=log_real, relaunch=False))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps1],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=flags, timeout=30)
    replaced = open(dst_real, "rb").read() == b"MZ-new-version-123"
    log_ok = os.path.exists(log_real) and "覆盖成功" in open(log_real, encoding="utf-8-sig").read()
    check("真实替换脚本覆盖成功（含中文单引号路径）", r.returncode == 0 and replaced, r.returncode)
    check("替换脚本写入日志并清理源安装包", log_ok and not os.path.exists(src_real))

    captured = {}

    def fake_popen(args, **kw):
        captured["args"] = args
        captured["kw"] = kw
        return types.SimpleNamespace()

    old_popen = app_updater.subprocess.Popen
    try:
        app_updater.subprocess.Popen = fake_popen
        src_l = os.path.join(tmp, "launch.exe")
        open(src_l, "wb").write(b"MZlaunch")
        used_script = app_updater.launch_installer(src_l, os.path.join(tmp, "target.exe"), wait_pid=1, log_path=os.path.join(tmp, "l.log"))
        check("launch_installer 调用 powershell 隐藏运行", captured["args"][0] == "powershell.exe" and "-WindowStyle" in captured["args"] and "-File" in captured["args"], captured)
        check("launch_installer 带 CREATE_NO_WINDOW", bool(captured["kw"].get("creationflags", 0) & app_updater.CREATE_NO_WINDOW), captured["kw"])
        check("生成的脚本为 UTF-8 BOM", open(used_script, "rb").read(3) == b"\xef\xbb\xbf")
    finally:
        app_updater.subprocess.Popen = old_popen
        try:
            os.remove(os.path.join(tmp, "launch.exe"))
        except OSError:
            pass

    # ---------- Api 边界 ----------
    db._UPDATE_DIR = os.path.join(tmp, "api_dl")
    db._UPDATER = None
    api = db.Api()
    bad = api.start_update_download("https://dabaifan.cn/deepbuddy/index.html", "1.3.2", "")
    check("Api 拒绝非 exe 直链", bad.get("ok") is False and "安装包" in (bad.get("error") or ""), bad)
    check("Api 拒绝非 http 地址", api.start_update_download("ftp://x/a.exe", "1.3.2", "").get("ok") is False)
    r1 = api.start_update_download(BASE + "/good.exe", "1.3.2", FAKE_SHA)
    check("Api 启动下载返回带 frozen 字段", r1.get("ok") is True and isinstance(r1.get("frozen"), bool), r1)
    snap_ready = db._get_updater().wait(20)
    check("Api 下载完成", snap_ready["state"] == "ready", snap_ready)
    r2 = api.start_update_download(BASE + "/good.exe", "1.3.2", FAKE_SHA)
    check("同版本已就绪时直接复用，不重复下载", r2.get("state") == "ready" and r2.get("file") == snap_ready["file"], r2)
    r3 = api.start_update_download(BASE + "/good.exe", "1.3.3", FAKE_SHA)
    check("另一版本就绪可重新下载", r3.get("ok") is True and r3.get("state") in ("downloading", "verifying", "ready"), r3)
    db._get_updater().wait(20)

    # apply_update 边界：非冻结模式不能替换；有任务时先拦
    db._get_updater().reset() if False else None
    # 当前处于 ready，测试非冻结模式
    ap = api.apply_update()
    check("源码模式 apply_update 明确拒绝", ap.get("ok") is False and "源码" in (ap.get("error") or ""), ap)
    old_tasks = dict(db.TASKS)
    db.TASKS["__upd_test__"] = {"events": [], "done": False}
    try:
        ap_busy = api.apply_update()
        check("任务运行中阻止重启安装", ap_busy.get("ok") is False and "任务正在运行" in (ap_busy.get("error") or ""), ap_busy)
    finally:
        db.TASKS.clear()
        db.TASKS.update(old_tasks)
    ap2 = db.Api().apply_update()
    check("繁忙检查完成后仍回到源码模式提示", ap2.get("ok") is False and "源码" in (ap2.get("error") or ""), ap2)

    # ---------- UI 静态检查 ----------
    html = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
    for token in ('id="updProg"', 'id="updProgFill"', 'id="updProgPct"', "start_update_download",
                  "update_progress", "cancel_update_download", "apply_update", "重启安装", "取消下载",
                  "updateLaterAction", "syncUpdateDownloadUI", "renderUpdateSnapshot", "关掉弹窗也会继续下载",
                  "v1.5.0"):
        check("UI 含 " + token, token in html)
    i1 = html.find("async function doUpdateNow")
    i2 = html.find("async function applyUpdateNow")
    sec = html[i1:i2] if i1 >= 0 and i2 > i1 else ""
    check("立即更新不再跳浏览器 open_url", bool(sec) and "open_url" not in sec and "start_update_download" in sec, sec[:120])
finally:
    try:
        srv.shutdown()
    except Exception:
        pass
    db._UPDATER = None
    try:
        shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        pass

print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)