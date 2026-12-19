"""Offline prefix tests. Set DB_BENCH_C to a real bench_v2 C result for the live gate."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

streams = sys.stdout, sys.stderr
import deepbuddy as db
sys.stdout, sys.stderr = streams


class CachePrefix(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(
            db, WORK_DIR=str(root), SESSIONS_DIR=str(root / "sessions"),
            CONFIG_PATH=str(root / "config.json"), MAX_API_RETRY=1, TASKS={},
            _load_mcp=lambda tid: None, _mcp_tools=lambda: [], _LAST_MODEL="stub",
            _REGISTRY=None, _REGISTRY_KEY=None, _TL=threading.local()))
        self.enterContext(patch.object(db.rt_runtime, "_BASE_DIR", str(root / "runtime")))
        self.enterContext(patch.object(db.rollout, "_DIR", str(root / "rollout")))

    def test_actual_requests(self):
        hashes = []
        for task, marker in (("读文件", "env-one"), ("运行测试", "env-two")):
            tid = db._new_task()
            with patch.object(db, "_system_context", return_value=marker), \
                 patch.object(db, "_chat_tools", return_value=dict(
                     content="", thinking="", tool_calls=[dict(id="one", type="function",
                     function=dict(name="finish", arguments='{"answer":"ok"}'))])) as chat:
                db.run_task(tid, task, "stub#cpp")
            args = chat.call_args.args
            messages, tools = args[1], args[-1]
            self.assertEqual(messages[0]["role"], "system")
            self.assertNotIn(marker, messages[0]["content"])
            self.assertNotIn(db.WORK_DIR, messages[0]["content"])
            self.assertIn(marker, messages[1]["content"])
            self.assertNotIn(marker, str(db.TASKS[tid]["history"]))
            data = json.dumps([messages[0], tools], ensure_ascii=False).encode()
            hashes.append(hashlib.sha256(data).hexdigest())
        self.assertEqual(hashes[0], hashes[1])

    def test_tools(self):
        names = lambda groups: [t["function"]["name"] for t in db._schema_now("agent", groups)]
        self.assertEqual(names([]), list(db._CORE_TOOLS) + ["plan","check","finish"])
        groups = db._session_tools("打开浏览器制作 PPT，再让蜂群写文档")
        active = names(db._session_tools("继续", groups))
        self.assertTrue({"browser_open", "write_pptx", "swarm", "write_docx"} <= set(active))
        self.assertNotIn("computer_click", active)
        self.assertNotIn("browser_open", db._json_prompt([], {}))
        self.assertIn("computer_click", db._json_prompt([], {"tool_groups":["computer"]}))
        self.assertNotIn("write_file", [x["function"]["name"] for x in db._schema_now("ask")])
        self.assertEqual(names(groups), names(reversed(groups)))

    def test_image(self):
        parts = [{"type":"image_url","image_url":{"url":"example"}}]
        msg = db._request_turn({"content":parts}, {})
        self.assertEqual(len(parts), 1)
        self.assertEqual(msg["content"][0], parts[0])
        self.assertIn(db.WORK_DIR, msg["content"][-1]["text"])

    def test_effort(self):
        for explicit in ("", "high", "max", "disabled"):
            with patch.object(db, "_api_provider", return_value={"reasoning":explicit}):
                payload = db._api_payload([], "deepseek-v4-1-flash", "test", tools=db._schema_now("agent"))
                if explicit == "disabled":
                    self.assertEqual(payload["thinking"]["type"], "disabled")
                else:
                    self.assertEqual(payload["reasoning_effort"], explicit or "low")

    def test_auto_accuracy_respects_override(self):
        db._TL.tid = db._new_task()
        db.TASKS[db._TL.tid]["accuracy_review"] = True
        with patch.object(db, "_api_provider", return_value={}):
            args = ([], "deepseek-v4-1-flash", "test")
            tools = db._schema_now("agent")
            self.assertEqual(db._api_payload(*args, tools=tools)["reasoning_effort"], "high")
            self.assertEqual(db._api_payload(*args, tools=tools, reasoning="low")["reasoning_effort"], "low")
            db.TASKS[db._TL.tid]["accuracy_review"] = False
            self.assertEqual(db._api_payload(*args, tools=tools)["reasoning_effort"], "low")
            self.assertEqual(db._api_payload(*args, tools=tools, reasoning="high")["reasoning_effort"], "high")
            self.assertEqual(db._api_payload(*args, tools=db._schema_now("agent", ["video"]))["reasoning_effort"], "max")

    def test_file_review(self):
        tid = db._new_task()
        root = Path(db.WORK_DIR)
        (root/"a.csv").write_text("123")
        result = root/"result.txt"
        result.write_text("y")
        db.TASKS[tid].update(files=[str(result)], request_text="分析 a.csv 最早的记录，写入 result.txt")
        msgs = []
        self.assertFalse(db._check_delivery(tid, "已生成 result.txt，来源 a.csv", msgs))
        self.assertIn('"y"', msgs[-1]["content"])
        with self.assertRaises(db.DeliveryError):
            db._check_delivery(tid, "已写入 result.txt，值为 x", msgs)
        result.write_text("x")
        self.assertTrue(db._check_delivery(tid, "已写入 result.txt，值为 x，来源 a.csv", msgs))

    def test_input_is_not_an_output(self):
        root = Path(db.WORK_DIR)
        for name in ("other.py", "main.py"):
            (root/name).write_text("pass")
        tid = db._new_task()
        db.TASKS[tid].update(files=[str(root/"main.py")], request_text="改名，不要修改 other.py。")
        self.assertTrue(db._check_delivery(tid, "已更新 main.py，other.py 未改"))
        with self.assertRaises(db.DeliveryError):
            db._check_delivery(tid, "已更新 main.py，已生成 other.py")

    def test_audit_malformed_call_rechecks(self):
        role = dict(id="a1", name="worker", text="ok", ok=True)
        def broken(*args):
            return dict(text="DSML", ok=True, model_rounds=1)
        with patch.object(db.swarm, "_one", broken):
            for conclusion in ("结论：通过", "结论：不通过", "DSML"):
                def chat(*args, **kwargs):
                    self.assertIsNone(kwargs["tools"])
                    return dict(content=conclusion)
                audit = db.swarm._verify("test", [role], "", chat, "stub", None, 10)
                self.assertEqual(audit["ok"], conclusion == "结论：通过")

    def test_audit_negation(self):
        for note, verdict in (("无需返工","pass"),("需返工","reject"),("不需要返工","pass")):
            with patch.object(db.swarm, "_one", return_value=dict(ok=True,text="结论：通过\n"+note)):
                result = db.swarm._verify("test", [], "", None, "stub", None, 10)
                self.assertEqual(result["verdict"],verdict)

    @unittest.skipUnless(os.getenv("DB_BENCH_C"), "requires bench_v2 C usage")
    def test_real_c(self):
        result = json.loads(Path(os.environ["DB_BENCH_C"]).read_text("utf8"))
        self.assertTrue(result["ok"])
        first = result["usage_calls"][0]
        self.assertGreater(first["k"], 0)
        self.assertLessEqual(first["p"], 3500)
        self.assertGreaterEqual(first["k"] / first["p"], .93)
        self.assertGreaterEqual(result["usage"]["cache_hit_pct"], 93)


if __name__ == "__main__":
    unittest.main()
