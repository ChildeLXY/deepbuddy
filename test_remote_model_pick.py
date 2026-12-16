# -*- coding: utf-8 -*-
"""远程/机器人模型选择回归：桌面选定 API 后，微信/QQ 任务不再误用离线的本地模型。"""
import sys

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

sys.stdout, sys.stderr = _out, _err

passed = failed = 0


def check(ok, name, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name, detail)


offline_local = db.DEFAULT_MODEL
api_a = "deepseek-v4-1-flash-1214-261214#api:volc"
api_b = "deepseek-v4-1-flash-1214-economy-261214#api:volc"

orig = {
    "_load_cfg": db._load_cfg,
    "_save_cfg": db._save_cfg,
    "api_models": db.api_models,
    "_cpp_models": db._cpp_models,
    "cloud_models": db.cloud_models,
    "plugin_models": db.plugin_models,
    "ollama_models": db.ollama_models,
    "_LAST_MODEL": db._LAST_MODEL,
}
try:
    db._LAST_MODEL = offline_local
    db._cpp_models = lambda: []
    db.cloud_models = lambda: []
    db.plugin_models = lambda: []
    db.ollama_models = lambda: []

    db.api_models = lambda: [api_a, api_b]
    db._load_cfg = lambda: {"selected_model": api_b}
    check(db._remote_pick_model() == api_b, "桌面选中的 API 模型优先")

    db._load_cfg = lambda: {"selected_model": offline_local}
    check(db._remote_pick_model() == api_a, "选中的本地模型离线时回退到可用 API")

    db._load_cfg = lambda: {}
    db._LAST_MODEL = offline_local
    check(db._remote_pick_model() == api_a, "没有保存选择时也不落到离线本地模型")

    db._cpp_models = lambda: ["D:/models/ok.gguf"]
    online_local = "D:/models/ok.gguf#cpp"
    db._load_cfg = lambda: {"selected_model": online_local}
    check(db._remote_pick_model() == online_local, "本地模型在线时保持使用本地模型")

    db.api_models = lambda: []
    db._load_cfg = lambda: {"selected_model": offline_local}
    db._LAST_MODEL = offline_local
    check(db._remote_pick_model() == offline_local, "没有任何可用 API 时保留原选择并报错")

    saved = {}
    db._save_cfg = lambda patch: (saved.update(patch) or True)
    db._load_cfg = lambda: {}
    db._LAST_MODEL = offline_local
    r = db.Api().set_selected_model(api_a)
    check(r.get("ok") is True and saved.get("selected_model") == api_a, "set_selected_model 持久化选择", (r, saved))
    check(db._LAST_MODEL == api_a, "set_selected_model 同步运行时模型")

    saved.clear()
    r = db.Api().set_selected_model("")
    check(r.get("ok") is False and not saved, "空模型不保存")

    db._load_cfg = lambda: {"selected_model": "old"}
    db._save_cfg = lambda patch: (saved.update(patch) or True)
    db._remember_selected_model(api_b)
    check(saved.get("selected_model") == api_b, "发送任务时记录所选模型")
finally:
    for k, v in orig.items():
        setattr(db, k, v)

html = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
check("set_selected_model" in html and "syncSelectedModel" in html, "UI 切换模型时调用同步接口")
print("\n==== %d passed, %d failed ====" % (passed, failed))
sys.exit(1 if failed else 0)