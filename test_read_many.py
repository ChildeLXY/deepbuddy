# -*- coding: utf-8 -*-
"""read_file 多文件读取测试（v1.1.5）"""
import os
import sys
import tempfile

sys.path.insert(0, r"D:\DeepBuddy")
import deepbuddy as db

sys.stdout = sys.__stdout__
sys.stderr = sys.__stderr__

TMP = tempfile.mkdtemp(prefix="db_many_")
OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def write(name, body):
    p = os.path.join(TMP, name)
    open(p, "w", encoding="utf-8").write(body)
    return p


a = write("a.py", "ALPHA\n")
b = write("b.py", "BETA\n")
c = write("c.py", "GAMMA\n")

out = db.tool_read_file({"paths": [a, b, c]})
check("三个文件都读了", all(x in out for x in ("ALPHA", "BETA", "GAMMA")), out)
check("带路径标题", out.count("===") == 6, out[:200])

out = db.tool_read_file({"paths": [a, os.path.join(TMP, "missing.py"), b]})
check("缺失文件不影响其它", "ALPHA" in out and "BETA" in out and "不存在" in out, out[:300])

many = [write("m%d.py" % i, "X%d\n" % i) for i in range(10)]
out = db.tool_read_file({"paths": many})
check("超过 8 个有提示", "一次最多读 8 个" in out, out[-200:])

big = write("big.txt", "Z" * 50000)
out = db.tool_read_file({"paths": [big], "max_chars": 40000})
check("总上限截断", len(out) <= 30100, len(out))

out = db.tool_read_file({"path": a})
check("单文件 path 仍可用", out.strip() == "ALPHA", out)

out = db.tool_read_file({})
check("空参数给提示", "path" in out and "paths" in out, out)

print("\n==== %d passed, %d failed ====" % (len(OK), len(FAIL)))
sys.exit(1 if FAIL else 0)