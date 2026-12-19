# -*- coding: utf-8 -*-
"""V1.5.0 组件加载器测试：路径激活 / 门禁 / 缺失代理 / 隔离底座语义 / deepbuddy 接线静态校验。

纯脚本风格，对齐 test_components.py：main() 打印 "N passed, M failed"，退出码 0/1。
不启动 webview / GUI，不保留后台线程。
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import components as comp  # noqa: E402
import component_loader as cl  # noqa: E402

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name +
          (("  -> " + str(detail)) if (detail and not cond) else ""))


# --------------------------------------------------------------------------
# 构造假组件管理器
# --------------------------------------------------------------------------
def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def make_fake_manager(root, components):
    """components: [{id, version, entry, body, vendor, runtime}]。

    直接写 installed.json，构造已安装且启用的组件目录树。
    """
    installed = {"schema": comp.SCHEMA_VERSION, "installed": {}}
    for c in components:
        base = os.path.join(root, "packages", c["id"], c["version"])
        _write(os.path.join(base, c["entry"]), c["body"])
        if c.get("vendor"):
            for name, body in c["vendor"].items():
                _write(os.path.join(base, "vendor", name), body)
        if c.get("runtime"):
            for name, body in c["runtime"].items():
                _write(os.path.join(base, "runtime", name), body)
        installed["installed"][c["id"]] = {
            "version": c["version"], "enabled": True,
            "installed_at": time.time(), "sha256": "", "size": 0, "files": {},
            "manifest": {"id": c["id"], "name": c["id"], "version": c["version"]},
        }
    _write(os.path.join(root, "installed.json"),
           json.dumps(installed, ensure_ascii=False))
    return comp.ComponentManager(root=root, app_version="1.5.0-preview", timeout=3.0)


# --------------------------------------------------------------------------
# 隔离底座子进程
# --------------------------------------------------------------------------
CHILD_SCRIPT = r"""
import os, sys, importlib.util
loader_dir = os.environ["DB_LOADER_DIR"]
root = os.environ["DB_FAKE_ROOT"]
# 只保留标准库，剔除 site-packages / 项目根，模拟精简底座
sys.path = [p for p in sys.path if p and "site-packages" not in p.lower()]
spec = importlib.util.spec_from_file_location(
    "component_loader", os.path.join(loader_dir, "component_loader.py"))
cl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cl)
cl.activate(root=root)
g = cl.gate_text("voice-input")
assert isinstance(g, str) and g, "gate 为空"
assert "组件中心" in g, g
m = cl.optional_import("no_such_module_xyz", "voice-input")
assert isinstance(m, cl.MissingProxy)
try:
    m.thing
except cl.ComponentMissingError:
    pass
else:
    raise AssertionError("MissingProxy 属性访问未抛 ComponentMissingError")
