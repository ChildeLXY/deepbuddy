# -*- coding: utf-8 -*-
"""v1.16 工程能力（P0 五项）测试：project_doc / apply_patch / execpolicy / rollout+resume / worktree"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

_out, _err = sys.stdout, sys.stderr
sys.path.insert(0, r"D:\DeepBuddy")

import deepbuddy as db
import project_doc
import apply_patch
import execpolicy
import rollout
import worktree_util
import tool_args
import fc_protocol as fc

sys.stdout, sys.stderr = _out, _err

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name
          + (("  -> " + str(detail)) if (detail and not cond) else ""))


TMP = tempfile.mkdtemp(prefix="db_v116_")

# ======================================================== 1. project_doc
root = os.path.join(TMP, "proj")
os.makedirs(os.path.join(root, "sub", "deep"))
with open(os.path.join(root, "AGENTS.md"), "w", encoding="utf-8") as f:
    f.write("根目录约定：提交前跑测试\n")
with open(os.path.join(root, "sub", "DEEPBUDDY.md"), "w", encoding="utf-8") as f:
    f.write("子目录约定：一律用 apply_patch 改代码\n")
with open(os.path.join(root, "sub", "CLAUDE.md"), "w", encoding="utf-8") as f:
    f.write("这份应被 DEEPBUDDY.md 压住，不加载\n")

docs = project_doc.find_docs(os.path.join(root, "sub", "deep"))
check("向上找到两层说明文件", len(docs) == 2, docs)
check("根在前子目录在后", docs and docs[0].endswith("AGENTS.md") and docs[1].endswith("DEEPBUDDY.md"), docs)
loaded = project_doc.load(os.path.join(root, "sub", "deep"))
rendered = project_doc.render(loaded)
check("render 包含两份内容", "根目录约定" in rendered and "子目录约定" in rendered)
check("同目录优先级压住 CLAUDE.md", "这份应被" not in rendered)
check("根排在前", rendered.index("根目录约定") < rendered.index("子目录约定"))
empty_dir = os.path.join(TMP, "noproj")
os.makedirs(empty_dir)
check("没有说明文件时返回空串", project_doc.render(project_doc.load(empty_dir)) == "")

# ======================================================== 2. apply_patch
work = os.path.join(TMP, "work")
os.makedirs(work)
app_py = os.path.join(work, "app.py")
with open(app_py, "w", encoding="utf-8") as f:
    f.write("def main():\n    print('old')\n    return 0\n")

patch_ok = """*** Begin Patch
*** Add File: note.txt
+hello
+world
*** Update File: app.py
@@ def main():
     print('old')
-    return 0
+    print('new')
+    return 1
*** Delete File: gone.txt
*** End Patch
"""
# 删除目标先建出来
with open(os.path.join(work, "gone.txt"), "w", encoding="utf-8") as f:
    f.write("bye\n")

ok, msg, changed = apply_patch.apply_patch_text(patch_ok, work)
check("补丁应用成功", ok, msg)
check("新增文件内容正确", open(os.path.join(work, "note.txt"), encoding="utf-8").read() == "hello\nworld\n")
check("修改文件内容正确", "print('new')" in open(app_py, encoding="utf-8").read()
      and "return 1" in open(app_py, encoding="utf-8").read())
check("删除文件已消失", not os.path.exists(os.path.join(work, "gone.txt")))
check("回执列出 3 个文件", all(x in msg for x in ("A note.txt", "M app.py", "D gone.txt")), msg)

before = open(app_py, encoding="utf-8").read()
bad_patch = """*** Begin Patch
*** Update File: app.py
@@
-    return 999
+    return 2
*** End Patch
"""
ok2, msg2, _ = apply_patch.apply_patch_text(bad_patch, work)
check("上下文不匹配时失败", not ok2, msg2)
check("失败时报出文件名和块号", "app.py" in msg2 and "第 1 块" in msg2, msg2)
check("原子性：原文件未变", open(app_py, encoding="utf-8").read() == before)

atomic_patch = """*** Begin Patch
*** Update File: app.py
@@
-    return 1
+    return 7
*** Update File: missing.py
@@
-x
+y
*** End Patch
"""
ok3, msg3, _ = apply_patch.apply_patch_text(atomic_patch, work)
check("一块失败整份不落盘", (not ok3) and open(app_py, encoding="utf-8").read() == before, msg3)

move_patch = """*** Begin Patch
*** Update File: note.txt
*** Move to: renamed.txt
@@
 hello
