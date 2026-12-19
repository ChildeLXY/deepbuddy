# -*- coding: utf-8 -*-
"""browser-automation v1.3.0 组件验收测试。

覆盖：
1. 打包产物校验（zip/sha256/entry/component.json/文件数/体积/缓存残留）；
2. ComponentManager 本地安装链路（安装 → active_path → 完整性校验 → 门禁）；
3. 隔离子进程加载（剔除 site-packages，仅组件目录 + vendor）；
4. 真实 headless 浏览器交互：打开 → 提取文本 → 输入 → 点击 → 断言结果，含中文报错路径；
5. 不回归根目录 D:\\DeepBuddy\\browser_tools.py 原有公开函数。

纯脚本风格：main() 打印 "N passed, M failed"，退出码 0/1。
"""
import ast
import hashlib
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import components as comp  # noqa: E402

CID = "browser-automation"
VERSION = "1.3.0"
ENTRY = "browser_tools.py"
DIST = os.path.join(ROOT, "dist_components")
ZIP_PATH = os.path.join(DIST, "packages", "%s-%s.zip" % (CID, VERSION))
ENTRY_JSON = os.path.join(DIST, "entries", "%s.json" % CID)
SRC_DIR = os.path.join(ROOT, "component_src", CID)
ROOT_MODULE = os.path.join(ROOT, "browser_tools.py")
LOG_PATH = os.path.join(ROOT, "component_reports", "%s.tests.log" % CID)

OK, FAIL = [], []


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


# 子进程内执行的隔离浏览器用例：剔除 site-packages，仅靠组件目录 + vendor。
CHILD_CODE = r'''
import json, os, sys, tempfile, traceback
COMP = sys.argv[1]
VENDOR = os.path.join(COMP, "vendor")
kept = [p for p in sys.path if p and "site-packages" not in p]
sys.path = [COMP, VENDOR] + kept
os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(os.environ["LOCALAPPDATA"], "ms-playwright")
out = {"steps": {}, "checks": {}, "errors": [], "module_file": ""}
work = tempfile.mkdtemp(prefix="db_browser_test_")
try:
    import browser_tools as bt
    out["module_file"] = getattr(bt, "__file__", "")
    html = os.path.join(work, "page.html")
    with open(html, "w", encoding="utf-8") as f:
        f.write(
            "<!doctype html><html><head><meta charset='utf-8'><title>隔离测试页</title></head>"
            "<body><h1 id='title'>DeepBuddy 浏览器自动化测试</h1>"
            "<p id='msg'>原始文本</p>"
            "<input id='kw' type='text'>"
            "<button id='go'>提交</button>"
            "<script>document.getElementById('go').onclick=()=>{"
            "document.getElementById('msg').textContent='已输入:'+document.getElementById('kw').value;};"
            "</script></body></html>"
        )
    url = "file:///" + html.replace("\\", "/")
    r_open = bt.tool_browser_open({"url": url}, base_dir=work)
    out["steps"]["open"] = r_open
    r_ext = bt.tool_browser_extract({}, base_dir=work)
    out["steps"]["extract"] = r_ext
    r_type = bt.tool_browser_type({"text": "hello-deepbuddy", "selector": "#kw", "clear": True}, base_dir=work)
    out["steps"]["type"] = r_type
    r_click = bt.tool_browser_click({"selector": "#go"}, base_dir=work)
    out["steps"]["click"] = r_click
    r_msg = bt.tool_browser_extract({"selector": "#msg"}, base_dir=work)
    out["steps"]["msg"] = r_msg
    r_empty = bt.tool_browser_open({"url": ""}, base_dir=work)
    out["steps"]["empty"] = r_empty
    r_nosel = bt.tool_browser_click({}, base_dir=work)
    out["steps"]["nosel"] = r_nosel
    bt.tool_browser_close({}, base_dir=work)
    out["checks"] = {
        "open_title": "隔离测试页" in r_open,
        "extract_title": "DeepBuddy 浏览器自动化测试" in r_ext,
        "type": "已输入" in r_type,
        "click": "已点击" in r_click,
        "msg": "已输入:hello-deepbuddy" in r_msg,
        "empty_cn": "url 为空" in r_empty,
        "nosel_cn": ("selector" in r_nosel or "选择器" in r_nosel or "文字" in r_nosel),
        "module_isolated": COMP.lower() in out["module_file"].lower(),
    }
    out["ok"] = all(out["checks"].values())
except Exception:
    out["ok"] = False
    out["errors"].append(traceback.format_exc())
finally:
    try:
        bt.shutdown_browser()
    except Exception:
        pass
with open(sys.argv[2], "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False)
'''

