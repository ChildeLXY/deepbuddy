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


check("当前版本为 1.15", db.APP_VERSION == "1.15", db.APP_VERSION)
check("版本元组可比较", db._version_tuple("v1.15") == (1, 15), db._version_tuple("v1.15"))
check("1.15 高于 1.1.5", db._version_tuple("1.15") > db._version_tuple("v1.1.5"))
check("空版本不报错", db._version_tuple("") == (0,))

fake = {
    "tag_name": "v1.16",
    "name": "DeepBuddy v1.16",
    "body": "新版本说明",
    "created_at": "2026-12-16T10:00:00+08:00",
    "assets": [
        {"name": "readme.txt", "browser_download_url": "https://example.com/readme.txt"},
        {"name": "DeepBuddy.exe", "browser_download_url": "https://example.com/DeepBuddy.exe"},
    ],
}
info = db._release_info(fake)
check("新 tag 判定为有更新", info["ok"] and info["has_update"], info)
check("返回最新版本号", info["latest"] == "1.16", info)
check("优先返回 exe 附件", info["download_url"].endswith("DeepBuddy.exe"), info)
check("发行版页面地址", info["release_url"].endswith("/releases/tag/v1.16"), info)

same = dict(fake, tag_name="v1.15")
check("同版本不提示更新", db._release_info(same)["has_update"] is False)

older = dict(fake, tag_name="v1.1.5")
check("线上旧版本不提示更新", db._release_info(older)["has_update"] is False)

check("bad release 不崩", db._release_info({})["ok"] is False)
check("app_info 返回版本", db.Api().app_info().get("version") == db.APP_VERSION)
check("open_url 拒绝 file://", db.Api().open_url("file:///C:/Windows") is False)

html = open(r"D:\DeepBuddy\ui.html", encoding="utf-8").read()
for token in ('id="appVer"', 'id="avText"', "initVersion", "checkUpdate",
              "showUpdateDialog", "app_info", "check_update", "open_url"):
    check("UI 含 " + token, token in html)

print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)