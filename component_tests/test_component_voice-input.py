# -*- coding: utf-8 -*-
"""voice-input（离线语音识别 v1.1.0）组件验收测试。

覆盖：
  1. 打包产物校验（zip / sha256 / component.json / 入口 / 权限 / 体积 / 无 pycache）
  2. ComponentManager 本地安装链路（active_path / verify_integrity / gate）
  3. 隔离加载（剔除 site-packages，只靠组件目录 + vendor 导入）
  4. 公开 API 真实调用（正常不可达路径 + 错误路径：未录音就停、静音、模型缺失）
  5. 不回归：根目录 voice_input.py 公开函数签名与组件副本一致

纯脚本风格对齐 test_components.py：main() 打印 “N passed, M failed”，退出码 0/1。
"""
import hashlib
import importlib.util
import inspect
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

COMP_ID = "voice-input"
COMP_VERSION = "1.1.0"
ENTRY = "voice_input.py"
SRC_DIR = os.path.join(DEEP_DIR, "component_src", COMP_ID)
ZIP_PATH = os.path.join(DEEP_DIR, "dist_components", "packages",
                         "%s-%s.zip" % (COMP_ID, COMP_VERSION))
ENTRY_JSON = os.path.join(DEEP_DIR, "dist_components", "entries",
                         "%s.json" % COMP_ID)
ROOT_MODULE = os.path.join(DEEP_DIR, "voice_input.py")
LOG_PATH = os.path.join(DEEP_DIR, "component_reports", "voice-input.tests.log")

MAX_FILES = 20000
MAX_UNPACKED = 2 * 1024 * 1024 * 1024
MAX_ZIP = 150 * 1024 * 1024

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
import importlib.util, json, os, sys
import numpy as np

base = os.environ["DB_COMPONENT_DIR"]
vendor = os.path.join(base, "vendor")
# 剔除 venv site-packages，只保留组件目录、vendor 与标准库路径
sys.path = [base, vendor] + [p for p in sys.path if p and "site-packages" not in p]

# vendor 内第三方依赖必须可独立导入
import faster_whisper, sounddevice, av, tokenizers, ctranslate2, huggingface_hub  # noqa

spec = importlib.util.spec_from_file_location("voice_input", os.path.join(base, "voice_input.py"))
vi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vi)

report = {"api": {}, "calls": {}, "imports": {}}
for n in ("start_recording", "stop_and_transcribe", "cancel_recording",
          "transcribe_array", "transcribe_file", "is_recording", "resolve_model_dir"):
    report["api"][n] = callable(getattr(vi, n, None))
report["imports"] = {
    "faster_whisper": getattr(faster_whisper, "__version__", "?"),
    "ctranslate2": ctranslate2.__version__,
    "tokenizers": getattr(tokenizers, "__version__", "?"),
    "numpy": np.__version__,
    "av": av.__version__,
    "huggingface_hub": huggingface_hub.__version__,
}

# 错误路径 1：未开始录音就停止
report["calls"]["stop_before_start"] = vi.stop_and_transcribe()
# 空闲取消录音应安全返回
report["calls"]["cancel_idle"] = vi.cancel_recording()
# 错误路径 2：静音音频
report["calls"]["silent_audio"] = vi.transcribe_array(
    np.zeros(16000, dtype=np.float32), 16000)

# 错误路径 3：模型目录缺失（屏蔽本地解析结果，走“未找到模型”分支）
vi.resolve_model_dir = lambda explicit="": ""
try:
    vi._get_model("")
    report["calls"]["missing_model"] = {"ok": False, "error": "未抛出异常"}
except Exception as e:
    report["calls"]["missing_model"] = {"ok": False, "error": str(e)}
# 非静音音频但无模型：transcribe_array 返回可读中文错误
report["calls"]["missing_model_array"] = vi.transcribe_array(
    np.ones(16000, dtype=np.float32) * 0.5, 16000, model_dir="")

