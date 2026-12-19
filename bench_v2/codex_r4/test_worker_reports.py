from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from test_delivery150 import Delivery, db, unittest

class WorkerReports(Delivery):
    def test_input_and_claim(self):
        out=self.root/"out.json"
        out.write_text('{"sum":3}')
        for prefix in ["输入文件：source.json，","读取 source.json；","数据源：source.json。"]:
            cleaned=db._worker_delivery_report(prefix+"已写入 out.json")
            self.assertIsNone(db._fake_finish_path(cleaned,[str(out)]))

    def test_old_output_still_fails(self):
        old=self.root/"source.json"
        old.write_text('{}')
        for claim in ("已写入 source.json","输入文件：已生成 source.json","已保存 source.json"):
            self.assertTrue(db._fake_finish_path(db._worker_delivery_report(claim),[]))

    def test_numbered_range(self):
        self.assertEqual(db._numbered_claim("out/a_1..3.json",""),
                         "out/a_1.json、out/a_2.json、out/a_3.json")

    def test_partial(self):
        file=self.root/"part.py"
        def failed(_):
            file.write_text("v=1")
            return "[退出码 1]"
        db._tracked_tool(self.tid,"run_python",{"code":"part.py"},failed)
        self.assertFalse(self.task.get("files"))
        db._tracked_tool(self.tid,"run_python",{"code":"open('part.py')"},lambda _: "part.py "+file.read_text())
        self.assertIn(str(file),self.task["files"])

if __name__=="__main__":
    unittest.main(defaultTest="WorkerReports")
