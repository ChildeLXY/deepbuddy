# -*- coding: utf-8 -*-
"""bulk_replace 测试（v1.1.5）"""
import os
import sys
import tempfile

sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

sys.stdout = sys.__stdout__
sys.stderr = sys.__stderr__

TMP = tempfile.mkdtemp(prefix="db_bulk_")
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def write(name, body):
    p = os.path.join(TMP, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w", encoding="utf-8", newline="\n").write(body)
    return p


def read(p):
    return open(p, encoding="utf-8").read()


# 1. 基本替换：3 个文件、4 处
a = write("core.py", "def old_name(x):\n    return x\n")
b = write("api.py", "from core import old_name\nold_name(1)\n")
c = write("job.py", "old_name(2)\n")
t = write("note.txt", "old_name 在文档里不改\n")
out = db.tool_bulk_replace({"old_string": "old_name", "new_string": "new_name",
                            "path": TMP, "glob": "*.py"})
check("基本替换返回文件数", "3 个文件共 4 处" in out, out)
check("core.py 已改", "new_name" in read(a) and "old_name" not in read(a))
check("api.py 两处都改", read(b).count("new_name") == 2, read(b))
check("txt 没被 glob 命中", "old_name" in read(t))
check("生成了 .dbak 备份", os.path.exists(a + ".dbak") and "old_name" in read(a + ".dbak"))
check("自动复查无残留", "已无" in out, out)

# 2. dry_run 不写盘
d = write("dry.py", "old_name = 1\n")
out = db.tool_bulk_replace({"old_string": "old_name", "new_string": "new_name",
                            "path": d, "dry_run": True})
check("预演不改文件", "old_name" in read(d), read(d))
check("预演提示", "预演" in out, out)

# 3. 找不到
out = db.tool_bulk_replace({"old_string": "not_here_xx", "new_string": "x", "path": TMP})
check("找不到时给提示", "没有找到" in out and "grep" in out, out)

# 4. 同一字符串
out = db.tool_bulk_replace({"old_string": "old_name", "new_string": "old_name", "path": TMP})
check("old==new 被拒", "相同" in out, out)

# 5. 单字符被拒
out = db.tool_bulk_replace({"old_string": "o", "new_string": "x", "path": TMP})
check("单字符被拒", "至少 2 个字符" in out, out)

# 6. 凭证文件：破甲版与 read/write 工具一致，不做特殊拦截
keyp = write("id_rsa", "old_name secret\n")
out = db.tool_bulk_replace({"old_string": "old_name", "new_string": "new_name",
                            "path": keyp})
check("凭证文件按同一策略处理（破甲版不特殊拦）",
      "new_name" in read(keyp), out)

# 7. max_files 截断提示
for i in range(3):
    write("many/f%d.py" % i, "old_name\n")
out = db.tool_bulk_replace({"old_string": "old_name", "new_string": "new_name",
                            "path": os.path.join(TMP, "many"), "max_files": 1})
check("max_files 只改一个", "1 个文件共 1 处" in out, out)
check("截断有提示", "只处理了前 1 个文件" in out, out)

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)