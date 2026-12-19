# -*- coding: utf-8 -*-
"""
w7 成本/回合效率优化 · 回归测试（R2）
=====================================
覆盖：
1. 系统前缀逐字节稳定：动态元素（工作目录/日期/平台）不进 system；
2. 工具 schema 名称顺序跨两次构建确定性一致；
3. 系统提示与 schema 体量相对基线下降（不回退）；
4. 全部工具名仍保留在系统提示（契约 G 兜底）；
5. 读取结果缓存：文件未改动复用结果，改动后自动失效；
6. 最终答复简洁化指引已进入 FC 规则。
"""
import hashlib
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

_saved_out, _saved_err = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
import ctx_budget  # noqa: E402
sys.stdout, sys.stderr = _saved_out, _saved_err

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def _system():
    return db.SYSTEM_PROMPT_FC + db.EXPERTS["general"]["prompt"] + db._MODE_PROMPTS_FC.get("agent", "")


# 1. 前缀稳定性：system 两次构建逐字节一致，且不含动态元素
sys1, sys2 = _system(), _system()
check("system 两次构建逐字节一致", sys1 == sys2)
check("system 前缀 hash 稳定",
      hashlib.sha256(sys1.encode("utf-8")).hexdigest() ==
      hashlib.sha256(sys2.encode("utf-8")).hexdigest())
check("system 不含动态工作目录", db.WORK_DIR not in sys1)
import datetime as _dt
check("system 不含当前日期", _dt.datetime.now().strftime("%Y-%m-%d") not in sys1)
check("system 不含平台名", sys.platform not in sys1)

# 2. schema 名称顺序确定性
names_a = [t["function"]["name"] for t in db._schema_now("agent")]
names_b = [t["function"]["name"] for t in db._schema_now("agent")]
check("默认 schema 名称顺序稳定", names_a == names_b)
groups_a = [t["function"]["name"] for t in db._schema_now("agent", list(db._TOOL_GROUPS))]
groups_b = [t["function"]["name"] for t in db._schema_now("agent", list(db._TOOL_GROUPS))]
check("全量 schema 名称顺序稳定", groups_a == groups_b)

# 3. 体量回归（基线：FC system 1021 / prose 2696 / core schema 2373）
fc_tokens = ctx_budget.estimate_text(sys1)
prose = db.SYSTEM_PROMPT.split("【可用工具】", 1)[1].split("【受限内容】", 1)[0]
prose_tokens = ctx_budget.estimate_text(prose)
core_schema = db._schema_now("agent")
core_tokens = sum(ctx_budget.estimate_text(__import__("json").dumps(t["function"], ensure_ascii=False))
                  for t in core_schema)
check("FC system 体量低于基线（<950）", fc_tokens < 950, fc_tokens)
check("散文工具表体量低于基线（<2000）", prose_tokens < 2000, prose_tokens)
check("核心 schema 体量低于基线（<2280）", core_tokens < 2280, core_tokens)

# 4. 契约 G：所有工具名仍在系统提示里
missing = [n for n in db.TOOLS if n not in db.SYSTEM_PROMPT]
check("全部工具名保留在系统提示", not missing, missing)

# 5. 读取结果缓存：未改动复用，改动失效
tmp = tempfile.mkdtemp(prefix="db_r2_read_")
p = os.path.join(tmp, "note.txt")
with open(p, "w", encoding="utf-8") as f:
    f.write("第一行\n第二行\n")
before = dict(db._READ_CACHE)
r1 = db.tool_read_file({"path": p})
r2 = db.tool_read_file({"path": p})
check("未改动重复读返回一致结果", r1 == r2)
check("读取缓存已写入", len(db._READ_CACHE) > len(before))
stamp1 = db._file_stamp(p)
with open(p, "a", encoding="utf-8") as f:
    f.write("第三行\n")
stamp2 = db._file_stamp(p)
r3 = db.tool_read_file({"path": p})
check("文件改动后缓存自动失效（stamp 变化）", stamp1 != stamp2)
check("改动后读到新内容", "第三行" in r3, r3)

# 6. 简洁化指引
check("FC 规则含结论+产物路径指引", "产物路径" in db._FC_RULES)
check("系统提示含不复述过程指引", "不复述过程" in db.SYSTEM_PROMPT_FC)

print("\nRESULT pass=%d fail=%d" % (len(OK), len(FAIL)))
if FAIL:
    print("FAILED:", "; ".join(FAIL))
sys.exit(1 if FAIL else 0)
