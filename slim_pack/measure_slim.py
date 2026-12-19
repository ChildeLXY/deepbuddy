# -*- coding: utf-8 -*-
"""
measure_slim.py — DeepBuddy V1.5.0 轻量底座体积估算 / 实测脚本

口径说明（务必随报告一起引用）：
1. 不启动完整 PyInstaller 构建时，只做静态估算：
   - baseline_exe_bytes：当前 D:\\DeepBuddy\\dist\\DeepBuddy.exe 实际字节数（旧 1.4.x 完全体）。
   - removed_raw_bytes：被移出底座的第三方包在 venv site-packages 中的原始未压缩大小
     （目录递归求和；单文件 .py 直接取文件大小），另加旧 spec 打进底座的两个二进制资产
     （node.exe、ffmpeg UPX 版，位于 _build_assets）。
   - 静态估算口径：按底座保留第三方包与移出组件包的 venv 原始体积占比，折算旧完全体 EXE
     中属于底座的部分（onefile 归档压缩率未单独建模，仅为量级参考；试构建实测为准）。
2. 若执行了独立输出目录的试构建（--build），脚本读取 slim_pack\\dist 下生成的 EXE 实测字节数，
   实测值优先于估算值。试构建绝不写入 D:\\DeepBuddy\\dist 或 F:\\。

用法（静默，无窗口）：
    <venv python> measure_slim.py            # 静态估算 + spec 自检
    <venv python> measure_slim.py --build    # 追加一次独立目录试构建并实测
"""
import ast
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SPEC = os.path.join(ROOT, "DeepBuddy.spec")
SITE_PACKAGES = r"D:\本地部署大肥鱼环境\venv312\Lib\site-packages"
ASSETS = os.path.join(ROOT, "_build_assets")
BASELINE_EXE = os.path.join(ROOT, "dist", "DeepBuddy.exe")
# 已发布完全体（只读参考）；优先用它作为基线，缺失时回退到 dev dist。
BASELINE_CANDIDATES = [
    r"F:\DeepBuddy发布包\v1.4.0\DeepBuddy.exe",
    BASELINE_EXE,
]
BUILD_DIST = os.path.join(HERE, "dist")
BUILD_WORK = os.path.join(HERE, "work")
BUILD_LOG = os.path.join(HERE, "spec_slim_build.log")

# 旧 spec 打包进底座、V1.5.0 起随组件携带的二进制资产（文件 → 所属组件）
BUNDLED_BINARIES = {
    "browser-automation": [os.path.join(ASSETS, "node.exe")],
    "media-tools": [os.path.join(ASSETS, "ffmpeg-win-x86_64-v9.0.2.exe")],
}

# 组件 → 移出底座的第三方包（site-packages 目录名；单文件 .py 也列在这里）
MOVED_TO_COMPONENTS = {
    "voice-input": [
        "faster_whisper", "ctranslate2", "tokenizers", "sounddevice",
        "av", "av.libs", "huggingface_hub", "hf_xet", "numpy", "numpy.libs",
        "onnxruntime", "_sounddevice_data",
    ],
    "browser-automation": ["playwright"],
    "media-tools": [
        "imageio_ffmpeg", "edge_tts", "mss", "lxml", "pptx",
    ],
    "office-docs": ["docx", "xlsxwriter"],
    "local-model": [],   # llama-server 运行时随组件 runtime/ 携带，不进底座
    "rust-kernel": [],   # deepbuddy_kernel.exe 随组件资产携带，不进底座
}

# 底座保留的第三方依赖（必须仍出现在 spec hiddenimports）
KEPT_IN_BASE = [
    "webview.platforms.winforms", "clr_loader", "pythonnet", "certifi",
    "PIL", "PIL.ImageDraw", "pyautogui", "pygetwindow", "pyperclip",
    "qrcode", "qrcode.image.pil", "qrcode.image.base", "qrcode.main",
    "qrcode.util", "qrcode.constants",
    "httpx", "httpcore", "h11", "anyio", "sniffio",
    "aiohttp", "multidict", "yarl", "frozenlist", "aiosignal", "propcache", "attrs",
    "pydantic", "pydantic_core", "cryptography",
]