print("DB_VI_REPORT " + json.dumps(report, ensure_ascii=False))
'''


def _load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    tmp = tempfile.mkdtemp(prefix="db_voice_input_test_")
    tee = _Tee(LOG_PATH)
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = tee, tee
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
        check("entry json 分类正确", entry.get("category") == "audio", entry)
        check("entry json 最低应用版本正确", entry.get("min_app") == "1.5.0", entry)
        check("entry json 权限正确",
              entry.get("permissions") == ["audio.capture", "model.infer"], entry)

        zip_sha = _sha256_file(ZIP_PATH)
        check("zip sha256 与 entry json 一致", zip_sha == entry.get("sha256"),
              "zip=%s entry=%s" % (zip_sha[:16], str(entry.get("sha256"))[:16]))
        check("zip 大小与 entry json 一致",
              os.path.getsize(ZIP_PATH) == entry.get("size"),
              (os.path.getsize(ZIP_PATH), entry.get("size")))

        names, unpacked, bad_pyc = [], 0, []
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
        check("包内无 __pycache__ / *.pyc", not bad_pyc, bad_pyc[:5])
        check("文件数在限制内（<20000）", len(names) < MAX_FILES, len(names))
        check("解压大小在限制内（<2GB）", unpacked < MAX_UNPACKED, unpacked)
        check("压缩包体积 ≤150MB", os.path.getsize(ZIP_PATH) <= MAX_ZIP,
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
        # 预放缓存包，避免联网下载；install 会复用并做 SHA256 / 完整性校验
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
        check("安装后 vendor 依赖落地",
              os.path.isdir(os.path.join(vdir, "vendor", "faster_whisper")))

        # ---------- 3. 隔离加载 + 4. 真实功能调用（子进程） ----------
        ex_dir = os.path.join(tmp, "extracted")
        comp._safe_extract(ZIP_PATH, ex_dir)
        env = dict(os.environ)
        env["DB_COMPONENT_DIR"] = ex_dir
        flags = 0x08000000 if os.name == "nt" else 0
        proc = subprocess.run(
            [sys.executable, "-c", CHILD_CODE],
            capture_output=True, text=True, env=env, timeout=120,
            creationflags=flags)
        check("隔离子进程退出码 0", proc.returncode == 0,
              "stderr=%s" % proc.stderr[-400:])

        report = {}
        for line in proc.stdout.splitlines():
            if line.startswith("DB_VI_REPORT "):
                report = json.loads(line[len("DB_VI_REPORT "):])
        check("子进程返回功能报告", bool(report), proc.stdout[-300:])

        api = report.get("api", {})
        for fn in ("start_recording", "stop_and_transcribe", "cancel_recording",
                   "transcribe_array", "transcribe_file", "is_recording", "resolve_model_dir"):
            check("隔离环境公开 API 存在：%s" % fn, api.get(fn) is True, api)

        imp = report.get("imports", {})
        check("隔离环境 vendor 第三方依赖可导入",
              bool(imp.get("faster_whisper")) and bool(imp.get("ctranslate2"))
              and bool(imp.get("numpy")) and bool(imp.get("av")), imp)

        calls = report.get("calls", {})
        stop_before = calls.get("stop_before_start", {})
        check("未录音就停止返回中文错误",
              stop_before.get("ok") is False and bool(stop_before.get("error")),
              stop_before)
        check("空闲取消录音安全返回", calls.get("cancel_idle", {}).get("ok") is True,
              calls.get("cancel_idle"))
        silent = calls.get("silent_audio", {})
        check("静音音频返回中文错误",
              silent.get("ok") is False and bool(silent.get("error")), silent)
        missing = calls.get("missing_model", {})
        check("模型缺失抛出可读中文错误",
              missing.get("ok") is False and "模型" in missing.get("error", ""), missing)
        missing_arr = calls.get("missing_model_array", {})
        check("无模型时转写返回可读中文错误",
              missing_arr.get("ok") is False and bool(missing_arr.get("error")), missing_arr)

        # ---------- 5. 不回归：根目录模块签名与组件副本一致 ----------
        check("根目录副本存在", os.path.isfile(ROOT_MODULE), ROOT_MODULE)
        if os.path.isfile(ROOT_MODULE):
            root_mod = _load_module(ROOT_MODULE, "voice_input_root")
            comp_mod = _load_module(os.path.join(SRC_DIR, ENTRY), "voice_input_comp")
            public_fns = ("start_recording", "stop_and_transcribe", "cancel_recording",
                          "transcribe_array", "transcribe_file", "is_recording",
                          "resolve_model_dir")
            for fn in public_fns:
                r_fn, c_fn = getattr(root_mod, fn, None), getattr(comp_mod, fn, None)
                check("根副本与组件副本函数都存在：%s" % fn,
                      callable(r_fn) and callable(c_fn), (r_fn, c_fn))
                if callable(r_fn) and callable(c_fn):
                    check("根副本与组件副本签名一致：%s" % fn,
                          str(inspect.signature(r_fn)) == str(inspect.signature(c_fn)),
                          (str(inspect.signature(r_fn)), str(inspect.signature(c_fn))))

    except SystemExit:
        raise
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("测试主流程未抛异常", False, e)
    finally:
        print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
        if FAIL:
            print("FAILED:", FAIL)
        sys.stdout, sys.stderr = old_out, old_err
        tee.close()
        shutil.rmtree(tmp, ignore_errors=True)

    return 1 if FAIL else 0


class _Tee:
    """同时写控制台与日志文件。"""

    def __init__(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._file = open(path, "w", encoding="utf-8")
        self._stdout = sys.stdout

    def write(self, data):
        self._stdout.write(data)
        self._file.write(data)
        self._file.flush()

    def flush(self):
        self._stdout.flush()
        self._file.flush()

    def close(self):
        try:
            self._file.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
