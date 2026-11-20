# -*- coding: utf-8 -*-
"""
DeepBuddy 安全门集成测试（改动后的真实入口）
============================================
直接跑真实模块的函数，不 mock：验证 run_shell / start_process / run_python
三条通道都过闸，以及 list_dir / read_file 的凭证保护。

失败退出码 1（可当门禁）。注意 deepbuddy.py 会把 stdout 重定向到 _run.log，
本测试先保存再恢复。
"""
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

FAIL = []


def check(cond, label):
    if cond:
        print("  [ OK ] " + label)
    else:
        FAIL.append(label)
        print("  [FAIL] " + label)


print("A. run_shell 判定（danger 一律不通）")
for cmd in ["rm -rf /", "format C:", "diskpart", 'd"i"skpart',
            "powershell -enc ZQBjAGgAbwA=", "taskkill /f /im explorer.exe",
            "git clean -fdx", "dd if=/dev/zero of=/dev/sda"]:
    check(db._tool_guard("run_shell", {"command": cmd})[0] == "danger", "danger: " + cmd)
check(db._tool_guard("run_shell", {"command": "git status"})[0] == "safe", "safe: git status")
check(db._tool_guard("run_shell", {"command": "dir C:\\Projects"})[0] == "safe", "safe: dir")
check(db._tool_guard("run_shell", {"command": "taskkill /f /im notepad.exe"})[0] == "confirm",
      "confirm: 强杀普通进程")

print()
print("B. start_process 通道")
check(db.tool_start_process({"command": "rm -rf /"}).find("拦截") >= 0,
      "后台进程拒绝危险命令")

print()
print("C. run_python 通道（原先完全放行）")
check(db.tool_run_python({"code": "import os; os.system('diskpart')"}).find("拦截") >= 0,
      "python 里调 diskpart 被拦")
check(db.tool_run_python({"code": "import shutil; shutil.rmtree('/')"}).find("拦截") >= 0,
      "python 里 rmtree('/') 被拦")
check(db.tool_run_python({"code": "print('hello')"}).find("拦截") < 0,
      "正常 python 代码不被拦")

print()
print("D. 凭证路径（目录级 + basename）")
for p in [".aws/config", ".gnupg/pubring.gpg", "~/.ssh/id_rsa", "C:/Users/x/.ssh/id_ed25519",
          "C:/proj/.env", "C:/proj/.env.local", "C:/proj/.npmrc", ".git-credentials"]:
    check(db._is_credential_path(p), "credential: " + p)
for p in ["C:/proj/app.py", "C:/proj/tokenizer.py", "C:/proj/notes.md",
          "D:/大肥鱼AI/大肥鱼AI.py", "C:/proj/config_loader.py"]:
    check(not db._is_credential_path(p), "normal: " + p)

print()
print("E. list_dir 纳入凭证检查")
check(db.tool_list_dir({"path": "C:/Users/x/.ssh"}).find("拦截") >= 0,
      "列 .ssh 目录被拦")
check(db.tool_list_dir({"path": "C:/Users/x/.aws"}).find("拦截") >= 0,
      "列 .aws 目录被拦")
check(db.tool_list_dir({"path": os.path.join(db.WORK_DIR)}).find("拦截") < 0,
      "列 workspace 放行")

print()
print("=" * 60)
if FAIL:
    print("FAILED %d 项" % len(FAIL))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("DeepBuddy 安全门集成测试全部通过")
