# -*- coding: utf-8 -*-
"""版本号与自动更新检查测试"""
import sys

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

sys.stdout, sys.stderr = _out, _err
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


check("当前版本为 1.3.2", db.APP_VERSION == "1.3.2", db.APP_VERSION)
check("版本元组可比较", db._version_tuple("v1.3.2") == (1, 3, 2), db._version_tuple("v1.3.2"))
check("1.3.2 高于 1.3.1", db._version_tuple("1.3.2") > db._version_tuple("1.3.1"))
check("空版本不报错", db._version_tuple("") == (0,))

fake = {
    "tag_name": "v1.3.3",
    "name": "DeepBuddy V1.3.3",
    "body": "新版本说明",
    "created_at": "2026-12-16T10:00:00+08:00",
    "assets": [
        {"name": "readme.txt", "browser_download_url": "https://example.com/readme.txt"},
        {"name": "DeepBuddy.exe", "browser_download_url": "https://example.com/DeepBuddy.exe"},
    ],
}
info = db._release_info(fake)
check("新 tag 判定为有更新", info["ok"] and info["has_update"], info)
check("返回最新版本号", info["latest"] == "1.3.3", info)
check("优先返回 exe 附件", info["download_url"].endswith("DeepBuddy.exe"), info)
check("发行版页面地址", info["release_url"].endswith("/releases/tag/v1.3.3"), info)

same = dict(fake, tag_name="v1.3.2")
check("同版本不提示更新", db._release_info(same)["has_update"] is False)

older = dict(fake, tag_name="v1.3.0")
check("线上旧版本不提示更新", db._release_info(older)["has_update"] is False)

check("bad release 不崩", db._release_info({})["ok"] is False)

web_payload = {
    "release": {
        "tag": {"name": "v1.3.3"},
        "release": {
            "title": "DeepBuddy V1.3.3",
            "description": "修复更新检测\n- 直链：https://dabaifan.cn/download/DeepBuddy-v1.3.3.exe\nSHA256: " + "c" * 64,
            "created_at": "2026-12-17T10:00:00+08:00",
            "attach_files": [],
        },
    }
}
web_rel = db._release_from_web_payload(web_payload)
web_info = db._release_info(web_rel) if web_rel else {}
check("Gitee 网页版发行版数据可解析", web_rel and web_rel.get("tag_name") == "v1.3.3", web_rel)
check("网页版发行版判定新版本", web_info.get("has_update") is True, web_info)
check("网页版发行版能提取直链与哈希",
      web_info.get("download_url", "").endswith("DeepBuddy-v1.3.3.exe") and web_info.get("sha256") == "c" * 64,
      web_info)
check("网页版空数据不崩", db._release_from_web_payload({}) is None)

# 模拟 Gitee v5 API 403 时自动回退到网页版数据接口
import io
import json as _json
import urllib.error
_old_urlopen = db.urllib.request.urlopen
_calls = []
class _Resp:
    def __init__(self, body):
        self._b = body.encode("utf-8")
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return self._b
def _fake_urlopen(req, timeout=8):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    _calls.append(url)
    if "/api/v5/" in url:
        raise urllib.error.HTTPError(url, 403, "Forbidden (Rate Limit Exceeded)", {}, io.BytesIO(b"403"))
    return _Resp(_json.dumps(web_payload))
try:
    db.urllib.request.urlopen = _fake_urlopen
    db._UPDATE_CACHE["data"] = None
    fb = db.check_latest_release(True)
finally:
    db.urllib.request.urlopen = _old_urlopen
    db._UPDATE_CACHE["data"] = None
check("API 403 自动回退网页版数据", fb.get("ok") and fb.get("latest") == "1.3.3", fb)
check("回退请求了网页版地址", any("/releases/latest" in u and "/api/v5/" not in u for u in _calls), _calls)
info_app = db.Api().app_info()
check("app_info 返回版本", info_app.get("version") == db.APP_VERSION)
check("app_info 返回更新开关", isinstance(info_app.get("update_enabled"), bool), info_app)
check("open_url 拒绝 file://", db.Api().open_url("file:///C:/Windows") is False)

# 停止更新开关能持久化到 config.json
import os
import tempfile
_old_cfg_path = db.CONFIG_PATH
_fd, _tmp_cfg = tempfile.mkstemp(prefix="db_cfg_", suffix=".json")
os.close(_fd)
try:
    with open(_tmp_cfg, "w", encoding="utf-8") as _f:
        _f.write("{}")
    db.CONFIG_PATH = _tmp_cfg
    check("默认开启更新检测", db.Api().app_info().get("update_enabled") is True)
    check("可停止更新", db.Api().set_pref("update_enabled", False) is True)
    check("停止更新已持久化", db.Api().app_info().get("update_enabled") is False)
    check("可重新开启更新", db.Api().set_pref("update_enabled", True) is True)
    check("重新开启已持久化", db.Api().app_info().get("update_enabled") is True)
finally:
    db.CONFIG_PATH = _old_cfg_path
    try:
        os.remove(_tmp_cfg)
    except Exception:
        pass

html = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
for token in ('id="appVer"', 'id="avText"', "initVersion", "checkUpdate",
              "showUpdateDialog", "app_info", "check_update", "start_update_download",
              "update_progress", "apply_update", "cancel_update_download",
              'id="updMask"', 'id="updCard"', 'id="updList"', 'id="updNow"', 'id="updProg"',
              'id="updStop"', "parseUpdatePoints", "stopUpdateChecking",
              "enableUpdateChecking", "update_enabled", "_updateEnabled", "_shownUpdateVersion"):
    check("UI 含 " + token, token in html)
check("检测到更新自动弹出卡片", "if(_shownUpdateVersion!==latest) showUpdateDialog();" in html)
check("停止更新写入配置", "set_pref('update_enabled',false)" in html)
check("点击版本号展示当前最新内容", "最新版本更新内容" in html and "updatePrimaryAction" in html)
check("点击版本号同时检测新版本", "checkUpdate(true,true);" in html)
check("当前最新态有检查新版本按钮", "检查新版本" in html and 'id="updBadge"' in html)

print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)