-world
+there
*** End Patch
"""
ok4, msg4, _ = apply_patch.apply_patch_text(move_patch, work)
check("Move to 重命名生效", ok4 and os.path.exists(os.path.join(work, "renamed.txt"))
      and not os.path.exists(os.path.join(work, "note.txt")), msg4)
check("Move to 内容已更新", open(os.path.join(work, "renamed.txt"), encoding="utf-8").read() == "hello\nthere\n")

check("TOOLS 已注册 apply_patch", "apply_patch" in db.TOOLS)
check("tool_args 有 apply_patch 契约", tool_args.spec_of("apply_patch") is not None)
_schema_names = [s["function"]["name"] for s in fc.schema_for("agent")]
check("原生 schema 含 apply_patch", "apply_patch" in _schema_names)

old_work = db.WORK_DIR
db.WORK_DIR = work
try:
    r = db.tool_apply_patch({"patch": "*** Begin Patch\n*** Add File: via_tool.txt\n+ok\n*** End Patch"})
    check("tool_apply_patch 走通", os.path.exists(os.path.join(work, "via_tool.txt")) and "Success" in r, r)
finally:
    db.WORK_DIR = old_work

# ======================================================== 3. execpolicy
rules = [
    {"name": "git 只读", "action": "allow", "pattern": ["git", "status"]},
    {"name": "格式化", "action": "deny", "pattern": "format"},
    {"name": "注册表", "action": "ask", "pattern": "reg delete"},
]
r1 = execpolicy.evaluate("format D: /q", rules, burst=True)
check("命中 deny 规则", r1["action"] == "deny", r1)
check("破甲模式只记录不拦", r1["blocking"] is False and r1["burst"] is True, r1)
r2 = execpolicy.evaluate("format D: /q", rules, burst=False)
check("标准模式才 blocking", r2["blocking"] is True, r2)
r3 = execpolicy.evaluate("git status -s", rules, burst=False)
check("allow 规则命中", r3["action"] == "allow" and r3["blocking"] is False, r3)
r4 = execpolicy.evaluate("git statusx", rules)
check("前缀按 token 边界匹配", r4["action"] == "none", r4)
r5 = execpolicy.evaluate("reg delete HKLM\\Software", rules, burst=False)
check("ask 规则命中", r5["action"] == "ask" and r5["blocking"] is True, r5)
r6 = execpolicy.evaluate("echo hi", rules)
check("无规则命中返回 none", r6["action"] == "none", r6)

rp = os.path.join(TMP, "execpolicy.json")
with open(rp, "w", encoding="utf-8") as f:
    json.dump({"rules": rules}, f, ensure_ascii=False)
loaded_rules = execpolicy.load_rules(rp)
check("规则文件可加载", len(loaded_rules) == 3, loaded_rules)

lv, why = db._tool_guard("run_shell", {"command": "format D: /q"})
check("破甲模式下危险命令仍判 safe", lv == "safe", (lv, why))

_orig_eval_path = os.environ.get("DEEPBUDDY_EXECPOLICY")
os.environ["DEEPBUDDY_EXECPOLICY"] = rp
try:
    rollout.set_dir(os.path.join(TMP, "rollout"))
    tid_g = "abc123abc123"
    db.TASKS.pop(tid_g, None)
    lv2, why2 = db._tool_guard("run_shell", {"command": "format D: /q"}, tid=tid_g)
    evs = rollout.read_events(tid_g)
    check("破甲模式规则命中写进 rollout 审计", any(e.get("kind") == "policy_hit" and e.get("action") == "deny"
                                               and e.get("blocking") is False for e in evs), evs)
    check("破甲模式级别不受规则影响", lv2 == "safe", (lv2, why2))
    db.TASKS.pop(tid_g, None)
finally:
    if _orig_eval_path is None:
        os.environ.pop("DEEPBUDDY_EXECPOLICY", None)
    else:
        os.environ["DEEPBUDDY_EXECPOLICY"] = _orig_eval_path

# ======================================================== 4. rollout + resume
rdir = os.path.join(TMP, "rollout2")
rollout.set_dir(rdir)
tid = "abcdef123456"
check("rollout 写入事件", rollout.append_event(tid, "tool_call", tool="read_file", args="a.py"))
check("rollout 拒绝非法 tid", rollout.append_event("not-a-tid", "x") is False)
evs = rollout.read_events(tid)
check("rollout 读回一致", len(evs) == 1 and evs[0]["tool"] == "read_file" and "ts" in evs[0], evs)
check("rollout 文件存在", os.path.isfile(rollout.path_for(tid)))

old_long = db.LONG_DIR
db.LONG_DIR = os.path.join(TMP, "long")
db.TASKS.setdefault("cafe12345678", {"events": [], "done": False, "cancel": threading.Event(),
                                      "title": "通宵封面", "mode": "long"})
saved = db._long_checkpoint("cafe12345678", [{"role": "system", "content": "s"},
                                             {"role": "user", "content": "做 40 张封面"},
                                             {"role": "assistant", "content": "x"},
                                             {"role": "user", "content": "继续"}],
                            12, time.time() + 3600, "m1", 8 * 3600)
check("检查点落盘", saved and os.path.isfile(os.path.join(db.LONG_DIR, "cafe12345678.json")))
evs2 = rollout.read_events("cafe12345678")
check("检查点写入 rollout", any(e.get("kind") == "checkpoint" and e.get("step") == 12 for e in evs2), evs2)

api = db.Api()
ckpts = api.long_checkpoints()
check("long_checkpoints 列出未完成任务",
      any(c["id"] == "cafe12345678" and c["step"] == 12 for c in ckpts), ckpts)

# resolve_long 参数校验
check("resume_long 拒绝非法 id", "error" in api.resume_long("../../etc"))
check("resume_long 不存在报错", "error" in api.resume_long("000000000000"))

# 用桩接管 run_task，验证 resume_long 把检查点原样交回 run_task
captured = {}
done_ev = threading.Event()


def _stub_run_task(tid_, user_text, model, atts=None, mode="agent", expert="general", resume=None):
    captured.update({"tid": tid_, "model": model, "mode": mode, "resume": resume})
    done_ev.set()


_orig_run_task = db.run_task
db.TASKS.pop("cafe12345678", None)   # 模拟进程重启后内存里没有这个任务
db.run_task = _stub_run_task
try:
    res = api.resume_long("cafe12345678")
    got = done_ev.wait(3)
    check("resume_long 启动成功", res.get("resumed") is True and res.get("step") == 12, res)
    check("resume 线程调到 run_task", got, captured)
    check("run_task 收到检查点消息", captured.get("resume") and
          len(captured["resume"].get("messages") or []) == 4, captured)
    check("恢复时沿用长任务模式与模型", captured.get("mode") == "long" and captured.get("model") == "m1", captured)
finally:
    db.run_task = _orig_run_task
    db.LONG_DIR = old_long
    db.TASKS.pop("cafe12345678", None)

# 已完成的检查点不算未完成
with open(os.path.join(TMP, "long", "done00000001.json"), "w", encoding="utf-8") as f:
    json.dump({"id": "done00000001", "title": "x", "done": True,
               "messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]}, f)
db.LONG_DIR = os.path.join(TMP, "long")
check("已完成的长任务不出现在断点列表", all(c["id"] != "done00000001" for c in api.long_checkpoints()))
db.LONG_DIR = old_long

# run_task 断点分支：真实组消息（把模型调用桩掉，只验证 messages 拼装）
cap2 = {}
_o_loop = db._run_native_loop
_o_apply = db._apply_model_ctx
_o_mcp = db._load_mcp


def _stub_loop(tid_, messages, model, mode, pol, cancel, deadline, budget_secs=0):
    cap2["messages"] = messages
    db._emit(tid_, "final", text="恢复完成")


db._run_native_loop = _stub_loop
db._apply_model_ctx = lambda m: None
db._load_mcp = lambda tid_: None
try:
    tid_r = db._new_task()
    db.TASKS[tid_r]["cancel"].clear()
    fake_ckpt = {
        "id": tid_r, "title": "通宵封面", "mode": "long", "model": "test-model",
        "step": 7, "budget_secs": 8 * 3600, "deadline": time.time(),
        "done": False, "saved_at": time.time(),
        "messages": [
            {"role": "system", "content": "旧 system"},
            {"role": "user", "content": "做 40 张封面"},
            {"role": "assistant", "content": "已做完 10 张"},
            {"role": "user", "content": "【工具 write_file 的执行结果】ok"},
        ],
    }
    db.run_task(tid_r, "", "test-model", None, "long", "general", resume=fake_ckpt)
    msgs = cap2.get("messages") or []
    check("断点恢复组出完整消息", len(msgs) == 5, len(msgs))
    check("恢复时换新 system 且只留一份", msgs and msgs[0]["role"] == "system"
          and msgs[0]["content"] != "旧 system" and sum(1 for m in msgs if m["role"] == "system") == 1,
          msgs[0] if msgs else None)
    check("恢复保留检查点里的历史消息", any(m.get("content") == "做 40 张封面" for m in msgs)
          and any(m.get("content") == "已做完 10 张" for m in msgs))
    check("恢复末尾带断点恢复提示", msgs and "断点恢复" in str(msgs[-1].get("content"))
          and "第 7 步" in str(msgs[-1].get("content")), msgs[-1] if msgs else None)
    check("恢复事件写进 rollout", any(e.get("kind") == "resume" and e.get("step") == 7
                                   for e in rollout.read_events(tid_r)))
finally:
    db._run_native_loop = _o_loop
    db._apply_model_ctx = _o_apply
    db._load_mcp = _o_mcp
    db.TASKS.pop(tid_r, None)

# ======================================================== 5. worktree
repo = os.path.join(TMP, "wtproj")
os.makedirs(repo)
git_env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
subprocess.run(["git", "init", "-q"], cwd=repo, env=git_env, check=True)
with open(os.path.join(repo, "a.txt"), "w", encoding="utf-8") as f:
    f.write("v1\n")
subprocess.run(["git", "add", "a.txt"], cwd=repo, env=git_env, check=True)
subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, env=git_env, check=True)

check("识别 git 仓库", worktree_util.is_repo(repo))
wt_base = os.path.join(TMP, "wt")
r = worktree_util.create(repo, "fix-ui", base_dir=wt_base)
check("创建 worktree 成功", r["ok"] and os.path.isdir(r["path"]), r)
if r["ok"]:
    check("worktree 里有仓库文件", os.path.isfile(os.path.join(r["path"], "a.txt")))
    with open(os.path.join(r["path"], "a.txt"), "w", encoding="utf-8") as f:
        f.write("改坏了\n")
    check("副本改动不影响原工作区", open(os.path.join(repo, "a.txt"), encoding="utf-8").read() == "v1\n")
    lst = worktree_util.list_worktrees(repo)
    check("list 显示两份 worktree", lst["ok"] and len(lst["worktrees"]) >= 2, lst)
    rm = worktree_util.remove(repo, r["path"], force=True)
    check("移除 worktree 成功", rm["ok"] and not os.path.exists(r["path"]), rm)
    check("移除副本后原工作区仍在", open(os.path.join(repo, "a.txt"), encoding="utf-8").read() == "v1\n")

nr = worktree_util.create(os.path.join(TMP, "noproj2"), "x", base_dir=wt_base)
check("非 git 目录明确报错", (not nr["ok"]) and "不是 git 仓库" in nr["message"], nr)
check("TOOLS 已注册 worktree", "worktree" in db.TOOLS)
check("tool_args 有 worktree 契约", tool_args.spec_of("worktree") is not None)
_schema_names2 = [s["function"]["name"] for s in fc.schema_for("agent")]
check("原生 schema 含 worktree", "worktree" in _schema_names2)

old_work = db.WORK_DIR
db.WORK_DIR = TMP
try:
    rmsg = db.tool_worktree({"action": "list", "path": repo})
    check("tool_worktree list 走通", "worktree" in rmsg, rmsg)
finally:
    db.WORK_DIR = old_work

# ======================================================== 汇总
print("\n=================================")
print("v1.16 工程能力测试：通过 %d，失败 %d" % (len(OK), len(FAIL)))
if FAIL:
    print("失败项：" + "、".join(FAIL))
    sys.exit(1)
print("=================================")
try:
    shutil.rmtree(TMP, ignore_errors=True)
except Exception:
    pass