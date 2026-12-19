import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

streams = sys.stdout, sys.stderr
import deepbuddy as db
import swarm
sys.stdout, sys.stderr = streams


class Delivery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.multiple(db, WORK_DIR=str(self.root), TASKS={}))
        self.tid = db._new_task()
        self.task = db.TASKS[self.tid]

    def test_indexed_claim(self):
        self.task.update(request_text="核算 file_1.json … file_4.json，写入 out/file_k.json",
                         pending_delivery=["已生成 out/file_k.json"], files=[])
        (self.root/"out").mkdir()
        for i in (1,2,3,4):
            file=self.root/"out"/f"file_{i}.json"
            file.write_text("{}")
            self.task["files"].append(str(file))
        self.assertTrue(db._check_delivery(self.tid,"完成"))
        self.task["files"].pop(1)
        with self.assertRaises(db.DeliveryError):
            db._check_delivery(self.tid,"完成")

    def test_literal_and_range(self):
        for name in ("file_k.json","file_1.json","other_k.json"):
            self.assertEqual(name,db._numbered_claim(name,"写入 "+name))
        self.assertEqual(db._numbered_claim("part_i.csv","part_02.csv 至 part_03.csv 输出 part_i.csv"),
                         "part_02.csv、part_03.csv")

    def test_existing_inputs(self):
        out=self.root/"report.txt"
        out.write_text("ok")
        for name,verb in [("src.html","打开"),("events.log","在")]:
            (self.root/name).write_text("old")
            self.task.update(request_text=verb+" "+name+" 里获取数据，写入 report.txt",files=[str(out)])
            self.assertTrue(db._check_delivery(self.tid,"已生成 report.txt，来源 "+name))
        with self.assertRaises(db.DeliveryError):
            db._check_delivery(self.tid,"已生成 events.log")

    def test_worker_prefix(self):
        seen=[]
        def chat(messages,*a,**kw):
            seen.append(messages)
            return {"content":"完成"}
        swarm.run("复查", [dict(name="甲",focus="测试"),dict(name="乙",focus="检查")],
                  "说明",chat,"stub",merge=False,verify=False)
        self.assertEqual(len(seen),2)
        self.assertEqual(seen[0][0],seen[1][0])
        self.assertNotEqual(seen[0][1],seen[1][1])


if __name__=="__main__":
    unittest.main()
