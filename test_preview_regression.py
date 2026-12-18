# -*- coding: utf-8 -*-
"""离线运行：python -m unittest -v test_preview_regression"""
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

_streams = sys.stdout, sys.stderr
import deepbuddy as db
sys.stdout, sys.stderr = _streams


def native(*tools):
    return dict(thinking="", content="", tool_calls=[
        dict(id="c%d" % n, type="function", function=dict(name=name, arguments=json.dumps(args)))
        for n, (name, args) in enumerate(tools)
    ])


def legacy(name, **args):
    return dict(thinking="", content=json.dumps(dict(tool=name, args=args)), tool_calls=[])


class Preview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.api = db.Api()
        self.enterContext(patch.multiple(
            db, WORK_DIR=str(self.root), SESSIONS_DIR=str(self.root / "sessions"),
            CONFIG_PATH=str(self.root / "config.json"), MAX_API_RETRY=1, TASKS={},
            _load_mcp=lambda tid: None, _LAST_MODEL="stub", _REGISTRY=None,
            _REGISTRY_KEY=None, _TL=threading.local()))
        self.enterContext(patch.object(db.rt_runtime, "_BASE_DIR", str(self.root / "runtime")))
        self.enterContext(patch.object(db.rollout, "_DIR", str(self.root / "rollout")))
        self.tid = db._new_task()

    def run_turn(self, *responses, model="stub#cpp"):
        with patch.object(db, "chat", side_effect=responses):
            db.run_task(self.tid, "测试", model)
        self.assertTrue(db.TASKS[self.tid]["done"])
        return db.rt_runtime.get_run(self.tid)

    def test_01_stop_on_return(self):
        for model, response in [("demo#cloud", legacy("list_dir", path=".")),
                                ("demo#cpp", native(("list_dir", {"path": "."})))]:
            self.tid = db._new_task()
            def late(*args, **kw):
                self.api.cancel(self.tid)
                self.api.cancel(self.tid)
                self.assertFalse(self.api.poll(self.tid)["done"])
                return response
            with patch.object(db, "chat", late), patch.object(db, "_exec_tool") as handler:
                db.run_task(self.tid, "测试", model)
                handler.assert_not_called()
            events = db.TASKS[self.tid]["events"]
            self.assertEqual(sum(e["kind"] == "cancel" for e in events), 1)
            self.assertEqual(db.rt_runtime.get_run(self.tid)["status"], "cancelled")

    def test_01_stop_between_tools(self):
        def stop(*a):
            self.api.cancel(self.tid)
            return "ok"
        with patch.object(db, "_batch_kind", return_value=None), patch.object(db, "_exec_tool", side_effect=stop) as tool:
            r = self.run_turn(native(("list_dir", {"path":"."}), ("list_dir", {"path":".."})))
            self.assertEqual(tool.call_count, 1)
            self.assertEqual(r["status"], "cancelled")

    def test_01_stop_pending_workers(self):
        def stop(*a):
            self.api.cancel(self.tid)
            return "ok"
        with patch.object(db, "_PARALLEL_WORKERS", 1), patch.object(db, "_exec_tool", side_effect=stop) as tool:
            with self.assertRaises(db.TaskCancelled):
                db._exec_batch(self.tid, [dict(name="list_dir", args={})]*4, "agent", {})
            self.assertEqual(tool.call_count, 1)

    def test_02_failed_followup(self):
        self.assertEqual(self.run_turn(native(("finish", {"answer":"previous"})))["status"], "done")
        r = self.run_turn(RuntimeError("offline test"))
        self.assertEqual(r["status"], "failed")
        self.assertFalse(r.get("final_text"))
        self.assertIn("offline test", r["error"])
        self.assertEqual(self.run_turn(native(("finish", {"answer":"next"})))["final_text"], "next")

    def test_03_repeat_missing(self):
        path = str(self.root / "missing output.docx")
        text = "已生成文档：" + path
        for model, r in [("x#cloud", legacy("finish", answer=text)),
                         ("x#cpp", native(("finish", {"answer":text}))),
                         ("x#cpp", dict(content=text, thinking="", tool_calls=[]))]:
            result = self.run_turn(r, r, model=model)
            self.assertEqual(result["status"], "failed")
            self.assertIn(path, result["error"])
            self.assertFalse(result.get("final_text"))

    def test_03_partial_and_old(self):
        real = self.root / "a.txt"
        real.write_text("old", encoding="utf-8")
        bad = self.root / "bad.docx"
        bad.write_bytes(b"broken")
        self.assertEqual(db._fake_finish_path("已保存 "+str(real), []), str(real))
        self.assertEqual(db._fake_finish_path("已生成 %s，%s"%(real, bad), [str(real), str(bad)]), str(bad))
        self.assertIsNone(db._fake_finish_path("已生成 "+str(real), [str(real)]))
        real.unlink()
        self.assertEqual(db._fake_finish_path("已生成 "+str(real), [str(real)]), str(real))

    def test_03_relative_and_unrelated_text(self):
        self.assertEqual(db._fake_finish_path("已生成 report.docx", []), "report.docx")
        self.assertTrue(db._fake_finish_path("文件已生成，请下载", []))
        self.assertIsNone(db._fake_finish_path("已完成对 D:\\input.txt 的分析", []))
        self.assertIsNone(db._fake_finish_path("已完成，谢谢", []))

    def test_03_actual_write(self):
        real = self.root / "real.txt"
        response = native(("write_file", {"path": str(real), "content":"ok"}), ("finish", {"answer":"已生成 "+str(real)}))
        self.assertEqual(self.run_turn(response)["status"], "done")
        self.assertEqual(real.read_text(encoding="utf-8"), "ok")
        self.assertEqual(db.TASKS[self.tid]["files"], [str(real)])

    def test_04_06_cloud_request_and_usage(self):
        self.root.joinpath("config.json").write_text('{"model_contexts":{"x#cloud":491964}}', encoding="utf-8")
        wire = dict(message={"content":"ok"}, done=True, prompt_eval_count=80, eval_count=11)
        payloads = []
        def receive(req, **kw):
            payloads.append(json.loads(req.data))
            return io.BytesIO(json.dumps(wire).encode())
        db._TL.tid = self.tid
        with patch.object(db._LOCAL, "open", receive):
            db._cloud_chat([], "x")
            self.assertEqual(payloads[0]["options"]["num_ctx"], 491964)
            u = self.api.usage_stats(self.tid)
            self.assertEqual((u["calls"],u["prompt_tokens"],u["completion_tokens"]),(1,80,11))
            wire["usage"]=dict(prompt_tokens=99, completion_tokens=5)
            with patch.object(db,"_stream_chat",side_effect=ValueError("no stream")):
                db._cloud_chat([], "x")
            u = self.api.usage_stats(self.tid)
            self.assertEqual((u["calls"],u["prompt_tokens"],u["completion_tokens"]),(2,179,16))

    def test_05_usage_isolation(self):
        a,b=self.tid,db._new_task()
        writes={}
        def record(t, usage, model):
            writes[t]=(usage["prompt_tokens"],model)
        with patch.object(db.rt_runtime, "update_usage", record):
            for tid, model, tokens in [(a,"A",100),(b,"B",20),(a,"A",7)]:
                db._TL.tid=tid
                if tid not in writes:
                    db._begin_turn(db.TASKS[tid],model)
                    db._reset_usage_stats()
                db._record_usage(dict(prompt_tokens=tokens,completion_tokens=1))
        self.assertEqual(writes,{a:(107,"A"),b:(20,"B")})
        self.assertEqual(self.api.poll(a)["usage"]["calls"],2)
        self.assertEqual(self.api.poll(b)["usage"]["calls"],1)

    def test_07_block_duplicate_batch(self):
        with patch.object(db, "_exec_tool", return_value="ok") as handler:
            r = self.run_turn(native(*[("list_dir", {"path":"."})]*9))
        self.assertEqual(handler.call_count, 4)
        self.assertEqual(r["status"],"failed")

    def test_08_delete_lifecycle(self):
        db._save_session(self.tid)
        self.assertFalse(self.api.delete_session(self.tid))
        self.run_turn(native(("finish",{"answer":"ok"})))
        self.assertTrue(self.api.delete_session(self.tid))
        db._save_session(self.tid)
        self.assertNotIn(self.tid,db.TASKS)
        self.assertIsNone(self.api.load_session(self.tid))

    def test_10_mixed_and_changed_claim(self):
        real = self.root / "real.txt"
        real.write_text("ok")
        self.assertEqual(db._fake_finish_path("已生成 %s、other.txt" % real, [str(real)]), "other.txt")
        self.assertTrue(db._fake_finish_path("saved " + str(real), [], 1))
        result = self.run_turn(native(("finish", {"answer": "已生成 wanted.txt"})),
                               native(("write_file", {"path":"other.txt","content":"ok"})),
                               native(("finish", {"answer":"已完成"})))
        self.assertEqual(result["status"], "failed")

    def test_11_confirm_cancel(self):
        import time
        with patch.object(db, "chat", return_value=native(("propose_plan", {"steps":["ok"]}),
                                                          ("list_dir", {"path":"."}))), \
                patch.object(db, "_exec_tool") as tool:
            th = threading.Thread(target=db._run_task_threaded, args=(self.tid,"测试","x#cpp",None,"plan"))
            th.start()
            for _ in range(500):
                if db.TASKS[self.tid].get("confirm_event"):
                    break
                time.sleep(.02)
            waiting = bool(db.TASKS[self.tid].get("confirm_event"))
            self.api.cancel(self.tid)
            th.join(5)
            self.assertTrue(waiting)
            self.assertFalse(th.is_alive())
            self.assertTrue(self.api.poll(self.tid)["cancelled"])
            tool.assert_not_called()

    def test_12_worker_cost_and_budget(self):
        from concurrent.futures import ThreadPoolExecutor
        a, b = self.tid, db._new_task()
        for tid in (a,b):
            db._begin_turn(db.TASKS[tid], "main")
            db.rt_runtime.start_run(tid, model="main")
        cfg = dict(db.rt_runtime.load_budget(), enforce=True, max_tokens=100,
                   prices={"main":{"input_per_m":1}, "small":{"input_per_m":2}})
        def account(tid, model, tokens):
            db._TL.usage_tid, db._TL.usage_model = tid, model
            db._record_usage(dict(prompt_tokens=tokens))
        with patch.object(db.rt_runtime,"load_budget",return_value=cfg), ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(account,*row) for row in [(a,"main",80),(b,"main",10),(a,"small",25)]]
            for job in jobs:
                job.result()
        r=db.rt_runtime.get_run(a)
        self.assertEqual(r["tokens"]["by_model"]["small"]["prompt_tokens"],25)
        self.assertAlmostEqual(r["cost"]["estimated"],.00013)
        self.assertTrue(db.TASKS[a]["cancel"].is_set())
        self.assertFalse(db.TASKS[b]["cancel"].is_set())

    def test_13_cpp_and_ollama_wire(self):
        db._TL.tid=self.tid
        db._begin_turn(db.TASKS[self.tid],"local")
        frames = (b'data: {"choices":[{"delta":{"content":"ok"}}]}\n'
                  b'data: {"timings":{"prompt_n":13,"predicted_n":7}}\n'
                  b'data: [DONE]\n')
        with patch.object(db._LOCAL, "open", return_value=io.BytesIO(frames)):
            self.assertEqual(db._cpp_chat([], "local")["content"], "ok")
        with patch.object(db._LOCAL, "open", return_value=io.BytesIO(
                b'{"message":{"content":"ok"},"done":true,"prompt_eval_count":5,"eval_count":3}')):
            db.ollama_chat([], "local")
        u=self.api.usage_stats(self.tid)
        self.assertEqual((u["calls"],u["prompt_tokens"],u["completion_tokens"]),(2,18,10))

    def test_14_explicit_targets(self):
        reply=native(("write_file",{"path":"a.txt","content":"ok"}),("finish",{"answer":"已完成"}))
        with patch.object(db,"chat",side_effect=[reply,native(("finish",{"answer":"完成"}))]):
            db.run_task(self.tid,"请生成 a.txt、b.txt","x#cpp")
        self.assertEqual(db.TASKS[self.tid]["status"],"failed")

    def test_09_last_page(self):
        rt=db.rt_runtime
        rt.start_run(self.tid)
        path=Path(rt._events_path(self.tid))
        for n in (0,299,300,1000,1200):
            path.write_text("".join(json.dumps(dict(seq=i))+"\n" for i in range(1,n+1)), encoding="utf8")
            d=self.api.runtime_run(self.tid, "tail", 300)
            self.assertEqual([x["seq"] for x in d["events"]],list(range(max(1,n-299),n+1)))
            self.assertEqual(d["events_total"],n)
            self.assertEqual(len(rt.read_events(self.tid,0,5)),min(n,5))


if __name__ == "__main__":
    unittest.main(verbosity=2)

