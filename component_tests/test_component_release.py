# -*- coding: utf-8 -*-
"""V1.5.0 官方组件发布整合验收（由主任务统一执行）。

检查链路：component_repo/entries.json → 6 个 zip 真实 size/sha256 → 签名索引
dist_components/index.json 验签 → 本地 HTTP 源上 ComponentManager 全量安装
→ 完整性校验 → 门禁 → 隔离子进程导入入口模块。

纯脚本风格：main() 打印 "N passed, M failed"，退出码 0/1。
"""
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
import components as comp  # noqa: E402

OK, FAIL = [], []

ENTRY_MODULES = {
    "voice-input": "voice_input",
    "browser-automation": "browser_tools",
    "media-tools": "media_tools",
    "office-docs": "office_tools",
    "local-model": "llama_runtime",
}
ENTRY_FUNCS = {
    "voice-input": ["start_recording", "stop_and_transcribe", "cancel_recording"],
    "browser-automation": ["tool_browser_open", "shutdown_browser"],
    "media-tools": ["write_pptx", "make_video"],
    "office-docs": ["write_docx", "write_pptx", "write_xlsx"],
    "local-model": ["find_exe", "runtime_info", "scan_gguf"],
}


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


class _Srv:
    def __init__(self, directory):
        self.directory = directory
        self.httpd = None
        self.thread = None
        self.url = ""

    def start(self):
        directory = self.directory

        class H(_Quiet):
            def __init__(self, *a, **kw):
                super().__init__(*a, directory=directory, **kw)

        socketserver.TCPServer.allow_reuse_address = True
        self.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = "http://127.0.0.1:%d/" % self.httpd.server_address[1]
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


ISOLATED_CODE = r'''
import json, sys
sys.path = [p for p in sys.path if "site-packages" not in p.lower()]
d = sys.argv[1]
for sub in ("", "vendor", "runtime"):
    p = d + (("\\" + sub) if sub else "")
    if p not in sys.path:
        sys.path.insert(0, p)
import importlib
mod = importlib.import_module(sys.argv[2])
missing = [f for f in json.loads(sys.argv[3]) if not callable(getattr(mod, f, None))]
print(json.dumps({"ok": not missing, "missing": missing, "file": getattr(mod, "__file__", "")}, ensure_ascii=False))
'''


