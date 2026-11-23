# -*- coding: utf-8 -*-
"""
有界输出 + 重复调用提醒测试（对应 DSH 的 dsh-output-retention / dsh-repeat-tool-reminder）
=====================================================================================
直接运行：python test_bounded_hints.py
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import ctx_budget as c

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


# ---------------------------------------------------------------- ItemRetainer
def test_item_retainer():
    r = c.ItemRetainer(3)
    kept = [r.push("item%d" % i)[0] for i in range(5)]
    check(kept == [True, True, True, False, False], "只保留前 3 项")
    fin = r.finish()
    check(fin["seen"] == 5 and fin["kept"] == 3, "seen/kept 准确")
    check(fin["omitted"] == 2, "省略数是精确数（2）")
    check(fin["items"] == ["item0", "item1", "item2"], "保留的是前 N 项")

    r0 = c.ItemRetainer(0)
    check(r0.push("x") == (False, True), "上限 0 时全部省略")
    check(r0.finish()["omitted"] == 1, "上限 0 的省略数")

    r_big = c.ItemRetainer(100)
    for i in range(3):
        r_big.push(i)
    f = r_big.finish()
    check(f["omitted"] == 0, "未超上限省略为 0")
    try:
        c.ItemRetainer(-1)
        check(False, "负数应报错")
    except ValueError:
        check(True, "负数上限被拒")


# ---------------------------------------------------------------- TextRetainer
def test_text_retainer_head():
    r = c.TextRetainer("head", 100).finish("A" * 500)
    check(r["text"] == "A" * 100, "head 只留前 100")
    check(r["omitted"] == 400 and r["total"] == 500, "省略数与总长准确")
    check(r["truncated"] is True, "超限标记 truncated")


def test_text_retainer_tail():
    r = c.TextRetainer("tail", 100).finish("B" * 500)
    check(r["text"] == "B" * 100, "tail 只留后 100")
    check(r["omitted"] == 400, "tail 省略数准确")


def test_text_retainer_head_tail():
    s = "头" * 60 + "中" * 300 + "尾" * 60
    r = c.TextRetainer("headTail", 60, 60).finish(s)
    check(r["text"] == "头" * 60 + "尾" * 60, "保留头尾各 60")
    check(r["omitted"] == 300, "中间 300 被省略")


def test_text_retainer_noop():
    s = "short"
    r = c.TextRetainer("head", 100).finish(s)
    check(r["text"] == s and r["omitted"] == 0 and r["truncated"] is False,
          "未超限原样返回")


def test_text_retainer_exact_edge():
    s = "x" * 100
    r = c.TextRetainer("head", 100).finish(s)
    check(r["truncated"] is False and r["omitted"] == 0, "刚好等于上限不截断")


def test_describe_omitted():
    check(c.describe_omitted(5) == "（已省略 5 个字符）", "精确措辞")
    check(c.describe_omitted(0) == "", "没有省略就不说话")
    check(c.describe_omitted(0, "项") == "", "0 项也不说话")
    check("项" in c.describe_omitted(3, "项"), "单位可换")


# ---------------------------------------------------------------- RepeatTracker
def test_repeat_tracker():
    t = c.RepeatTracker(threshold=2)
    a = {"path": "."}
    check(t.feed("list_dir", a) == "", "第 1 次不提醒")
    check(t.feed("list_dir", a) == "", "第 2 次不提醒")
    hint = t.feed("list_dir", a)
    check(bool(hint), "第 3 次开始提醒")
    check("list_dir" in hint and "3" in hint, "提醒里点明工具名与次数")
    check("换" in hint or "finish" in hint, "提醒给出替代做法")

    # 参数不同 → 重新计数
    t2 = c.RepeatTracker(2)
    t2.feed("list_dir", {"path": "."})
    t2.feed("list_dir", {"path": "."})
    check(t2.feed("list_dir", {"path": "work"}) == "", "参数变了重新计数")
    check(t2.feed("list_dir", {"path": "work"}) == "", "换参后第 2 次仍不提醒")
    check(bool(t2.feed("list_dir", {"path": "work"})), "同参第 3 次再提醒")

    # 键顺序无关
    t3 = c.RepeatTracker(2)
    t3.feed("x", {"a": 1, "b": 2})
    t3.feed("x", {"b": 2, "a": 1})
    check(bool(t3.feed("x", {"a": 1, "b": 2})), "dict 键顺序不影响判同")

    # 不同工具当然不算重复
    t4 = c.RepeatTracker(2)
    t4.feed("read_file", {"path": "a"})
    t4.feed("list_dir", {"path": "a"})
    check(t4.feed("list_dir", {"path": "a"}) == "", "不同工具各自计数")

    t5 = c.RepeatTracker(2)
    t5.feed("x", {"a": 1})
    t5.reset()
    check(t5.feed("x", {"a": 1}) == "", "reset 后从头计数")


if __name__ == "__main__":
    test_item_retainer()
    test_text_retainer_head()
    test_text_retainer_tail()
    test_text_retainer_head_tail()
    test_text_retainer_noop()
    test_text_retainer_exact_edge()
    test_describe_omitted()
    test_repeat_tracker()
    print("\n================================")
    print("有界输出与提醒测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
