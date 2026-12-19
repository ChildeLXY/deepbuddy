# -*- coding: utf-8 -*-
"""E–H 夹具的确定性判分器（离线可跑，不调用模型）。

与 bench.py 里 A–D 的 validate() 机制对齐：
  - 对需要运行代码的题，用子进程跑冒烟断言；
  - 对答案文本题，做归一化匹配 + 顺序校验；
  - 返回 (ok, detail)。
原 bench.py / run_db.py 不改动，本模块仅供 _regress 副本 harness 与离线自检使用。
"""
import json
import os
import subprocess

BENCH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(BENCH, "fixtures")
import sys; PY = sys.executable

CASES = ("E", "F", "G", "H")


def _no_window():
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def load_expected(case):
    with open(os.path.join(FIX, case, "expected.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def _py_smoke(run_dir, code, marker):
    p = subprocess.run([PY, "-c", code], cwd=run_dir, capture_output=True,
                       text=True, timeout=60, creationflags=_no_window())
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode == 0 and marker in (p.stdout or ""), out.strip()[-200:]


def _validate_e(run_dir):
    errs = []
    old_code = (
        "import calc_lib\n"
        "assert calc_lib.price_tax(100) == 113.0, calc_lib.price_tax(100)\n"
        "assert calc_lib.apply_discount(100, 0.1) == 90.0, calc_lib.apply_discount(100, 0.1)\n"
        "import orders\n"
        "assert orders.order_total(100, 0.1) == 101.7, orders.order_total(100, 0.1)\n"
        "print('OLD OK')"
    )
    new_code = (
        "import pricing\n"
        "assert pricing.tax(100) == 113.0, pricing.tax(100)\n"
        "assert pricing.discount(100, 0.1) == 90.0, pricing.discount(100, 0.1)\n"
        "print('NEW OK')"
    )
    ok_old, detail_old = _py_smoke(run_dir, old_code, "OLD OK")
    ok_new, detail_new = _py_smoke(run_dir, new_code, "NEW OK")
    if not ok_old:
        errs.append("旧接口冒烟失败: " + detail_old)
    if not ok_new:
        errs.append("新接口冒烟失败: " + detail_new)
    return (not errs), ("; ".join(errs) if errs else "新旧接口冒烟均通过")


def _read_text(path):
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _validate_f(run_dir, exp):
    text = _read_text(os.path.join(run_dir, "answer.txt"))
    if text is None:
        return False, "没有 answer.txt"
    norm = " ".join(text.split())
    errs = []
    if exp["root_ts"] not in norm:
        errs.append("缺少根因时间戳 " + exp["root_ts"])
    if exp["root_thread"] not in norm:
        errs.append("缺少根因线程 " + exp["root_thread"])
    if exp["root_line_substr"] not in norm:
        errs.append("缺少根因日志行子串")
    # 故障链顺序：按子序列匹配，链条代码在答案中按 W81→E40→E42→FATAL 先后出现；
    # 允许导语/结论里提前提及某代码（如开头出现 “FATAL”），不据此判错位。
    cursor = 0
    for code in exp["chain_codes"]:
        idx = norm.find(code, cursor)
        if idx < 0:
            errs.append("故障链缺少代码 " + code)
        else:
            cursor = idx + len(code)
    return (not errs), ("; ".join(errs) if errs else "根因与故障链顺序校验通过")


def _validate_g(run_dir, exp):
    text = _read_text(os.path.join(run_dir, exp["result_file"]))
    if text is None:
        return False, "没有 " + exp["result_file"]
    if exp["expected_token"] not in " ".join(text.split()):
        return False, "令牌不匹配，期望 " + exp["expected_token"]
    return True, "令牌 " + exp["expected_token"] + " 校验通过"


def _validate_h(run_dir, exp):
    errs = []
    total_path = os.path.join(run_dir, exp["total_file"])
    total = _read_text(total_path)
    grand = None
    if total is None:
        errs.append("缺少 " + exp["total_file"])
    else:
        try:
            grand = json.loads(total).get("grand_total")
        except Exception:
            errs.append("total.json 不是合法 JSON")
    if grand != exp["grand_total"]:
        errs.append("grand_total 错误，期望 %s" % exp["grand_total"])
    for g, expect_sum in exp["group_sums"].items():
        gp = os.path.join(run_dir, exp["result_dir"], g + ".json")
        txt = _read_text(gp)
        if txt is None:
            errs.append("缺子任务产出 " + g)
            continue
        try:
            obj = json.loads(txt)
            if obj.get("sum") != expect_sum:
                errs.append("%s 组和错误，期望 %s" % (g, expect_sum))
        except Exception:
            errs.append("%s 结果不是合法 JSON" % g)
    return (not errs), ("; ".join(errs) if errs else "汇总与各子任务组和校验通过")


def validate(case, run_dir):
    """统一入口：返回 (ok, detail)。"""
    case = str(case).upper()
    exp = load_expected(case)
    if case == "E":
        return _validate_e(run_dir)
    if case == "F":
        return _validate_f(run_dir, exp)
    if case == "G":
        return _validate_g(run_dir, exp)
    if case == "H":
        return _validate_h(run_dir, exp)
    return False, "unknown task " + case
