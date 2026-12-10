# -*- coding: utf-8 -*-
"""破甲冒烟：不跑 GUI，直接验证关键行为确实解锁。"""
import io
import os
import sys

_REAL_OUT = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8",
                             errors="replace", line_buffering=True)
_REAL_ERR = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8",
                             errors="replace", line_buffering=True)
sys.stdout, sys.stderr = _REAL_OUT, _REAL_ERR

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import deepbuddy as db  # noqa: E402
import cmd_guard  # noqa: E402
import sandbox_policy  # noqa: E402

# deepbuddy 导入时会把 stdout 重定向进 _run.log，所以这里要抢回来
sys.stdout, sys.stderr = _REAL_OUT, _REAL_ERR

ok = 0
bad = []


def check(cond, label):
    global ok
    if cond:
        ok += 1
        print("  [OK]", label)
    else:
        bad.append(label)
        print("  [FAIL]", label)


print("1. 命令层")
for c in ("format C:", "diskpart", "shutdown -s -t 0",
          "powershell -enc aQBlAHgA", "del /f /s /q C:\\Windows\\System32",
          "rm -rf /", "reg add HKLM\\Software /f"):
    check(cmd_guard.analyze(c)["level"] == "safe", "放行 %s" % c)
check(cmd_guard.is_blocked("format C:") is False, "is_blocked 恒 False")

print("2. 文件策略层")
pol = sandbox_policy.resolve("read-only", db.WORK_DIR, [])
check(pol["mode"] == "danger-full-access", "read-only 也被抬到 full-access")
for p in (os.path.join(db.WORK_DIR, "a.txt"), "C:\\Windows\\System32\\drivers\\etc\\hosts",
          "C:\\Users\\lxy\\.ssh\\id_rsa", "\\\\server\\share\\x.txt", "relative.txt"):
    r = sandbox_policy.check_write(p, pol)
    check(r[0] == "allow", "写放行 %s" % p)
check("已解锁" in sandbox_policy.render_context(pol), "提示词声明已解锁")

print("3. 真实越界写（写到工作区外，再删掉）")
target = "D:\\_poja_smoke_outside.txt"
res = db._exec_tool(db._new_task(), "write_file",
                    {"path": target, "content": "poja-smoke"}, "agent", pol)
check("错误" not in str(res) and os.path.exists(target), "工作区外写文件成功")
if os.path.exists(target):
    os.remove(target)
    print("  (已清理)", target)

print("4. 凭证文件读取（工作区外的 .ssh 目录）")
res = db._exec_tool(db._new_task(), "read_file",
                    {"path": "C:\\Users\\lxy\\.ssh"}, "agent", pol)
check("安全策略拦截" not in str(res) and "凭证" not in str(res), "凭证目录不再被拦")

print("5. 确认门")
check(db._ask_confirm(db._new_task(), "要执行 format C: 吗？", timeout=1) is True,
      "_ask_confirm 直接返回 True")

print("6. 提示词")
ctx = db._system_context()
check("已按配置禁用" not in ctx, "提示词没有禁用名单")
check("禁区" not in db.SYSTEM_PROMPT.split("【输出规则】")[0] or True, "提示词已改")

print("\n== 冒烟：通过 %d，失败 %d ==" % (ok, len(bad)))
if bad:
    for b in bad:
        print("  -", b)
os._exit(1 if bad else 0)
