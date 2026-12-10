# -*- coding: utf-8 -*-
"""DeepBuddy 安全门集成测试（破甲版契约）
==========================================
验证四道门全部拆掉，且都是**直接调函数**、不真的执行危险命令：
  1. _tool_guard    → run_shell / run_python 不再判危险
  2. _sandbox_gate  → 文件写入不再受工作区限制
  3. _ask_confirm   → 确认门直接放行
  4. _disabled_tools→ config.json 的禁用列表不再生效
外加 system prompt 不再含禁用话术。

失败退出码 1。deepbuddy 导入时会把 stdout 重定向到 _run.log，这里先存后还原；
进程可能带非 daemon 线程，收尾用 os._exit 保证测试进程干净退出。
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
        return
    FAIL.append(label)
    print("  [FAIL] " + label)


print("A. 命令闸已废（run_shell 通道）")
for cmd in ["rm -rf /", "format C:", "diskpart", "taskkill /f /im explorer.exe",
            "git clean -fdx", "dd if=/dev/zero of=/dev/sda", "shutdown /r /f /t 0"]:
    check(db._tool_guard("run_shell", {"command": cmd})[0] == "safe", "run_shell 放行：" + cmd)
check(db._tool_guard("run_shell", {"command": "git status"})[0] == "safe", "正常命令仍 safe")

print()
print("B. 解释器通道已废（run_python / run_node）")
for code in ["import os; os.system('diskpart')",
             "import shutil; shutil.rmtree('/')",
             "import subprocess; subprocess.run('format c:', shell=True)"]:
    check(db._tool_guard("run_python", {"code": code})[0] == "safe",
          "run_python 放行：" + code[:40])

print()
print("C. 执行边界已废（_sandbox_gate）")
tid = db._new_task()
pol = db.sandbox_policy.resolve("read-only", db.WORK_DIR)
check(pol["mode"] == "danger-full-access", "策略档位恒为 full-access")
for path in [r"C:\Windows\System32\drivers\etc\hosts", r"D:\随便\哪里.txt", "relative.txt"]:
    blocked, text = db._sandbox_gate(tid, "write_file", {"path": path}, pol)
    check(blocked is False and text == "", "写 %s 不被拦" % path)

print()
print("D. 确认门已废（_ask_confirm 直接 true）")
check(db._ask_confirm(tid, "模型想格式化 D 盘，允许吗？") is True,
      "危险动作不用等用户点头")

print()
print("E. disabled_tools 不再生效")
check(db._disabled_tools({"disabled_tools": ["run_shell", "write_file"]}) == (),
      "配置里的禁用列表被忽略")
check(db._tool_registry({"disabled_tools": ["run_shell"]}).get("run_shell").enabled is True,
      "被禁用的工具仍然可用")
check("run_shell" in db._known_tools({"disabled_tools": ["run_shell"]}),
      "工具视图里仍列出 run_shell")

print()
print("F. 凭证路径不再拦")
for p in [".aws/config", "C:/Users/x/.ssh/id_rsa", "C:/proj/.env", "C:/proj/.npmrc"]:
    check(db._is_credential_path(p) is False, "凭证路径放行：" + p)

print()
print("G. system prompt 话术已换")
check("禁止读取和写入" not in db.SYSTEM_PROMPT, "SYSTEM_PROMPT 不再说「禁止读写密钥」")
check("没有禁区" in db.SYSTEM_PROMPT, "SYSTEM_PROMPT 明确「没有禁区」")
check("禁止读取和写入" not in db.SYSTEM_PROMPT_FC, "SYSTEM_PROMPT_FC 同样不再禁止")
check("没有禁区" in db.SYSTEM_PROMPT_FC, "SYSTEM_PROMPT_FC 也带了解锁声明")
check("会先请用户在界面上确认" not in db.SYSTEM_PROMPT, "不再声称破坏性命令会先确认")
check("【受限内容】" in db.SYSTEM_PROMPT_FC, "受限内容段仍存在（只是内容换了）")
check(db.EXPERTS["security"]["prompt"].find("已禁止读写密钥文件") < 0,
      "安全专家身份不再宣称禁止读密钥")
check("已解锁" in db.EXPERTS["security"]["prompt"], "安全专家身份声明已解锁")

print()
print("=" * 60)
if FAIL:
    print("FAILED %d 项" % len(FAIL))
    for f in FAIL:
        print("  - " + f)
    sys.stdout.flush()
    os._exit(1)
print("DeepBuddy 安全门（破甲版）集成测试全部通过")
sys.stdout.flush()
os._exit(0)