print("ISOLATION_OK")
"""


def run_isolation_child(root):
    env = dict(os.environ)
    env["DB_LOADER_DIR"] = ROOT
    env["DB_FAKE_ROOT"] = root
    env["PYTHONPATH"] = ""
    proc = subprocess.run(
        [sys.executable, "-c", CHILD_SCRIPT],
        env=env, capture_output=True, text=True, timeout=60, cwd=root)
    return proc


# --------------------------------------------------------------------------
# deepbuddy 接线静态校验
# --------------------------------------------------------------------------
def static_checks():
    src_path = os.path.join(ROOT, "deepbuddy.py")
    with open(src_path, "r", encoding="utf-8") as f:
        src = f.read()

    i_act = src.index("component_loader.activate")
    i_opt = src.index('optional_import("media_tools"')
    check("activate 在 media_tools 导入之前", i_act < i_opt)
    check("_exec_tool 接入 gate_for_tool", "gate_for_tool" in src)
    check("语音入口接入门禁 gate_text(voice-input)", 'gate_text("voice-input")' in src)
    check("Api 暴露 local_model_engine", "def local_model_engine" in src)
    check("Api 暴露 rust_kernel_status", "def rust_kernel_status" in src)
    check("_llama_exe 追加 llama_runtime.find_exe", "find_exe" in src)
    check("office_tools / llama_runtime 走 optional_import",
          'optional_import("office_tools"' in src and 'optional_import("llama_runtime"' in src)


def import_deepbuddy():
    """尝试真实导入 deepbuddy；重定向日志避免污染测试输出。失败返回 None。"""
    saved_out, saved_err = sys.stdout, sys.stderr
    try:
        sys.stdout = saved_out
        sys.stderr = saved_err
        import deepbuddy as db  # noqa: E402
        return db
    except Exception as e:
        sys.stdout, sys.stderr = saved_out, saved_err
        return ("导入 deepbuddy 失败：%r" % e)
    finally:
        sys.stdout, sys.stderr = saved_out, saved_err


def main():
    tmp = tempfile.mkdtemp(prefix="db_loader_test_")

    # ============ 1. 路径激活（幂等 / 去重 / vendor 依赖解析） ============
    try:
        root1 = os.path.join(tmp, "comp1")
        mgr = make_fake_manager(root1, [
            {"id": "voice-input", "version": "1.1.0", "entry": "voice_input.py",
             "body": "VALUE = 'voice-ok'\nimport vdep\n",
             "vendor": {"vdep.py": "V = 1\n"},
             "runtime": {}},
            {"id": "browser-automation", "version": "1.3.0", "entry": "browser_tools.py",
             "body": "VALUE = 'browser-ok'\n",
             "vendor": {"bdep.py": "B = 2\n"},
             "runtime": {"rdep.py": "R = 3\n"}},
        ])
        cl.set_manager(mgr)
        before = list(sys.path)
        cl.activate(root=root1, app_version="1.5.0-preview")
        dirs = cl.active_dirs()
        check("激活后 sys.path 最前含组件目录", dirs and sys.path[0] in dirs)
        check("vendor 子目录已注入", any(d.endswith(os.path.join("voice-input", "1.1.0", "vendor")) for d in dirs))
        check("runtime 子目录已注入", any(d.endswith(os.path.join("browser-automation", "1.3.0", "runtime")) for d in dirs))

        # 重复激活不堆重复项
        cl.activate(root=root1, app_version="1.5.0-preview")
        dup = [d for d in dirs if sys.path.count(d) > 1]
        check("重复 activate 不产生重复 sys.path 项", not dup, dup)

        vmod = cl.optional_import("voice_input", "voice-input")
        check("组件入口模块可导入", getattr(vmod, "VALUE", "") == "voice-ok", vmod)
        import vdep  # noqa: E402
        check("vendor 内依赖被解析", os.path.dirname(vdep.__file__).endswith("vendor"), vdep.__file__)
        bdir = cl.component_dir("browser-automation")
        check("component_dir 返回激活目录", bool(bdir) and os.path.isdir(bdir), bdir)
        check("is_ready 对已启用组件为真", cl.is_ready("voice-input") is True)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("路径激活流程未抛异常", False, e)

    # ============ 2. 门禁：放行 / 提示 / need_install / bundled / any_of ============
    try:
        g = mgr.gate("voice-input")
        check("已安装启用组件 gate 放行", g.get("ok") and g.get("installed") is True, g)
        check("gate_text 已安装返回空串", cl.gate_text("voice-input", cm=mgr) == "")

        # 未知/未发布组件：返回中文错误提示
        g_unknown = mgr.gate("demo-unknown-pkg")
        check("未知组件门禁不可用", g_unknown.get("ok") is False, g_unknown)
        msg_unknown = cl.gate_text("demo-unknown-pkg", cm=mgr)
        check("未知组件返回中文提示", isinstance(msg_unknown, str) and msg_unknown.strip(), msg_unknown)

        # 伪造索引条目（带 sha256/urls/size/name）→ need_install 提示
        mgr._index = {"components": [
            {"id": "demo-pkg", "name": "演示办公组件", "version": "1.0.0",
             "summary": "假组件", "size": 15 * 1024 * 1024, "sha256": "a" * 64,
             "urls": ["https://example.com/demo-pkg-1.0.0.zip"], "entry": "demo.py",
             "min_app": "1.5.0", "depends": [], "permissions": []}]}
        msg_install = cl.gate_text("demo-pkg", cm=mgr)
        check("need_install 提示含组件名", "演示办公组件" in msg_install, msg_install)
        check("need_install 提示引导到组件中心", "组件中心" in msg_install, msg_install)

        # bundled：legacy 模块可导入 → 放行（media-tools 内置模块在源码环境可用）
        old_legacy = dict(comp.LEGACY_MODULES)
        comp.LEGACY_MODULES["media-tools"] = ["json"]  # 一定存在，模拟旧版内置依赖
        check("bundled 内置模块回退放行", cl.gate_text("media-tools", cm=mgr) == "")
        # any_of：office-docs 不可用，但 media-tools 可放行
        check("any_of 任一放行即空串",
              cl.gate_text("office-docs", cm=mgr, any_of=["office-docs", "media-tools"]) == "")
        comp.LEGACY_MODULES.clear()
        comp.LEGACY_MODULES.update(old_legacy)

        check("gate_for_tool 未登记工具放行", cl.gate_for_tool("read_file") == "")
        check("TOOL_COMPONENTS 浏览器工具映射 browser-automation",
              cl.TOOL_COMPONENTS["browser_open"] == "browser-automation")
        check("TOOL_COMPONENTS 视频/配音映射 media-tools",
              cl.TOOL_COMPONENTS["make_video"] == "media-tools"
              and cl.TOOL_COMPONENTS["text_to_speech"] == "media-tools")
        check("TOOL_COMPONENTS write_pptx 双候选",
              cl.TOOL_COMPONENTS["write_pptx"] == ["office-docs", "media-tools"])
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("门禁流程未抛异常", False, e)

    # ============ 3. MissingProxy 属性访问抛 ComponentMissingError ============
    try:
        p = cl.MissingProxy("media-tools")
        raised = False
        try:
            p.anything
        except cl.ComponentMissingError:
            raised = True
        check("MissingProxy 属性访问抛 ComponentMissingError", raised)
        raised_call = False
        try:
            p(1, 2)
        except cl.ComponentMissingError:
            raised_call = True
        check("MissingProxy 调用抛 ComponentMissingError", raised_call)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("MissingProxy 行为未抛异常", False, e)

    # ============ 4. 隔离底座子进程：精简环境下中文提示 + MissingProxy ============
    try:
        root2 = os.path.join(tmp, "comp2")
        make_fake_manager(root2, [
            {"id": "voice-input", "version": "1.1.0", "entry": "voice_input.py",
             "body": "VALUE = 'voice-ok'\n", "vendor": {}, "runtime": {}},
        ])
        proc = run_isolation_child(root2)
        check("隔离子进程退出码 0", proc.returncode == 0, proc.stderr)
        check("隔离子进程输出 ISOLATION_OK", "ISOLATION_OK" in proc.stdout, proc.stdout)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("隔离底座场景未抛异常", False, e)

    # ============ 5. deepbuddy 接线静态校验 ============
    static_checks()

    # ============ 6. 尝试真实导入 deepbuddy（不启动 GUI / 不留线程） ============
    db = import_deepbuddy()
    if isinstance(db, str):
        check("deepbuddy 可导入（降级为静态校验）", False, db)
    else:
        try:
            expected = ["write_docx", "append_docx", "write_pptx", "make_video", "ai_video",
                        "text_to_speech", "browser_open", "browser_close", "computer_screen"]
            missing = [t for t in expected if t not in db.TOOLS]
            check("原有工具仍在 TOOLS 注册表", not missing, missing)
            check("Api 有 local_model_engine", hasattr(db.Api, "local_model_engine"))
            check("Api 有 rust_kernel_status", hasattr(db.Api, "rust_kernel_status"))
            api = db.Api()
            eng = api.local_model_engine()
            check("local_model_engine 返回结构",
                  isinstance(eng, dict) and "gate" in eng and "runtime" in eng, eng)
            rk = api.rust_kernel_status()
            check("rust_kernel_status 返回结构",
                  isinstance(rk, dict) and "installed" in rk and "path" in rk and "gate" in rk, rk)
            check("local_model_engine 不抛异常", eng.get("ok") is True or eng.get("error"))
            check("rust_kernel_status 不抛异常", rk.get("ok") is True)
        except Exception as e:
            import traceback
            traceback.print_exc()
            check("deepbuddy 运行时校验未抛异常", False, e)

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
