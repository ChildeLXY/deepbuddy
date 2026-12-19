# -*- coding: utf-8 -*-
"""w6 蜂群 5 项优化的回归测试（第二轮评测）。

覆盖：
1. _WorkerFiles.complete 证据门：输入文件不再被误判为缺失交付产物；真正空交付仍被拦下。
2. 审计驳回返工通道：用过执行工具（run_python/run_shell）的角色被驳回后也能真正返工到通过。
3. worker 模板/产物 schema 收敛（模板文案与固定字段，见 SYS_WORKER）。
4. Strata 调度：不可达/超时显式快速回退云端并记录原因；冷却期内不重复探测；可达路径走本地。
5. 审计/汇总去重：只读轻量审计不再回灌原始上下文；汇总按角色去重。

直接运行：python test_swarm_opt_r2.py
"""
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import deepbuddy as db  # noqa: E402
import swarm  # noqa: E402


class EvidenceGate(unittest.TestCase):
    """优化 1：证据门区分输入文件与本轮交付产物。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.old_workdir = db.WORK_DIR
        db.WORK_DIR = self.tmp.name
        self.owners = {}
        os.makedirs(os.path.join(self.tmp.name, "groups"))
        with open(os.path.join(self.tmp.name, "groups", "group_1.json"), "w",
                  encoding="utf-8") as f:
            json.dump({"group": "group_1", "items": [59, 11, 83]}, f)

    def tearDown(self):
        db.WORK_DIR = self.old_workdir

    def _tx(self, rid="a1"):
        tx = db._WorkerFiles(None, rid, set(), threading.Event(), self.owners, db._swarm_tool)
        self.addCleanup(tx.close)
        return tx

    def test_input_reference_not_false_failure(self):
        tx = self._tx()
        tx.call("read_file", {"path": "groups/group_1.json"})
        tx.call("write_file", {"path": "results/group_1.json",
                               "content": '{"group":"group_1","sum":153}'})
        item = dict(ok=True, mode="work",
                    text="输入：groups/group_1.json；输出：results/group_1.json，sum=153，已回读核对。")
        tx.complete(item)
        self.assertTrue(item["ok"], item.get("error"))
        self.assertEqual(
            item["changed_files"],
            [os.path.join(self.tmp.name, "results", "group_1.json")])

    def test_empty_delivery_still_caught(self):
        tx = self._tx()
        tx.call("read_file", {"path": "groups/group_1.json"})
        item = dict(ok=True, mode="work",
                    text="已生成 results/group_9.json，但实际未写入任何产物")
        tx.complete(item)
        self.assertFalse(item["ok"])
        self.assertIn("交付证据", item["error"])


class RejectRerun(unittest.TestCase):
    """优化 2：驳回后真正返工，执行类角色不再被 EXEC_TOOLS 过滤空转。"""

    def test_reject_exec_worker_reruns_and_passes(self):
        audits = []
        calls = []

        def chat(messages, model, cancel, timeout, tools=None):
            sysmsg = messages[0]["content"]
            if "质量审计 Agent" in sysmsg:
                audits.append(1)
                if len(audits) == 1:
                    return {"content": "结论：不通过\n返工：a1", "tool_calls": []}
                return {"content": "结论：通过", "tool_calls": []}
            if not any(m.get("role") == "tool" for m in messages):
                return {"content": "", "tool_calls": [{
                    "id": "f1", "type": "function",
                    "function": {"name": "run_python",
                                 "arguments": '{"code":"print(153)"}'}}]}
            return {"content": "组和 sum=153，已写入 results/group_1.json", "tool_calls": []}

        def tool(name, args):
            calls.append(name)
            return "153"

        items, _wall, _merged, _msec = swarm.run(
            "并行核算", [{"name": "求和", "focus": "算 group_1"}],
            "", chat, "MAIN", verify=True, tool_fn=tool, schema=[{}], merge=False)

        self.assertEqual(items[0]["attempt"], 2)
        self.assertTrue(items[0]["ok"])
        self.assertTrue(items[0]["audit_ok"])
        self.assertIn("run_python", calls)
        self.assertEqual(len(audits), 2)


class StrataFallback(unittest.TestCase):
    """优化 4：Strata 不可达快速回退云端并记录原因，冷却期不重复探测。"""

    def setUp(self):
        db._STRATA_DOWN_UNTIL = 0.0
        db._STRATA_LAST_REASON = ""

    def _messages(self):
        return [{"role": "system",
                 "content": "你是 DeepBuddy 蜂群中的一名并发子 Agent「w」。"},
                {"role": "user", "content": "开始。"}]

    def test_unreachable_falls_back_to_cloud(self):
        opener = MagicMock()
        opener.open.side_effect = OSError("connection refused")
        cloud = MagicMock(return_value={"content": "cloud ok", "tool_calls": []})
        with patch.object(db, "_STRATA_HTTP", opener), patch.object(db, "chat", cloud):
            resp = db._swarm_chat(self._messages(), "local#strata", None, 10, None, fallback_model="main#api:cloud")
        self.assertEqual(resp["content"], "cloud ok")
        self.assertTrue(db._STRATA_LAST_REASON)
        model_arg = cloud.call_args.args[1] if cloud.call_args.args else cloud.call_args.kwargs["model"]
        self.assertEqual(model_arg, "main#api:cloud")

    def test_explicit_local_never_falls_back(self):
        with patch.object(db, "_strata_available", return_value=False), patch.object(db, "chat") as cloud:
            with self.assertRaises(RuntimeError):
                db._swarm_chat(self._messages(), "selected#strata", None, 10)
            cloud.assert_not_called()

    def test_cancel_does_not_trigger_fallback(self):
        with patch.object(db, "_strata_available", return_value=True), patch.object(db, "chat") as cloud, patch.object(db, "_strata_worker", side_effect=db.TaskCancelled()):
            with self.assertRaises(db.TaskCancelled):
                db._swarm_chat(self._messages(), "local#strata", None, 10, fallback_model="main")
            cloud.assert_not_called()

    def test_reachable_uses_strata(self):
        payload = {"data": [{"id": "strata-qwen", "owned_by": "strata"}]}
        cm = MagicMock()
        cm.__enter__.return_value = cm
        cm.read.return_value = json.dumps(payload)
        opener = MagicMock()
        opener.open.return_value = cm
        worker = MagicMock(return_value={"content": "strata ok", "tool_calls": []})
        with patch.object(db, "_STRATA_HTTP", opener), patch.object(db, "_strata_worker", worker):
            resp = db._swarm_chat(self._messages(), "strata-qwen#strata", None, 10, None)
        self.assertEqual(resp["content"], "strata ok")
        worker.assert_called_once()
        self.assertFalse(db._STRATA_LAST_REASON)

    def test_cooldown_skips_repeat_probe(self):
        opener = MagicMock()
        opener.open.side_effect = OSError("down")
        with patch.object(db, "_STRATA_HTTP", opener):
            self.assertFalse(db._strata_available())
            self.assertFalse(db._strata_available())
        self.assertEqual(opener.open.call_count, 1)


class LeanAudit(unittest.TestCase):
    """优化 5：轻量审计/汇总去重，不重复回灌原始上下文。"""

    def test_lean_verify_drops_raw_context(self):
        captured = {}

        def chat(messages, model, cancel, timeout, tools=None):
            captured["sys"] = messages[0]["content"]
            captured["task"] = messages[1]["content"]
            return {"content": "结论：通过", "tool_calls": []}

        role = dict(id="a1", name="w", text="组和 153", ok=True, mode="work",
                    changed_files=[], tool_calls=1, confidence="high")
        audit = swarm._verify("核算目标", [role], "原始上下文ABCXYZ", chat,
                              "stub", None, 10, lean=True)
        self.assertEqual(audit["verdict"], "pass")
        self.assertNotIn("原始上下文", captured["sys"])
        self.assertNotIn("原始上下文", captured["task"])
        self.assertIn("轻量审计", captured["task"])

    def test_merge_lean_runs_and_dedupes(self):
        captured = {}

        def chat(messages, model, cancel, timeout, tools=None):
            captured["sys"] = messages[0]["content"]
            return {"content": "共识：完成。", "tool_calls": []}

        items = [
            dict(id="a1", name="w1", text="结论 1", ok=True, mode="advice",
                 changed_files=[], tool_calls=1, confidence="high"),
            dict(id="a2", name="w2", text="结论 2", ok=True, mode="advice",
                 changed_files=[], tool_calls=1, confidence="high"),
        ]
        text, _secs = swarm._merge("目标", items, chat, "stub", None, 10,
                                   audit="通过", lean=True)
        self.assertIn("共识", text)
        self.assertIn("w1", captured["sys"])
        self.assertIn("w2", captured["sys"])

    def test_brief_strips_repeated_status(self):
        item = dict(name="w", ok=True, confidence="high", tool_calls=2,
                    changed_files=["a.txt"], text="成功。组和 659，证据齐全。")
        brief = swarm._handoff_brief(item, 360)
        self.assertNotIn("成功。组和", brief)
        self.assertIn("659", brief)


if __name__ == "__main__":
    unittest.main(verbosity=2)
