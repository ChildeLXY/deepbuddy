# -*- coding: utf-8 -*-
"""office-docs 组件测试：打包产物校验、本地安装链路、隔离加载、真实读写、不回归。"""
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEEP = os.path.dirname(HERE)
sys.path.insert(0, DEEP)

import components as comp  # noqa: E402

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


COMP_ID = "office-docs"
VERSION = "1.0.0"
ZIP_PATH = os.path.join(DEEP, "dist_components", "packages", "office-docs-1.0.0.zip")
ENTRY_JSON = os.path.join(DEEP, "dist_components", "entries", "office-docs.json")
SRC_DIR = os.path.join(DEEP, "component_src", "office-docs")
ROOT_COPY = os.path.join(DEEP, "office_tools.py")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(262144)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def load_entry():
    with open(ENTRY_JSON, "r", encoding="utf-8") as f:
        return json.load(f)


# ------------------------------------------------------------ 子进程隔离运行器
RUNNER_SRC = r'''
# -*- coding: utf-8 -*-
"""隔离环境运行器：只保留标准库 + 组件目录 + vendor，然后真实调用组件 API。"""
import json
import os
import sys
import sysconfig

comp_dir = os.path.dirname(os.path.abspath(__file__))
vendor_dir = os.path.join(comp_dir, "vendor")

# 剔除 site-packages / 外部 python-packages，只留标准库
stdlib = sysconfig.get_paths()["stdlib"]
keep = []
for p in list(sys.path):
    if not p:
        continue
    ap = os.path.abspath(p)
    if "site-packages" in ap or "python-packages" in ap:
        continue
    if ap.startswith(stdlib) or ap.endswith(".zip") or "DLLs" in ap:
        keep.append(p)
sys.path[:] = [comp_dir, vendor_dir] + keep

import office_tools as o  # noqa: E402

work = sys.argv[1]
os.makedirs(work, exist_ok=True)
out = {"ok": True}

# 1. 新建 docx
r1 = o.write_docx({
    "path": "t.docx", "title": "季度报告",
    "sections": [{"heading": "概述", "paras": ["正文一段"], "bullets": ["要点甲", "要点乙"]}],
}, work)
out["docx_write"] = r1
out["docx_read"] = o.read_docx(os.path.join(work, "t.docx"))

# 2. 追加 docx
r2 = o.append_docx({"path": "t.docx", "title": "追加小节", "paras": ["追加正文"]}, work)
out["append_write"] = r2
out["append_read"] = o.read_docx(os.path.join(work, "t.docx"))

# 3. PPTX
r3 = o.write_pptx({"path": "t.pptx", "title": "产品汇报",
                   "slides": [{"title": "第一页", "bullets": ["A项", "B项"]}]}, work)
out["pptx_write"] = r3
out["pptx_read"] = o.read_pptx(os.path.join(work, "t.pptx"))

# 4. XLSX
r4 = o.write_xlsx({"path": "t.xlsx", "sheets": [
    {"name": "数据", "headers": ["项目", "数值"], "rows": [["收入", 100], ["成本", 60]]}]}, work)
out["xlsx_write"] = r4
out["xlsx_read"] = o.read_xlsx(os.path.join(work, "t.xlsx"))

# 5. 错误路径
out["err_empty_docx"] = o.write_docx({"path": "e.docx"}, work)
out["err_no_path"] = o.write_docx({}, work)
out["err_empty_xlsx"] = o.write_xlsx({"path": "e.xlsx"}, work)
out["err_read_missing"] = o.read_docx(os.path.join(work, "nope.docx"))

# 包结构核对
import zipfile
for key, fn in (("docx", "t.docx"), ("pptx", "t.pptx"), ("xlsx", "t.xlsx")):
    with zipfile.ZipFile(os.path.join(work, fn)) as z:
        out[key + "_namelist"] = z.namelist()

print("===RESULT_JSON===")
print(json.dumps(out, ensure_ascii=False))
'''