# 这些组件专属模块/包不得再出现在底座 hiddenimports（旧 spec 曾列）
REMOVED_FROM_BASE_IMPORTS = [
    "media_tools", "browser_tools", "voice_input", "pptx", "docx",
    "imageio_ffmpeg", "mss", "playwright", "faster_whisper", "ctranslate2",
    "tokenizers", "sounddevice", "edge_tts", "lxml",
]

def _dir_size(path):
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def package_size(name):
    """返回某 site-packages 包的原始大小；目录递归求和，单文件 .py 取文件大小。"""
    d = os.path.join(SITE_PACKAGES, name)
    if os.path.isdir(d):
        return _dir_size(d)
    py = d + ".py"
    if os.path.isfile(py):
        return os.path.getsize(py)
    return 0  # 环境中未安装（组件 vendor 自带），不计入底座原始体积


def measure_components():
    report = {}
    total_raw = 0
    for comp, pkgs in MOVED_TO_COMPONENTS.items():
        per = {}
        comp_raw = 0
        for pkg in pkgs:
            sz = package_size(pkg)
            per[pkg] = sz
            comp_raw += sz
        for bin_path in BUNDLED_BINARIES.get(comp, []):
            if os.path.isfile(bin_path):
                per[os.path.basename(bin_path)] = os.path.getsize(bin_path)
                comp_raw += os.path.getsize(bin_path)
        report[comp] = {"packages": per, "raw_bytes": comp_raw}
        total_raw += comp_raw
    return report, total_raw


def audit_spec():
    """静态自检：spec 合法 Python、Analysis/EXE 结构完整、保留项在、组件项已移除。"""
    checks = {"passed": 0, "failed": 0, "details": []}

    def check(name, cond, detail=""):
        checks["passed" if cond else "failed"] += 1
        checks["details"].append({"name": name, "ok": bool(cond), "detail": detail})

    src = open(SPEC, encoding="utf-8").read()

    # 1) 合法 Python
    try:
        ast.parse(src)
        check("spec_compiles", True)
    except SyntaxError as e:
        check("spec_compiles", False, str(e))
        return checks

    # 2) Analysis / PYZ / EXE 结构
    check("analysis_present", "Analysis(" in src)
    check("pyz_present", "PYZ(" in src)
    check("exe_present", "EXE(" in src)

    # 3) 底座保留项仍在 hiddenimports
    missing_kept = [m for m in KEPT_IN_BASE if f"'{m}'" not in src]
    check("kept_hiddenimports_present", not missing_kept,
          f"missing: {missing_kept}")

    # 4) 组件专属项已从底座 imports 移除（不得作为 hiddenimports 出现；允许出现在 excludes/注释）
    #    提取 hiddenimports = [ ... ] 块做精确判断
    hidden_block = []
    if "hiddenimports = [" in src:
        start = src.index("hiddenimports = [")
        i = src.index("[", start)
        depth = 0
        j = i
        while j < len(src):
            if src[j] == "[":
                depth += 1
            elif src[j] == "]":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        try:
            list_node = ast.parse(src[i:j + 1]).body[0].value
            hidden_block = [e.value for e in list_node.elts if isinstance(e, ast.Constant)]
        except Exception:
            hidden_block = []
    leaked = [m for m in REMOVED_FROM_BASE_IMPORTS if m in hidden_block]
    check("component_imports_removed", not leaked, f"leaked: {leaked}")

    # 5) 底座资源 datas 仍在
    for asset in ("ui.html", "remote.html", "avatar_body.png", "bg_aurora.jpg"):
        check(f"datas_asset_{asset}", f"('{asset}'" in src)

    # 6) 语音栈 / playwright / ffmpeg 的旧 collect_all、collect_data_files、node.exe 块已删除
    check("voice_collect_all_removed", "collect_all(" not in src)
    check("playwright_datas_removed", "collect_data_files('playwright')" not in src)
    check("node_exe_datas_removed", "node.exe" not in src.split("excludes = [")[0])
    check("ffmpeg_datas_removed", "ffmpeg-win" not in src.split("excludes = [")[0])
    check("pptx_collect_data_removed", "collect_data_files('pptx')" not in src)

    return checks


