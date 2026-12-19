# -*- coding: utf-8 -*-
"""R2：--version / --selftest CLI 入口单测（无 GUI、隔离目录、退出码语义）。"""
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

_streams = sys.stdout, sys.stderr
import deepbuddy as db
sys.stdout, sys.stderr = _streams


class CliParse(unittest.TestCase):
    def test_parse_version(self):
        opts = db._cli_parse(["--version"])
        self.assertTrue(opts["version"])
        self.assertFalse(opts["selftest"])

    def test_parse_selftest_options(self):
        opts = db._cli_parse(["--selftest", "--selftest-out", "r.json",
                              "--data-dir", "D:/tmp/selftest"])
        self.assertTrue(opts["selftest"])
        self.assertEqual(opts["selftest_out"], "r.json")
        self.assertEqual(opts["data_dir"], "D:/tmp/selftest")

    def test_version_exit_code(self):
        captured = []
        with patch.object(db, "_cli_emit", lambda t: captured.append(t)):
            code = db._cmd_version()
        self.assertEqual(code, 0)
        self.assertTrue(any(db.APP_VERSION in t for t in captured))


class Selftest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _run(self, opts):
        return db._cmd_selftest(opts)

    def test_selftest_all_ok_exit_zero(self):
        out_file = os.path.join(self.tmp.name, "selftest.json")
        opts = {"selftest": True, "selftest_out": out_file,
                "data_dir": os.path.join(self.tmp.name, "data")}
        code = self._run(opts)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(out_file))
        with open(out_file, encoding="utf-8") as f:
            result = json.load(f)
        self.assertTrue(result["ok"], result.get("errors"))
        self.assertEqual(result["version"], db.APP_VERSION)
        self.assertGreaterEqual(len(result["checks"]), 5)
        for c in result["checks"]:
            self.assertTrue(c["ok"], "%s: %s" % (c["name"], c["detail"]))

    def test_selftest_failure_exit_nonzero(self):
        def boom(*a, **k):
            raise RuntimeError("runtime down")

        with patch.object(db.rt_runtime, "list_runs", side_effect=boom):
            code = self._run({"selftest": True, "selftest_out": None, "data_dir": None})
        self.assertEqual(code, 1)

    def test_selftest_out_file_written_on_failure(self):
        out_file = os.path.join(self.tmp.name, "fail.json")

        def boom(*a, **k):
            raise RuntimeError("runtime down")

        with patch.object(db.rt_runtime, "list_runs", side_effect=boom):
            code = db._cmd_selftest({"selftest": True, "selftest_out": out_file,
                                     "data_dir": None})
        self.assertEqual(code, 1)
        self.assertTrue(os.path.isfile(out_file))
        with open(out_file, encoding="utf-8") as f:
            result = json.load(f)
        self.assertFalse(result["ok"])
        self.assertIn("runtime", [c["name"] for c in result["checks"]])

    def test_selftest_does_not_open_window(self):
        # 自检路径不应触碰 webview 窗口启动；断言未调用 webview.start
        with patch.object(db.webview, "start") as start:
            db._cmd_selftest({"selftest": True, "selftest_out": None, "data_dir": None})
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main(verbosity=2)
