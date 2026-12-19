# -*- coding: utf-8 -*-
"""spec-slim 自测：spec 合法性 / 结构完整 / 底座依赖在 / 组件依赖已移除 / 测量脚本可独立运行。

用法（静默，无窗口）：
    <venv python> test_spec_slim.py
退出码 0 = 全绿；1 = 有失败项。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import measure_slim as ms

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def main():
    audit = ms.audit_spec()
    for d in audit["details"]:
        check(d["name"], d["ok"], d.get("detail", ""))

    # measure_slim 可独立运行并产出估算/实测
    components, removed_raw = ms.measure_components()
    kept_per, kept_raw = ms.measure_kept()
    check("measure_kept_nonempty", kept_raw > 0, "kept_raw=%d" % kept_raw)
    check("measure_removed_nonempty", removed_raw > 0, "removed_raw=%d" % removed_raw)

    baseline = os.path.getsize(ms.BASELINE_EXE) if os.path.isfile(ms.BASELINE_EXE) else None
    check("baseline_exe_found", baseline is not None and baseline > 0,
          "baseline=%s" % baseline)

    src = open(ms.SPEC, encoding="utf-8").read()

    # 关键底座第三方 hiddenimports 仍在
    for m in ["webview.platforms.winforms", "clr_loader", "pythonnet", "certifi",
              "PIL", "pyautogui", "pygetwindow", "pyperclip", "qrcode", "httpx",
              "pydantic", "pydantic_core", "cryptography"]:
        check("kept_hiddenimport_%s" % m, "'%s'" % m in src)

    # 关键组件项不得作为底座 hiddenimports 出现
    hidden_block = []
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
    list_node = ast_parse(src[i:j + 1])
    hidden_block = [e.value for e in list_node.elts if isinstance(e, __import__("ast").Constant)]
    for m in ["media_tools", "browser_tools", "voice_input", "office_tools",
              "pptx", "docx", "imageio_ffmpeg", "mss", "playwright",
              "faster_whisper", "ctranslate2", "tokenizers", "sounddevice",
              "edge_tts", "lxml", "xlsxwriter"]:
        check("removed_import_%s" % m, m not in hidden_block, "leaked: %s" % m)

    # 试构建产物（若存在）只读核对，不触碰 D:\DeepBuddy\dist 与 F:\
    exe = os.path.join(ms.BUILD_DIST, "DeepBuddy.exe")
    if os.path.isfile(exe):
        size = os.path.getsize(exe)
        check("slim_exe_built", size > 0, "bytes=%d" % size)
        check("slim_exe_in_slim_pack", exe.startswith(ms.HERE), exe)
    else:
        check("slim_exe_built", False, "未找到 %s" % exe)

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


def ast_parse(text):
    import ast
    return ast.parse(text).body[0].value


if __name__ == "__main__":
    sys.exit(main())