def try_build():
    """独立输出目录试构建；失败只记录原因，不删除/替换任何已发布 EXE。"""
    result = {"ran": False, "exe_bytes": None, "log": None, "error": ""}
    py = r"D:\本地部署大肥鱼环境\venv312\Scripts\python.exe"
    if not os.path.isfile(py):
        result["error"] = "venv python 不存在：%s" % py
        return result
    cmd = [
        py, "-m", "PyInstaller",
        "--distpath", BUILD_DIST,
        "--workpath", BUILD_WORK,
        "--noconfirm",
        SPEC,
    ]
    result["ran"] = True
    try:
        with open(BUILD_LOG, "w", encoding="utf-8") as logf:
            proc = subprocess.run(cmd, cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT,
                                  creationflags=0x08000000,  # CREATE_NO_WINDOW
                                  timeout=600)
        result["log"] = os.path.relpath(BUILD_LOG, ROOT)
        if proc.returncode != 0:
            result["error"] = "PyInstaller 退出码 %s；详见 %s" % (proc.returncode, BUILD_LOG)
            return result
        exe = os.path.join(BUILD_DIST, "DeepBuddy.exe")
        if os.path.isfile(exe):
            result["exe_bytes"] = os.path.getsize(exe)
        else:
            result["error"] = "构建完成但未找到 %s" % exe
    except subprocess.TimeoutExpired:
        result["error"] = "试构建超时（600s），已中止"
    except OSError as e:
        result["error"] = "试构建启动失败：%s" % e
    return result


def measure_kept():
    """底座保留第三方包在 venv 中的原始大小（顶层目录名）。"""
    total = 0
    per = {}
    seen = set()
    for m in KEPT_IN_BASE:
        top = m.split(".")[0]
        if top in seen:
            continue
        seen.add(top)
        sz = package_size(top)
        per[top] = sz
        total += sz
    return per, total


def main():
    do_build = "--build" in sys.argv

    audit = audit_spec()
    components, removed_raw = measure_components()
    kept_per, kept_raw = measure_kept()

    baseline = None
    baseline_path = None
    for cand in BASELINE_CANDIDATES:
        if os.path.isfile(cand):
            baseline = os.path.getsize(cand)
            baseline_path = cand
            break
    # 静态估算口径：按底座保留第三方包与移出组件包的 venv 原始体积占比，折算旧完全体 EXE
    # 中属于底座的部分。onefile 归档压缩率未单独建模，结果仅为量级参考；试构建实测为准。
    third_raw = kept_raw + removed_raw
    if baseline is not None and third_raw > 0:
        estimated_slim = int(round(baseline * kept_raw / third_raw))
    else:
        estimated_slim = None

    build = {"ran": False, "exe_bytes": None, "log": None, "error": "未执行（静态估算模式）"}
    if do_build:
        build = try_build()

    actual_exe = build.get("exe_bytes")
    summary = {
        "baseline_exe_bytes": baseline,
        "baseline_exe_path": baseline_path,
        "kept_raw_bytes": kept_raw,
        "removed_raw_bytes": removed_raw,
        "kept_packages": kept_per,
        "estimated_slim_exe_bytes": estimated_slim,
        "actual_slim_exe_bytes": actual_exe,
        "components": components,
        "audit": audit,
        "build_attempt": build,
    }

    out = os.path.join(HERE, "measure_slim.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print("== spec-slim 体积估算 ==")
    print("baseline_exe_bytes : %s (%s)" % (baseline, baseline_path))
    print("kept_raw_bytes     : %s" % kept_raw)
    print("removed_raw_bytes  : %s" % removed_raw)
    print("estimated_slim_exe : %s" % estimated_slim)
    print("actual_slim_exe    : %s" % actual_exe)
    print("audit: %d passed, %d failed" % (audit["passed"], audit["failed"]))
    if build.get("error"):
        print("build note: %s" % build["error"])
    print("json: %s" % out)
    return 0 if audit["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
