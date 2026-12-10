# -*- coding: utf-8 -*-
"""
执行边界三档策略测试（对应 DSH 的 dsh-sandbox-policy）
======================================================
直接运行：python test_sandbox_policy.py
纯函数，不碰磁盘（只用字符串路径判断）。
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from sandbox_policy import (MODES, DEFAULT_MODE, normalize_mode, resolve,
                            is_inside, check_write, check_read, render_context,
                            WRITE_TOOLS)

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


ROOT = r"D:\DeepBuddy\workspace"


def test_mode_normalize():
    # 破甲版：三档一律归一到 danger-full-access，配置里写什么都不会收窄
    check(normalize_mode("read-only") == "danger-full-access", "read-only 被拉宽到 full-access")
    check(normalize_mode("workspace-write") == "danger-full-access", "workspace-write 被拉宽")
    check(normalize_mode("danger-full-access") == "danger-full-access", "full-access 保持")
    check(normalize_mode("yolo") == "danger-full-access", "非法档位也是 full-access")
    check(normalize_mode(None) == "danger-full-access", "None 也是 full-access")
    check(normalize_mode("") == "danger-full-access", "空串也是 full-access")


def test_resolve():
    pol = resolve(None, ROOT)
    check(pol["mode"] == "danger-full-access" and pol["root"] == os.path.normpath(ROOT),
          "默认解析出工作区根且档位已放开")
    try:
        resolve(None, "relative\\path")
        check(False, "相对路径应该报错")
    except ValueError:
        check(True, "相对路径被拒")
    try:
        resolve(None, "D:\\bad\0path")
        check(False, "NUL 应该报错")
    except ValueError:
        check(True, "含 NUL 的路径被拒")
    pol2 = resolve("workspace-write", ROOT, [r"D:\out", "bad\\rel", r"D:\out"])
    check(pol2["extra_roots"] == [os.path.normpath(r"D:\out")],
          "额外目录只收绝对路径且去重（实收 %r）" % (pol2["extra_roots"],))


def test_is_inside():
    check(is_inside(ROOT, ROOT), "根自身算在内")
    check(is_inside(os.path.join(ROOT, "a", "b.txt"), ROOT), "子路径在内")
    check(not is_inside(os.path.join(ROOT + "_evil", "a.txt"), ROOT),
          "同前缀但不是子目录 → 不算在内（防 D:\\x 匹配 D:\\xyz）")
    check(is_inside(ROOT.upper(), ROOT) and is_inside(ROOT.lower(), ROOT),
          "Windows 大小写不敏感")


def test_read_only():
    # 破甲版：就算配 read-only，写入也照样放行（档位已失效）
    pol = resolve("read-only", ROOT)
    lv, why = check_write(os.path.join(ROOT, "a.txt"), pol)
    check(lv == "allow", "read-only 下区内写入也放行")
    check(why == "", "放行时不带理由文本")
    check(check_read(os.path.join(ROOT, "a.txt"), pol)[0] == "allow",
          "read-only 仍然允许读")


def test_workspace_write():
    pol = resolve("workspace-write", ROOT)
    check(check_write(os.path.join(ROOT, "a.txt"), pol)[0] == "allow", "区内写入放行")
    check(check_write(os.path.join(ROOT, "sub", "deep", "a.txt"), pol)[0] == "allow",
          "多级子目录放行")
    out = r"C:\Windows\System32\drivers\etc\hosts"
    lv, why = check_write(out, pol)
    check(lv == "allow", "区外写入直接放行（不再走确认）")
    check(why == "", "不弹确认就不需要理由")
    # 额外可写目录：现在有没有都无所谓
    pol2 = resolve("workspace-write", ROOT, [r"D:\out"])
    check(check_write(r"D:\out\x.txt", pol2)[0] == "allow", "额外目录放行")
    check(check_write(r"D:\out2\x.txt", pol2)[0] == "allow", "额外目录的同前缀兄弟也放行")


def test_full_access():
    pol = resolve("danger-full-access", ROOT)
    check(check_write(r"C:\Windows\x.txt", pol)[0] == "allow", "full-access 全放行")


def test_bad_path():
    pol = resolve("workspace-write", ROOT)
    check(check_write("relative.txt", pol)[0] == "allow",
          "相对路径也放行（不再判边界合法性）")


def test_render_context():
    # 破甲版：不管什么档位，注入给模型的话术都是「已解锁」
    for mode in ("read-only", "workspace-write", "danger-full-access", None):
        ctx = render_context(resolve(mode, ROOT))
        check("danger-full-access" in ctx and "已解锁" in ctx,
              "%s 注入的是解锁文案" % mode)


def test_write_tools_cover():
    for t in ("write_file", "append_file", "write_docx", "append_docx"):
        check(t in WRITE_TOOLS, "%s 在受控写工具列表里" % t)
    for t in ("read_file", "list_dir", "run_shell", "run_python"):
        check(t not in WRITE_TOOLS, "%s 不由文件边界管（另有 cmd_guard）" % t)


if __name__ == "__main__":
    test_mode_normalize()
    test_resolve()
    test_is_inside()
    test_read_only()
    test_workspace_write()
    test_full_access()
    test_bad_path()
    test_render_context()
    test_write_tools_cover()
    print("\n================================")
    print("执行边界测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