ROOT_TOOLS = [
    "tool_browser_open", "tool_browser_click", "tool_browser_type", "tool_browser_extract",
    "tool_browser_screenshot", "tool_browser_download", "tool_browser_scroll",
    "tool_browser_press", "tool_browser_back", "tool_browser_forward", "tool_browser_tabs",
    "tool_browser_switch_tab", "tool_browser_wait", "tool_browser_close", "shutdown_browser",
]


def _public_funcs(path):
    """从源码 AST 提取模块级公开函数名。"""
    with open(path, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    return {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def main():
    # ============ 1. 打包产物校验 ============
    check("zip 存在", os.path.isfile(ZIP_PATH), ZIP_PATH)
    check("entry json 存在", os.path.isfile(ENTRY_JSON), ENTRY_JSON)
    if not (os.path.isfile(ZIP_PATH) and os.path.isfile(ENTRY_JSON)):
        print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
        return 1

    with open(ENTRY_JSON, "r", encoding="utf-8") as f:
        entry = json.load(f)

    real_size = os.path.getsize(ZIP_PATH)
    real_sha = sha256_file(ZIP_PATH)
    check("entry size 与 zip 一致", int(entry.get("size") or 0) == real_size,
          "%s vs %s" % (entry.get("size"), real_size))
    check("entry sha256 与 zip 一致", str(entry.get("sha256") or "") == real_sha,
          "%s vs %s" % (entry.get("sha256"), real_sha))
    check("entry id/version/entry 正确",
          entry.get("id") == CID and entry.get("version") == VERSION and entry.get("entry") == ENTRY,
          entry)
    check("权限包含 browser.control / network.access",
          set(["browser.control", "network.access"]).issubset(set(entry.get("permissions") or [])),
          entry.get("permissions"))
    check("分类为 browser、min_app 1.5.0",
          entry.get("category") == "browser" and str(entry.get("min_app")) == "1.5.0",
          (entry.get("category"), entry.get("min_app")))
    check("zip 体积 ≤ 250MB 硬上限", real_size <= 250 * 1024 * 1024,
          "%.2f MB" % (real_size / 1024 / 1024))
    check("zip 体积 ≤ 150MB 目标", real_size <= 150 * 1024 * 1024,
          "%.2f MB" % (real_size / 1024 / 1024))

    with zipfile.ZipFile(ZIP_PATH) as zf:
        names = zf.namelist()
        check("zip 含入口文件", ENTRY in names, ENTRY)
        check("zip 含 component.json", "component.json" in names)
        bad = [n for n in names if "__pycache__" in n or n.endswith((".pyc", ".pyo"))
               or n.endswith(".dist-info")]
        check("zip 无 __pycache__/pyc/dist-info", not bad, bad[:5])
        check("zip 文件数 < 20000", len(names) < 20000, len(names))
        unpacked = sum(i.file_size for i in zf.infolist())
        check("解压后体积 < 2GB", unpacked < 2 * 1024 * 1024 * 1024,
              "%.2f MB" % (unpacked / 1024 / 1024))
        if "component.json" in names:
            meta = json.loads(zf.read("component.json").decode("utf-8"))
            check("component.json id/version 匹配",
                  meta.get("id") == CID and meta.get("version") == VERSION, meta)
        if ENTRY in names:
            src = zf.read(ENTRY).decode("utf-8")
            check("入口含 sys.path 自举", "vendor" in src and "sys.path" in src)

    # ============ 2. ComponentManager 本地安装链路 ============
    import http.server
    import socketserver
    import threading

    tmp = tempfile.mkdtemp(prefix="db_browser_comp_")
    installed_dir = None

    class _Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

    httpd = socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0),
        lambda *a: _Quiet(*a, directory=DIST))
    httpd_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    httpd_thread.start()
    local_url = "http://127.0.0.1:%d/" % httpd.server_address[1]
    try:
        mgr = comp.ComponentManager(root=os.path.join(tmp, "components"), app_version="1.5.0-preview",
                                    sources=[{"id": "local", "name": "本地", "url": local_url,
                                              "enabled": True}],
                                    timeout=15.0)
        # 注入本地目录条目（不依赖远程签名索引；包体从本地 HTTP 服务读取）
        local_entry = dict(entry)
        local_entry["urls"] = ["packages/%s-%s.zip" % (CID, VERSION)]
        local_entry["size"] = real_size
        local_entry["sha256"] = real_sha
        mgr._index = {"components": [local_entry]}

        res = mgr.install(CID)
        check("安装组件成功", res.get("ok") is True, res)
        installed_dir = mgr.active_path(CID)
        check("active_path 指向已安装版本目录", bool(installed_dir) and os.path.isdir(installed_dir),
              installed_dir)
        if installed_dir:
            check("active_path 版本号正确", installed_dir.endswith(os.path.join(CID, VERSION)),
                  installed_dir)
        integ = mgr.verify_integrity(CID)
        check("安装后完整性校验通过", integ.get("ok") is True, integ)
        gate = mgr.gate(CID)
        check("gate 返回已安装且启用", gate.get("ok") is True and gate.get("installed") is True
              and gate.get("enabled") is True, gate)
        ver = mgr.installed_version(CID)
        check("installed_version 为 1.3.0", ver == VERSION, ver)

        # ============ 3+4. 隔离子进程加载 + 真实 headless 交互 ============
        browsers_path = os.path.join(os.environ["LOCALAPPDATA"], "ms-playwright")
        browser_available = os.path.isdir(browsers_path)
        if not browser_available:
            check("本机存在已安装浏览器目录（降级：未做真实交互）", False, browsers_path)
        else:
            child_dir = os.path.join(tmp, "child")
            os.makedirs(child_dir, exist_ok=True)
            child_py = os.path.join(child_dir, "_child_runner.py")
            result_json = os.path.join(child_dir, "result.json")
            with open(child_py, "w", encoding="utf-8") as f:
                f.write(CHILD_CODE)
            env = dict(os.environ)
            env["PLAYWRIGHT_BROWSERS_PATH"] = browsers_path
            try:
                proc = subprocess.run(
                    [sys.executable, child_py, installed_dir, result_json],
                    capture_output=True, text=True, encoding="utf-8", timeout=180,
                    env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if os.path.isfile(result_json):
                    with open(result_json, "r", encoding="utf-8") as f:
                        info = json.load(f)
                else:
                    info = {"ok": False, "errors": [(proc.stderr or proc.stdout or "")[-400:]],
                            "steps": {}, "checks": {}}
                check("隔离子进程成功导入入口模块", info.get("ok") or info.get("module_file"),
                      info.get("errors"))
                for cname, cval in (info.get("checks") or {}).items():
                    check("隔离交互：%s" % cname, bool(cval), info.get("steps"))
                if info.get("errors"):
                    check("子进程无未捕获异常", False, info["errors"][-1][-300:])
            except subprocess.TimeoutExpired:
                check("隔离子进程浏览器用例在 180s 内完成", False, "超时")
            except Exception as ex:
                check("隔离子进程浏览器用例执行", False, ex)

        # 无残留浏览器/驱动进程：只统计 node/chrome 进程，命令行引用安装目录
        # （驱动 Node 的 cli.js 位于组件目录；排除本检查脚本自身的 powershell 进程）
        try:
            esc = installed_dir.replace("'", "''")
            ps_cmd = (
                "Get-CimInstance Win32_Process | Where-Object { "
                "($_.Name -eq 'node.exe' -or $_.Name -eq 'chrome.exe' -or "
                "$_.Name -eq 'chrome-headless-shell.exe') -and $_.CommandLine -like '*%s*' } | "
                "Select-Object ProcessId,Name | Format-Table -AutoSize | Out-String") % esc
            rv = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            rows = [x.strip() for x in (rv.stdout or "").splitlines() if x.strip()]
            pids = [x.split()[0] for x in rows if x.split()[0].isdigit()]
            check("测试结束无残留浏览器/驱动进程", not pids, rows)
        except Exception as ex:
            check("进程残留检查可用", False, ex)
    finally:
        try:
            httpd.shutdown()
            httpd.server_close()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    # ============ 5. 不回归根目录模块 ============
    check("根目录 browser_tools.py 存在", os.path.isfile(ROOT_MODULE), ROOT_MODULE)
    if os.path.isfile(ROOT_MODULE):
        root_funcs = _public_funcs(ROOT_MODULE)
        missing = [f for f in ROOT_TOOLS if f not in root_funcs]
        check("根目录公开函数齐全", not missing, missing)
        # 组件副本保留全部根目录函数
        comp_copy = os.path.join(SRC_DIR, ENTRY)
        copy_funcs = _public_funcs(comp_copy)
        missing_copy = [f for f in ROOT_TOOLS if f not in copy_funcs]
        check("组件副本保留全部公开函数", not missing_copy, missing_copy)
        # 签名核对：工具入口均为 (args, base_dir=None)
        sys.path.insert(0, ROOT)
        import browser_tools as root_bt  # noqa: E402
        sig_bad = []
        for f in ROOT_TOOLS:
            if f == "shutdown_browser":
                continue
            fn = getattr(root_bt, f, None)
            if not fn:
                sig_bad.append(f + "(缺失)")
                continue
            params = list(inspect.signature(fn).parameters.keys())
            if params != ["args", "base_dir"]:
                sig_bad.append("%s=%s" % (f, params))
        check("工具入口签名为 (args, base_dir=None)", not sig_bad, sig_bad)
        shutdown_sig = list(inspect.signature(root_bt.shutdown_browser).parameters.keys())
        check("shutdown_browser 无参签名", shutdown_sig == [], shutdown_sig)

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
