# -*- coding: utf-8 -*-
"""bench_v2 E–H 夹具离线自检（不调用模型、不联网）。

校验内容：
  1. 夹具文件齐全（task.json / expected.json / 数据文件 / 参考解）；
  2. 参考解（_reference）在判分器下全部通过；
  3. 缺失/错误解在判分器下全部不通过；
  4. 夹具内部数据自洽（H 组和=明细求和；F 日志含根因与故障链；G 页面含令牌；E 旧接口齐备）。

风格对齐 D:\\DeepBuddy\\test_components.py：纯脚本，main() 打印 “N passed, M failed”，
退出码 0 全绿，1 有失败。
"""
import json
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
BENCH = os.path.join(os.path.dirname(HERE), "bench_v2")
FIX = os.path.join(BENCH, "fixtures")
REGRESS = os.path.join(BENCH, "_regress")
sys.path.insert(0, REGRESS)

import bench_validators as V  # noqa: E402

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def _copy_tree(src, dst, ignore_ref=False):
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("_reference") if ignore_ref else None)


def _overlay_reference(case, dst):
    ref = os.path.join(FIX, case, "_reference")
    if os.path.isdir(ref):
        shutil.copytree(ref, dst, dirs_exist_ok=True)


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------- 逐题结构与自洽性 ----------------

def check_e():
    d = os.path.join(FIX, "E")
    task = load_json(os.path.join(d, "task.json"))
    exp = load_json(os.path.join(d, "expected.json"))
    check("E task.json 题面/类型齐全", bool(task.get("prompt")) and bool(task.get("type")))
    legacy = open(os.path.join(d, "calc_lib.py"), encoding="utf-8").read()
    check("E 旧接口函数齐备", all(fn in legacy for fn in exp["old_api"]["functions"]))
    orders = open(os.path.join(d, "orders.py"), encoding="utf-8").read()
    check("E 调用方引用旧接口", "price_tax" in orders and "apply_discount" in orders)

    tmp = tempfile.mkdtemp(prefix="benchE_")
    try:
        _copy_tree(d, tmp, ignore_ref=True)
        ok, detail = V.validate("E", tmp)
        check("E 旧夹具（缺新接口）判不通过", not ok, detail)
        _overlay_reference("E", tmp)
        ok, detail = V.validate("E", tmp)
        check("E 参考解判通过", ok, detail)
        # 错误解：删掉旧接口模块
        os.remove(os.path.join(tmp, "calc_lib.py"))
        ok, detail = V.validate("E", tmp)
        check("E 缺旧接口模块判不通过", not ok, detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_f():
    d = os.path.join(FIX, "F")
    task = load_json(os.path.join(d, "task.json"))
    exp = load_json(os.path.join(d, "expected.json"))
    check("F task.json 题面/类型齐全", bool(task.get("prompt")) and bool(task.get("type")))
    log = open(os.path.join(d, exp["log_file"]), encoding="utf-8").read()
    check("F 日志含根因行", exp["root_line_substr"] in log)
    check("F 日志含故障链代码", all(c in log for c in exp["chain_codes"]))
    check("F 日志含干扰码", all(c in log for c in exp["decoys"]))

    tmp = tempfile.mkdtemp(prefix="benchF_")
    try:
        _copy_tree(d, tmp, ignore_ref=True)
        ok, detail = V.validate("F", tmp)
        check("F 无答案判不通过", not ok, detail)
        _overlay_reference("F", tmp)
        ok, detail = V.validate("F", tmp)
        check("F 参考解判通过", ok, detail)
        # 错误解：根因时间戳写错
        with open(os.path.join(tmp, "answer.txt"), "w", encoding="utf-8") as f:
            f.write("根因：2026-12-16 10:59:59 线程 order-pay 不存在的事件\n")
        ok, detail = V.validate("F", tmp)
        check("F 错误根因判不通过", not ok, detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_g():
    d = os.path.join(FIX, "G")
    task = load_json(os.path.join(d, "task.json"))
    exp = load_json(os.path.join(d, "expected.json"))
    check("G task.json 题面/类型齐全", bool(task.get("prompt")) and bool(task.get("type")))
    page = open(os.path.join(d, exp["page_file"]), encoding="utf-8").read()
    check("G 页面含期望令牌", exp["expected_token"] in page)
    check("G 页面无外部 CDN 依赖", ("http://" not in page and "https://" not in page))

    tmp = tempfile.mkdtemp(prefix="benchG_")
    try:
        _copy_tree(d, tmp, ignore_ref=True)
        ok, detail = V.validate("G", tmp)
        check("G 无结果判不通过", not ok, detail)
        _overlay_reference("G", tmp)
        ok, detail = V.validate("G", tmp)
        check("G 参考解判通过", ok, detail)
        with open(os.path.join(tmp, exp["result_file"]), "w", encoding="utf-8") as f:
            f.write("TOKEN-0000000\n")
        ok, detail = V.validate("G", tmp)
        check("G 错误令牌判不通过", not ok, detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_h():
    d = os.path.join(FIX, "H")
    task = load_json(os.path.join(d, "task.json"))
    exp = load_json(os.path.join(d, "expected.json"))
    check("H task.json 题面/类型齐全", bool(task.get("prompt")) and bool(task.get("type")))
    # 明细求和自洽
    for g, expect_sum in exp["group_sums"].items():
        obj = load_json(os.path.join(d, exp["data_dir"], g + ".json"))
        check("H 明细求和=%s (%s)" % (expect_sum, g), sum(obj["items"]) == expect_sum)
    check("H 汇总值=各组和之和", exp["grand_total"] == sum(exp["group_sums"].values()))

    tmp = tempfile.mkdtemp(prefix="benchH_")
    try:
        _copy_tree(d, tmp, ignore_ref=True)
        ok, detail = V.validate("H", tmp)
        check("H 无子任务产出判不通过", not ok, detail)
        _overlay_reference("H", tmp)
        ok, detail = V.validate("H", tmp)
        check("H 参考解判通过", ok, detail)
        # 错误解：汇总数字写错
        with open(os.path.join(tmp, exp["total_file"]), "w", encoding="utf-8") as f:
            json.dump({"grand_total": exp["grand_total"] + 1}, f)
        ok, detail = V.validate("H", tmp)
        check("H 错误汇总判不通过", not ok, detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    check_e()
    check_f()
    check_g()
    check_h()
    n, m = len(OK), len(FAIL)
    print("%d passed, %d failed" % (n, m))
    sys.exit(0 if m == 0 else 1)


if __name__ == "__main__":
    main()