def run_isolated(extracted_dir, workdir):
    runner = os.path.join(extracted_dir, "_isolated_runner.py")
    with open(runner, "w", encoding="utf-8") as f:
        f.write(RUNNER_SRC)
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [sys.executable, runner, workdir],
        capture_output=True, text=True, env=env, timeout=120, check=False)
    if proc.returncode != 0:
        return {"ok": False, "stderr": proc.stderr, "stdout": proc.stdout}
    m = re.search(r"===RESULT_JSON===\s*(\{.*\})", proc.stdout, re.S)
    if not m:
        return {"ok": False, "stderr": proc.stderr, "stdout": proc.stdout}
    return json.loads(m.group(1))


def main():
    tmp = tempfile.mkdtemp(prefix="db_office_docs_")
    try:
        # ============ 1. 打包产物校验 ============
        check("zip 包存在", os.path.isfile(ZIP_PATH), ZIP_PATH)
        entry = load_entry()
        check("entry json id/version 正确",
              entry["id"] == COMP_ID and entry["version"] == VERSION, entry)
        check("entry 权限/分类/最低版本",
              entry["permissions"] == ["file.read", "file.write"]
              and entry["category"] == "office" and entry["min_app"] == "1.5.0", entry)
        check("zip 大小与 entry 一致", entry["size"] == os.path.getsize(ZIP_PATH),
              (entry["size"], os.path.getsize(ZIP_PATH)))
        check("zip sha256 与 entry 一致", entry["sha256"] == sha256_file(ZIP_PATH),
              (entry["sha256"], sha256_file(ZIP_PATH)))

        with zipfile.ZipFile(ZIP_PATH) as z:
            names = z.namelist()
            meta = json.loads(z.read("component.json").decode("utf-8"))
            entry_file = entry["entry"]
        check("包内 component.json id/version 匹配",
              meta["id"] == COMP_ID and meta["version"] == VERSION, meta)
        check("入口文件在包内", entry_file in names, entry_file)
        check("无 __pycache__ / *.pyc / *.pyo",
              not any("__pycache__" in n or n.endswith((".pyc", ".pyo")) for n in names),
              [n for n in names if "__pycache__" in n or n.endswith((".pyc", ".pyo"))][:5])
        check("文件数 < 20000 且解压体积 < 2GB",
              len(names) < 20000, "files=%d" % len(names))
        unpacked = 0
        with zipfile.ZipFile(ZIP_PATH) as z:
            for i in z.infolist():
                unpacked += i.file_size
        check("解压后体积 < 2GB", unpacked < 2 * 1024 ** 3, "bytes=%d" % unpacked)
        check("vendor 关键依赖在包内",
              all(any(n.startswith("vendor/" + p + "/") for n in names)
                  for p in ("docx", "pptx", "lxml", "PIL", "xlsxwriter")))

        # ============ 2. ComponentManager 本地安装链路（本地 HTTP 服务供包） ============
        root = os.path.join(tmp, "mgr")
        zip_bytes = open(ZIP_PATH, "rb").read()

        class _H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.split("?")[0] == "/office-docs-1.0.0.zip":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:%d/" % srv.server_address[1]
        try:
            mgr = comp.ComponentManager(
                root=root, app_version="1.5.0",
                sources=[{"id": "local", "name": "本地测试源", "url": base, "enabled": True}],
                timeout=8.0)
            cat_entry = dict(entry)
            cat_entry["urls"] = ["office-docs-1.0.0.zip"]
            mgr._index = {"schema": 1, "components": [cat_entry]}

            res = mgr.install(COMP_ID)
            check("本地 zip 安装成功", res.get("ok") is True, res)
            vdir = os.path.join(root, "packages", COMP_ID, VERSION)
            check("active_path 指向版本目录", mgr.active_path(COMP_ID) == vdir,
                  mgr.active_path(COMP_ID))
            check("installed_version 正确", mgr.installed_version(COMP_ID) == VERSION)
            integ = mgr.verify_integrity(COMP_ID)
            check("完整性校验通过", integ.get("ok") is True, integ)
            gate = mgr.gate(COMP_ID)
            check("门禁放行已安装组件", gate.get("ok") and gate.get("installed") is True
                  and gate.get("bundled") is False, gate)
            check("安装目录含入口与 vendor",
                  os.path.isfile(os.path.join(vdir, "office_tools.py"))
                  and os.path.isdir(os.path.join(vdir, "vendor")))
        finally:
            srv.shutdown()
            srv.server_close()

        # ============ 3+4. 隔离加载与真实读写 ============
        extracted = os.path.join(tmp, "extracted")
        with zipfile.ZipFile(ZIP_PATH) as z:
            z.extractall(extracted)
        work = os.path.join(tmp, "work")
        result = run_isolated(extracted, work)
        check("隔离子进程成功导入并运行", result.get("ok") is True,
              result.get("stderr") or result.get("stdout"))

        if result.get("ok"):
            d = result["docx_read"]
            check("docx 读回含标题与要点",
                  d.get("ok") and "季度报告" in d["paragraphs"] and "要点甲" in d["paragraphs"]
                  and "要点乙" in d["paragraphs"], d)
            ap = result["append_read"]
            check("docx 追加内容读回",
                  ap.get("ok") and "追加小节" in ap["paragraphs"] and "追加正文" in ap["paragraphs"], ap)
            check("docx 包结构合法", "word/document.xml" in result["docx_namelist"])

            p = result["pptx_read"]
            check("pptx 读回标题与要点",
                  p.get("ok") and any("第一页" in t for s in p["slides"] for t in s["texts"])
                  and any("A项" in t for s in p["slides"] for t in s["texts"]), p)
            check("pptx 包结构含 ppt/", any(n.startswith("ppt/") for n in result["pptx_namelist"]))

            x = result["xlsx_read"]
            check("xlsx 读回表头与单元格",
                  x.get("ok") and x["sheets"][0]["rows"][0] == ["项目", "数值"]
                  and x["sheets"][0]["rows"][1] == ["收入", "100"], x)
            check("xlsx 包结构含 xl/", any(n.startswith("xl/") for n in result["xlsx_namelist"]))

            check("docx 空内容中文报错", "缺少内容" in result["err_empty_docx"], result["err_empty_docx"])
            check("docx 缺路径中文报错", "缺少 path" in result["err_no_path"], result["err_no_path"])
            check("xlsx 空内容中文报错", "缺少内容" in result["err_empty_xlsx"], result["err_empty_xlsx"])
            check("读取缺失文件中文报错",
                  result["err_read_missing"].get("ok") is False and "不存在" in result["err_read_missing"]["error"],
                  result["err_read_missing"])

        # ============ 5. 不回归 ============
        root_bytes = open(ROOT_COPY, "rb").read()
        comp_bytes = open(os.path.join(SRC_DIR, "office_tools.py"), "rb").read()
        check("根目录副本与组件副本字节一致", root_bytes == comp_bytes)

        deep_src = open(os.path.join(DEEP, "deepbuddy.py"), "r", encoding="utf-8").read()
        media_src = open(os.path.join(DEEP, "media_tools.py"), "r", encoding="utf-8").read()
        check("deepbuddy.py 原有 Word/PPT 工具入口未被破坏",
              all(k in deep_src for k in ("def tool_write_docx", "def tool_append_docx",
                                          "def tool_write_pptx")))
        check("media_tools.write_pptx 原有实现未被破坏", "def write_pptx" in media_src)
        check("deepbuddy PPT 入口优先走 office_tools、回退 media_tools",
              '_mod_callable(office_tools, "write_pptx")' in deep_src
              and '_mod_callable(media_tools, "write_pptx")' in deep_src)

        # 主环境可直接 import 根目录副本（不拉起 GUI）
        sys.path.insert(0, DEEP)
        import office_tools as root_mod  # noqa: E402
        check("主环境 import 根目录 office_tools 成功",
              hasattr(root_mod, "write_docx") and hasattr(root_mod, "read_xlsx"))

        shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("测试主流程未抛异常", False, e)

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
