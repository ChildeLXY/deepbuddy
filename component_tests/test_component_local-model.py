# -*- coding: utf-8 -*-
"""local-model（本地模型引擎 v1.2.0）组件验收测试。

覆盖：
  1. 打包产物校验（zip / sha256 / component.json / 入口 / 体积 / 无 pycache）
  2. ComponentManager 本地安装链路（active_path / verify_integrity / gate）
  3. 隔离加载（剔除 site-packages，只靠组件目录 + vendor + runtime 导入）
  4. 公开 API 真实调用（runtime_info / scan_gguf / 错误路径 / status / stop）
  5. 不回归：根目录副本与组件副本一致、可导入

纯脚本风格对齐 test_components.py：main() 打印 “N passed, M failed”，退出码 0/1。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEEP_DIR = os.path.dirname(HERE)
sys.path.insert(0, DEEP_DIR)
import components as comp  # noqa: E402

COMP_ID = "local-model"
COMP_VERSION = "1.2.0"
ENTRY = "llama_runtime.py"
SRC_DIR = os.path.join(DEEP_DIR, "component_src", COMP_ID)
ZIP_PATH = os.path.join(DEEP_DIR, "dist_components", "packages",
                         "%s-%s.zip" % (COMP_ID, COMP_VERSION))
ENTRY_JSON = os.path.join(DEEP_DIR, "dist_components", "entries",
                         "%s.json" % COMP_ID)
ROOT_MODULE = os.path.join(DEEP_DIR, "llama_runtime.py")

MAX_FILES = 20000
MAX_UNPACKED = 2 * 1024 * 1024 * 1024

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name +
          (("  -> " + str(detail)) if (detail and not cond) else ""))


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(262144)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# 子进程隔离加载 + 功能调用脚本（经环境变量传入组件目录）。
CHILD_CODE = r'''
import hashlib, json, os, shutil, sys, tempfile
base = os.environ["DB_COMPONENT_DIR"]
vendor = os.path.join(base, "vendor")
runtime = os.path.join(base, "runtime")
# 剔除 venv site-packages，只保留组件目录与标准库路径
sys.path = [base, vendor, runtime] + [
    p for p in sys.path if p and "site-packages" not in p]
import llama_runtime as rt

report = {}

info = rt.runtime_info()
report["info"] = info
assert info["available"] is True, "runtime_info 应可用"
assert info["source"] in ("bundled", "config", "system"), info["source"]
assert info["exe"] and os.path.isfile(info["exe"]), info["exe"]

# scan_gguf：造临时假模型，跳过 mmproj
tmp = tempfile.mkdtemp(prefix="db_lm_scan_")
try:
    with open(os.path.join(tmp, "chat-model.gguf"), "wb") as f:
        f.write(b"GGUF" + b"0" * 64)
    with open(os.path.join(tmp, "mmproj-vision.gguf"), "wb") as f:
        f.write(b"GGUF" + b"0" * 32)
    res = rt.scan_gguf(roots=[tmp])
    names = [x["name"] for x in res]
    report["scan_names"] = names
    assert "chat-model.gguf" in names, names
    assert "mmproj-vision.gguf" not in names, names

    # 错误路径 1：模型不存在
    err1 = rt.start_server(os.path.join(tmp, "missing.gguf"))
    report["err_missing"] = err1
    assert err1["ok"] is False and err1["error"], err1
    # 错误路径 2：不是 .gguf
    fake = os.path.join(tmp, "fake.bin")
    with open(fake, "wb") as f:
        f.write(b"x")
    err2 = rt.start_server(fake)
    report["err_bad_ext"] = err2
    assert err2["ok"] is False and "gguf" in err2["error"], err2

    # 没有残留进程；stop 空实例应安全返回
    st = rt.status()
    report["status"] = st
    assert st["owned"] is False and st["running"] is False, st
    stop = rt.stop_server()
    report["stop"] = stop
    assert stop["ok"] is True, stop
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("DB_LM_REPORT " + json.dumps(report, ensure_ascii=False))
'''


def main():
    tmp = tempfile.mkdtemp(prefix="db_local_model_test_")
    try:
        # ---------- 1. 打包产物校验 ----------
        check("zip 产物存在", os.path.isfile(ZIP_PATH), ZIP_PATH)
        if not os.path.isfile(ZIP_PATH):
            raise SystemExit(1)

        with open(ENTRY_JSON, "r", encoding="utf-8") as f:
            entry = json.load(f)
        check("entry json 记录 id 正确", entry.get("id") == COMP_ID, entry)
        check("entry json 记录版本正确", entry.get("version") == COMP_VERSION, entry)
        check("entry json 入口正确", entry.get("entry") == ENTRY, entry)

        zip_sha = _sha256_file(ZIP_PATH)
        check("zip sha256 与 entry json 一致", zip_sha == entry.get("sha256"),
              "zip=%s entry=%s" % (zip_sha[:16], str(entry.get("sha256"))[:16]))

        names, unpacked = [], 0
        bad_pyc = []
        with zipfile.ZipFile(ZIP_PATH, "r") as zf:
            for zi in zf.infolist():
                if zi.is_dir():
                    continue
                names.append(zi.filename)
                unpacked += zi.file_size
                if "__pycache__" in zi.filename or zi.filename.endswith((".pyc", ".pyo")):
                    bad_pyc.append(zi.filename)

        check("component.json 已打包", "component.json" in names)
        check("入口文件已打包", ENTRY in names)
        check("包内无 __pycache__ / *.pyc", not bad_pyc, bad_pyc)
        check("文件数在限制内（<20000）", len(names) < MAX_FILES, len(names))
        check("解压大小在限制内（<2GB）", unpacked < MAX_UNPACKED, unpacked)
        check("压缩包体积 ≤150MB", os.path.getsize(ZIP_PATH) <= 150 * 1024 * 1024,
              os.path.getsize(ZIP_PATH))

        with zipfile.ZipFile(ZIP_PATH, "r") as zf:
            meta = json.loads(zf.read("component.json").decode("utf-8"))
        check("包内 component.json id 匹配", meta.get("id") == COMP_ID, meta)
        check("包内 component.json 版本匹配", meta.get("version") == COMP_VERSION, meta)
        check("包内 component.json 入口匹配", meta.get("entry") == ENTRY, meta)

        # ---------- 2. ComponentManager 本地安装链路 ----------
        mgr_root = os.path.join(tmp, "mgr")
        mgr = comp.ComponentManager(root=mgr_root, app_version="1.5.0")
        norm = comp._norm_entry(entry)
        mgr._index = {"schema": 1, "generated_at": "2026-12-18T00:00:00Z",
                      "components": [norm]}
        # 预放缓存包，避免联网下载；install 会复用并做完整性校验
        cache_zip = os.path.join(mgr.cache_dir, norm["sha256"] + ".zip")
        shutil.copy2(ZIP_PATH, cache_zip)

        res = mgr.install(COMP_ID)
        check("本地安装成功", res.get("ok") is True, res)
        vdir = os.path.join(mgr.packages_dir, COMP_ID, COMP_VERSION)
        check("active_path 指向版本目录", mgr.active_path(COMP_ID) == vdir,
              mgr.active_path(COMP_ID))
        check("已安装版本正确", mgr.installed_version(COMP_ID) == COMP_VERSION,
              mgr.installed_version(COMP_ID))
        integ = mgr.verify_integrity(COMP_ID)
        check("完整性校验通过", integ.get("ok") is True, integ)
        gate = mgr.gate(COMP_ID)
        check("门禁放行（已安装）", gate.get("ok") is True and gate.get("installed") is True,
              gate)
        check("安装后入口文件存在", os.path.isfile(os.path.join(vdir, ENTRY)))

        # ---------- 3. 隔离加载 + 4. 真实功能调用（子进程） ----------
        ex_dir = os.path.join(tmp, "extracted")
        comp._safe_extract(ZIP_PATH, ex_dir)
        env = dict(os.environ)
        env["DB_COMPONENT_DIR"] = ex_dir
        # 不继承可能干扰的站点包；子进程内会再剔除 site-packages
        flags = 0x08000000 if os.name == "nt" else 0
        proc = subprocess.run(
            [sys.executable, "-c", CHILD_CODE],
            capture_output=True, text=True, env=env, timeout=60,
            creationflags=flags)
        check("隔离子进程退出码 0", proc.returncode == 0,
              "stderr=%s" % proc.stderr[-400:])

        report = {}
        for line in proc.stdout.splitlines():
            if line.startswith("DB_LM_REPORT "):
                report = json.loads(line[len("DB_LM_REPORT "):])
        check("子进程返回功能报告", bool(report), proc.stdout[-300:])

        info = report.get("info", {})
        check("隔离环境 runtime_info 可用", info.get("available") is True, info)
        check("隔离环境识别到随包运行时", info.get("source") == "bundled", info)
        check("隔离环境 exe 路径存在", bool(info.get("exe")) and os.path.isfile(info.get("exe", "")))
        names_scan = report.get("scan_names", [])
        check("scan_gguf 找到假模型", "chat-model.gguf" in names_scan, names_scan)
        check("scan_gguf 跳过 mmproj", "mmproj-vision.gguf" not in names_scan, names_scan)
        check("不存在模型返回中文错误",
              report.get("err_missing", {}).get("ok") is False and
              bool(report.get("err_missing", {}).get("error")), report.get("err_missing"))
        check("非 gguf 返回中文错误",
              report.get("err_bad_ext", {}).get("ok") is False and
              "gguf" in report.get("err_bad_ext", {}).get("error", ""),
              report.get("err_bad_ext"))
        check("错误路径无残留进程",
              report.get("status", {}).get("owned") is False and
              report.get("status", {}).get("running") is False, report.get("status"))
        check("stop_server 安全返回", report.get("stop", {}).get("ok") is True,
              report.get("stop"))

        # ---------- 5. 不回归：根目录副本一致、可导入 ----------
        check("根目录副本存在", os.path.isfile(ROOT_MODULE), ROOT_MODULE)
        if os.path.isfile(ROOT_MODULE):
            root_sha = _sha256_file(ROOT_MODULE)
            src_sha = _sha256_file(os.path.join(SRC_DIR, ENTRY))
            check("根副本与组件副本一致", root_sha == src_sha,
                  "root=%s src=%s" % (root_sha[:12], src_sha[:12]))

        # 组件模块在主进程可导入且公开 API 齐全
        sys.path.insert(0, SRC_DIR)
        import llama_runtime as rt  # noqa: E402
        for fn in ("runtime_dir", "find_exe", "runtime_info", "scan_gguf",
                   "start_server", "stop_server", "status"):
            check("公开 API 存在：%s" % fn, callable(getattr(rt, fn, None)))

    except SystemExit:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("测试主流程未抛异常", False, e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