def main():
    entries_path = os.path.join(ROOT, "component_repo", "entries.json")
    dist_dir = os.path.join(ROOT, "dist_components")
    index_path = os.path.join(dist_dir, "index.json")

    with open(entries_path, "r", encoding="utf-8") as f:
        entries = json.load(f)
    check("entries.json 含 6 个官方组件", isinstance(entries, list) and len(entries) == 6, len(entries) if isinstance(entries, list) else type(entries))
    ids = sorted(e.get("id", "") for e in entries if isinstance(e, dict))
    check("6 个官方组件 id 齐全",
          ids == sorted(["voice-input", "browser-automation", "media-tools", "office-docs", "local-model", "rust-kernel"]), ids)

    # 1) 条目与 zip 真实数据一致
    for e in entries:
        cid = e.get("id")
        zpath = os.path.join(dist_dir, "packages", "%s-%s.zip" % (cid, e.get("version")))
        check("%s zip 存在" % cid, os.path.isfile(zpath), zpath)
        if not os.path.isfile(zpath):
            continue
        real_size = os.path.getsize(zpath)
        real_sha = sha256_file(zpath)
        check("%s size 与 zip 一致" % cid, int(e.get("size") or 0) == real_size, "%s vs %s" % (e.get("size"), real_size))
        check("%s sha256 与 zip 一致" % cid, str(e.get("sha256") or "") == real_sha, "%s vs %s" % (e.get("sha256"), real_sha))
        check("%s urls 非空" % cid, bool(e.get("urls")))
        try:
            with zipfile.ZipFile(zpath) as zf:
                names = set(zf.namelist())
                entry_rel = str(e.get("entry") or "")
                check("%s zip 含入口 %s" % (cid, entry_rel), entry_rel in names)
                check("%s zip 含 component.json" % cid, "component.json" in names)
                if "component.json" in names:
                    meta = json.loads(zf.read("component.json").decode("utf-8"))
                    check("%s component.json id/version 匹配" % cid,
                          meta.get("id") == cid and meta.get("version") == e.get("version"), meta)
                bad = [n for n in names if "__pycache__" in n or n.endswith(".pyc")]
                check("%s zip 无 __pycache__/pyc" % cid, not bad, bad[:5])
                check("%s zip 文件数 < 20000" % cid, len(names) < 20000, len(names))
        except Exception as ex:
            check("%s zip 可读" % cid, False, ex)

    # 2) 签名索引
    check("dist_components/index.json 存在", os.path.isfile(index_path))
    if os.path.isfile(index_path):
        with open(index_path, "r", encoding="utf-8") as f:
            doc = json.load(f)
        ok, res = comp.verify_index(doc)
        check("index.json 验签通过", ok is True, res)
        if ok:
            comps = {c["id"]: c for c in res.get("components", [])}
            check("签名索引含 6 个组件", len(comps) == 6, list(comps.keys()))
            for e in entries:
                c = comps.get(e["id"]) or {}
                okc = (c.get("version") == e.get("version") and c.get("sha256") == e.get("sha256")
                       and int(c.get("size") or 0) == int(e.get("size") or 0) and c.get("urls") == e.get("urls"))
                check("索引与 entries 一致：%s" % e["id"], okc,
                      {"idx": {k: c.get(k) for k in ("version", "sha256", "size", "urls")},
                       "ent": {k: e.get(k) for k in ("version", "sha256", "size", "urls")}})

    # 3) 本地 HTTP 源 + ComponentManager 全量安装
    tmp = tempfile.mkdtemp(prefix="db_release_")
    srv = _Srv(dist_dir).start()
    try:
        mgr = comp.ComponentManager(os.path.join(tmp, "components"), app_version="1.5.0-preview",
                                    sources=[{"id": "local", "name": "本地", "url": srv.url, "enabled": True}],
                                    timeout=15.0)
        payload, meta = mgr.refresh_index()
        check("本地 HTTP 源刷新签名索引成功", isinstance(payload, dict) and len(payload.get("components") or []) == 6,
              len(payload.get("components") or []) if isinstance(payload, dict) else payload)
        installed_dirs = {}
        for cid in ["rust-kernel", "office-docs", "local-model", "media-tools", "browser-automation", "voice-input"]:
            try:
                r = mgr.install(cid)
                ok_inst = bool(r.get("ok"))
            except Exception as ex:
                ok_inst, r = False, str(ex)
            check("安装 %s 成功" % cid, ok_inst, r)
            if not ok_inst:
                continue
            integ = mgr.verify_integrity(cid)
            check("%s 安装后完整性校验通过" % cid, integ.get("ok") is True, integ)
            p = mgr.active_path(cid)
            check("%s active_path 存在" % cid, bool(p) and os.path.isdir(p), p)
            g = mgr.gate(cid)
            check("%s gate 返回已安装" % cid, g.get("ok") is True and g.get("installed") is True, g)
            installed_dirs[cid] = p
        st = mgr.state()
        check("state 已安装数为 6", st.get("installed_count") == 6, st.get("installed_count"))

        # 4) 隔离加载入口模块（剔除 site-packages）
        pyexe = sys.executable
        for cid, modname in ENTRY_MODULES.items():
            d = installed_dirs.get(cid)
            if not d:
                check("隔离导入 %s（%s）" % (cid, modname), False, "组件未安装成功")
                continue
            code = ISOLATED_CODE.replace("import json, sys", "import json, sys")
            fn_list = json.dumps(ENTRY_FUNCS.get(cid, []))
            try:
                cp = subprocess.run([pyexe, "-I", "-c", code, d, modname, fn_list],
                                    capture_output=True, text=True, encoding="utf-8", timeout=180,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                out = (cp.stdout or "").strip().splitlines()
                last = out[-1] if out else ""
                info = json.loads(last) if last.startswith("{") else {"ok": False, "raw": (cp.stderr or "")[-300:]}
                check("隔离导入 %s 并暴露公开函数" % cid, bool(info.get("ok")), info)
            except Exception as ex:
                check("隔离导入 %s 并暴露公开函数" % cid, False, ex)
        # rust-kernel：入口 exe 存在且为 PE
        d = installed_dirs.get("rust-kernel")
        if d:
            exe = os.path.join(d, "deepbuddy_kernel.exe")
            mz = False
            if os.path.isfile(exe):
                with open(exe, "rb") as f:
                    mz = f.read(2) == b"MZ"
            check("rust-kernel 入口 exe 存在且为 PE", mz, exe)
    finally:
        srv.stop()
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())