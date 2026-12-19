# -*- coding: utf-8 -*-
"""rust-kernel（Rust 加速引擎 v0.8.0）组件验收测试。

红线：本组件入口是 GUI 原生 exe，测试全程**不启动/不执行** exe，只做静态校验
（PE 头、SHA256、文件存在性）与 ComponentManager 本地安装链路校验。

风格对齐 test_components.py：纯脚本，check() 记录，main() 打印 "N passed, M failed"，
退出码 0/1。
"""
import hashlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEEP = os.path.dirname(HERE)
if DEEP not in sys.path:
    sys.path.insert(0, DEEP)

import components as comp  # noqa: E402

CID = "rust-kernel"
VERSION = "0.8.0"
ENTRY = "deepbuddy_kernel.exe"
ZIP = os.path.join(DEEP, "dist_components", "packages", "%s-%s.zip" % (CID, VERSION))
ENTRY_JSON = os.path.join(DEEP, "dist_components", "entries", "%s.json" % CID)
SRC_EXE = r"F:\DeepBuddy-Rust\target\release\DeepBuddy-Rust.exe"

# 组件内必须存在的同级资源（exe 启动时按侦察结果依赖）
REQUIRED_RELS = [
    ENTRY,
    "component.json",
    "web/index.html",
    "web/db_bridge.js",
    "web/icon.ico",
    "bridge/standard140/worker.py",
    "assets/icon.ico",
]

# 体积/文件数保护门槛（与 components.py 解压保护一致，留足余量）
MAX_FILES = 20000
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
MAX_ZIP = 250 * 1024 * 1024

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(262144)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def load_zip():
    zf = zipfile.ZipFile(ZIP)
    names = zf.namelist()
    return zf, names


def test_package_artifact():
    print("\n== 1. 打包产物校验 ==")
    check("zip 文件存在", os.path.isfile(ZIP), ZIP)
    check("entry json 存在", os.path.isfile(ENTRY_JSON), ENTRY_JSON)
    if not (os.path.isfile(ZIP) and os.path.isfile(ENTRY_JSON)):
        return

    with open(ENTRY_JSON, "r", encoding="utf-8") as f:
        entry = json.load(f)

    check("entry json id 匹配", entry.get("id") == CID, entry.get("id"))
    check("entry json version 匹配", entry.get("version") == VERSION, entry.get("version"))
    check("entry json entry 匹配", entry.get("entry") == ENTRY, entry.get("entry"))
    check("entry json 权限含 process.spawn", "process.spawn" in entry.get("permissions", []),
          entry.get("permissions"))

    zip_sha = sha256_file(ZIP)
    check("zip 与 entry json sha256 一致", entry.get("sha256") == zip_sha,
          "entry=%s zip=%s" % (entry.get("sha256"), zip_sha))

    zip_size = os.path.getsize(ZIP)
    check("zip 体积在硬上限内", zip_size <= MAX_ZIP, "size=%d" % zip_size)

    zf, names = load_zip()
    with zf:
        check("文件数在上限内", len(names) < MAX_FILES, "files=%d" % len(names))
        unpacked = sum(i.file_size for i in zf.infolist())
        check("解压总大小在上限内", unpacked < MAX_UNPACKED, "unpacked=%d" % unpacked)

        bad_cache = [n for n in names if "__pycache__" in n or n.endswith((".pyc", ".pyo", ".DS_Store"))]
        check("无 __pycache__ / *.pyc 残留", not bad_cache, bad_cache)

        # 个人配置/密钥不得随包携带（config.json 含 API Key，已排除）
        leaked = [n for n in names if n == "config.json" or n.endswith("/config.json")]
        check("包内不含个人 config.json（密钥不打包）", not leaked, leaked)

        meta = json.loads(zf.read("component.json").decode("utf-8"))
        check("包内 component.json id 匹配", meta.get("id") == CID, meta.get("id"))
        check("包内 component.json version 匹配", meta.get("version") == VERSION, meta.get("version"))
        check("包内 component.json entry 匹配", meta.get("entry") == ENTRY, meta.get("entry"))

        missing = [r for r in REQUIRED_RELS if r not in names]
        check("必需资源全部存在", not missing, missing)

        exe_bytes = zf.read(ENTRY)
        check("exe 入口非空", len(exe_bytes) > 100000, "size=%d" % len(exe_bytes))
        check("exe PE 头为 MZ", exe_bytes[:2] == b"MZ", exe_bytes[:2].hex())
        check("exe sha256 与源产物一致", sha256_bytes(exe_bytes) == sha256_file(SRC_EXE),
              "zip=%s src=%s" % (sha256_bytes(exe_bytes), sha256_file(SRC_EXE)))


