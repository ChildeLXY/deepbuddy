# -*- coding: utf-8 -*-
"""模型网关开关测试：默认关闭、总开关、provider 白名单、UI 入口"""
import json
import os
import shutil
import sys
import tempfile

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

sys.stdout, sys.stderr = _out, _err
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


tmp = tempfile.mkdtemp(prefix="db_gateway_")
old_cfg = db.CONFIG_PATH
old_alive = db._plugin_alive
old_script = db._plugin_gateway_script
old_proc = db._PLUGIN_PROC
db.CONFIG_PATH = os.path.join(tmp, "config.json")
db._plugin_alive = lambda: False
db._plugin_gateway_script = lambda: os.path.join(tmp, "plugins", "gateway.py")
db._PLUGIN_PROC = None

try:
    # 没配置时默认关闭
    check("没配置时网关默认关闭", db._plugin_gateway_conf()["enabled"] is False)
    check("关闭时不返回插件模型", db.plugin_models() == [])
    check("关闭时 provider 也不可用", not db._plugin_provider_enabled("wb"))

    # 未安装网关时不允许开启
    r = db.Api().plugin_gateway_save({"enabled": True,
                                      "providers": {"workbuddy": True, "doubao": False}})
    check("没有 gateway.py 时拒绝开启", r.get("ok") is False and "未检测到" in r.get("error", ""),
          r)

    # 关闭状态可以保存 provider 选择
    r = db.Api().plugin_gateway_save({"enabled": False,
                                      "providers": {"workbuddy": False, "doubao": True}})
    check("关闭状态保存成功", r.get("ok") is True, r)
    conf = db._plugin_gateway_conf()
    check("provider 开关落盘", conf["workbuddy"] is False and conf["doubao"] is True, conf)

    # 打开总开关但只开豆包
    db._save_cfg({"plugin_gateway": {"enabled": True,
                                     "providers": {"workbuddy": False, "doubao": True}}})
    check("总开关生效", db._plugin_gateway_conf()["enabled"] is True)
    check("wb 被单独关闭", not db._plugin_provider_enabled("wb"))
    check("db 保持开启", db._plugin_provider_enabled("db"))
    try:
        db._plugin_chat([], "wb/fast-model")
        check("wb 关闭时聊天被拦截", False, "没有抛异常")
    except RuntimeError as e:
        check("wb 关闭时聊天被拦截", "未开启" in str(e), e)

    # 字符串形式的 false 也要认
    db._save_cfg({"plugin_gateway": {"enabled": "false",
                                     "providers": {"workbuddy": "false", "doubao": "true"}}})
    conf = db._plugin_gateway_conf()
    check("字符串 false 能识别", conf["enabled"] is False and conf["workbuddy"] is False
          and conf["doubao"] is True, conf)

    # 开启时只把启用的 provider 传给网关进程
    gate = os.path.join(tmp, "plugins", "gateway.py")
    os.makedirs(os.path.dirname(gate), exist_ok=True)
    with open(gate, "w", encoding="utf-8") as f:
        f.write("# fake gateway\n")
    db._plugin_gateway_script = lambda: gate
    db._save_cfg({"plugin_gateway": {"enabled": True,
                                     "providers": {"workbuddy": False, "doubao": True}}})
    captured = {}
    calls = {"n": 0}

    class FakeProc:
        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    def fake_popen(cmd, **kw):
        captured["cmd"] = cmd
        captured["env"] = kw.get("env") or {}
        return FakeProc()

    def fake_alive():
        calls["n"] += 1
        return calls["n"] > 1

    old_popen = db.subprocess.Popen
    db.subprocess.Popen = fake_popen
    db._plugin_alive = fake_alive
    try:
        started = db.ensure_plugin_gateway()
        check("总开关打开后能拉起网关", started is True)
        check("只把开启的 provider 传给网关",
              captured.get("env", {}).get("DEEPBUDDY_PLUGIN_PROVIDERS") == "db",
              captured.get("env", {}).get("DEEPBUDDY_PLUGIN_PROVIDERS"))
    finally:
        db.subprocess.Popen = old_popen
        db._plugin_alive = old_alive
        db._PLUGIN_PROC = None

    # UI 必须有总开关和两个子开关
    html = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
    for token in ('id="gwEnabled"', 'id="gwWorkbuddy"', 'id="gwDoubao"',
                  "plugin_gateway_save", "renderGateway"):
        check("UI 含 " + token, token in html)
finally:
    db.CONFIG_PATH = old_cfg
    db._plugin_alive = old_alive
    db._plugin_gateway_script = old_script
    db._PLUGIN_PROC = old_proc
    shutil.rmtree(tmp, ignore_errors=True)

print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)