def start_local_server():
    """起本地 HTTP 服务，按文件名提供组件 zip（离线安装链路用）。"""
    zip_bytes = open(ZIP, "rb").read()

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            name = os.path.basename(urllib.parse.urlparse(self.path).path)
            if name != os.path.basename(ZIP):
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.end_headers()
            try:
                self.wfile.write(zip_bytes)
            except Exception:
                pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, "http://127.0.0.1:%d/" % httpd.server_address[1]


def test_install_chain():
    print("\n== 2. ComponentManager 本地安装链路 ==")
    root = tempfile.mkdtemp(prefix="rust-kernel-mgr-")
    httpd, base = start_local_server()
    installed = None
    try:
        with open(ENTRY_JSON, "r", encoding="utf-8") as f:
            entry = json.load(f)

        mgr = comp.ComponentManager(
            root, app_version="1.5.0",
            sources=[{"id": "local", "name": "本地测试源", "url": base, "enabled": True}],
        )
        mgr._index = {"components": [entry]}

        res = mgr.install(CID)
        installed = res
        check("install 返回 ok", res.get("ok") is True, res)
        check("install 版本号正确", res.get("version") == VERSION, res.get("version"))

        active = mgr.active_path(CID, ENTRY)
        check("active_path 指向 exe", bool(active) and os.path.isfile(active), active)
        active_dir = mgr.active_path(CID)
        check("active_path 目录存在", bool(active_dir) and os.path.isdir(active_dir), active_dir)

        integ = mgr.verify_integrity(CID)
        check("verify_integrity 通过", integ.get("ok") is True, integ)

        gate = mgr.gate(CID)
        check("gate 放行（已安装）", gate.get("ok") is True and gate.get("installed") is True, gate)
        check("gate 版本号正确", gate.get("version") == VERSION, gate.get("version"))

        # 错误路径：未安装的组件 gate 不放行
        gate_unknown = mgr.gate("rust-kernel-nonexistent")
        check("未知组件 gate 不放行", gate_unknown.get("installed") is False, gate_unknown)
        integ_unknown = mgr.verify_integrity("rust-kernel-nonexistent")
        check("未知组件 verify_integrity 不通过", integ_unknown.get("ok") is False, integ_unknown)

        # 错误路径：安装后文件被篡改，完整性校验必须检出
        if active and os.path.isfile(active):
            original = open(active, "rb").read()
            tampered = original[:-1] + bytes([original[-1] ^ 0xFF])
            with open(active, "wb") as f:
                f.write(tampered)
            integ_bad = mgr.verify_integrity(CID)
            check("篡改文件被完整性校验检出", integ_bad.get("ok") is False and bool(integ_bad.get("modified")),
                  integ_bad)
            # 恢复原始文件后复验通过
            with open(active, "wb") as f:
                f.write(original)
            integ_back = mgr.verify_integrity(CID)
            check("恢复后完整性复验通过", integ_back.get("ok") is True, integ_back)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        try:
            httpd.shutdown()
        except Exception:
            pass
    return installed


def test_isolated_static_check():
    print("\n== 3. 隔离环境静态校验（exe 入口不做模块导入） ==")
    iso = tempfile.mkdtemp(prefix="rust-kernel-iso-")
    try:
        with zipfile.ZipFile(ZIP) as zf:
            zf.extractall(iso)
        code = (
            "import sys, os\n"
            "sys.path = [r'%s'] + [p for p in sys.path if 'site-packages' not in p]\n"
            "exe = os.path.join(r'%s', r'%s')\n"
            "assert os.path.isfile(exe), exe\n"
            "b = open(exe, 'rb').read(2)\n"
            "assert b == b'MZ', b.hex()\n"
            "for rel in [%s]:\n"
            "    assert os.path.isfile(os.path.join(r'%s', rel)), rel\n"
            "print('iso ok')\n"
        ) % (iso, iso, ENTRY,
             ", ".join("r'%s'" % r for r in REQUIRED_RELS if r != ENTRY), iso)
        proc = subprocess.run([sys.executable, "-E", "-s", "-c", code],
                               capture_output=True, text=True)
        check("隔离子进程可读取包内资源且 PE 头有效", proc.returncode == 0 and "iso ok" in proc.stdout,
              (proc.stdout, proc.stderr))
    finally:
        shutil.rmtree(iso, ignore_errors=True)


def test_no_regression():
    print("\n== 4. 不回归：ComponentManager 公开接口保留 ==")
    for method in ("install", "active_path", "verify_integrity", "gate"):
        check("ComponentManager.%s 存在" % method, hasattr(comp.ComponentManager, method))


def main():
    test_package_artifact()
    test_install_chain()
    test_isolated_static_check()
    test_no_regression()
    total = len(OK) + len(FAIL)
    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
