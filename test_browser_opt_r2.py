# -*- coding: utf-8 -*-
"""R2 浏览器工具稳定性调优单测（离线、headless、本地 HTML，不联网）。

覆盖：
- 超时基线被压到有界范围（动作 8s / 等待 8s，重试上限 2）；
- 元素存在但隐藏时快速失败（不在隐藏元素上傻等 15~25s）；
- G 题夹具两步流程完整跑通（点「下一步」→ 填姓名 → 提交 → 取令牌）。
"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import browser_tools as bt

PAGE = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<div id="step1">
  <button id="next">下一步</button>
</div>
<div id="step2" style="display:none">
  <input id="name" type="text" placeholder="请输入姓名"/>
  <button id="submit">提交</button>
</div>
<div id="result" style="display:none"></div>
<script>
document.getElementById('next').addEventListener('click', function () {
  document.getElementById('step1').style.display = 'none';
  document.getElementById('step2').style.display = 'block';
});
document.getElementById('submit').addEventListener('click', function () {
  var n = document.getElementById('name').value;
  document.getElementById('step2').style.display = 'none';
  var r = document.getElementById('result');
  r.style.display = 'block';
  r.textContent = 'TOKEN-7X2K9:' + n;
});
</script>
</body></html>"""


class BrowserOptR2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.page = os.path.join(self.tmp.name, "page.html")
        with open(self.page, "w", encoding="utf-8") as f:
            f.write(PAGE)
        self.url = "file:///" + self.page.replace("\\", "/")
        self.bc = bt.BrowserSession(self.tmp.name, headless=True)
        self.addCleanup(self._close)

    def _close(self):
        try:
            self.bc.close()
        except Exception:
            pass

    def test_timeout_bounds(self):
        self.assertLessEqual(bt.ACTION_TIMEOUT_MS, 8000)
        self.assertLessEqual(bt.WAIT_VISIBLE_MS, 8000)
        self.assertLessEqual(bt.CLICK_RETRY, 2)

    def test_hidden_element_fast_fail(self):
        self.bc.call(self.bc.open, self.url, timeout=30)
        t0 = time.time()
        with self.assertRaises(Exception) as ctx:
            self.bc.call(self.bc.wait, "#name", seconds=2)
        elapsed = time.time() - t0
        self.assertLess(elapsed, 4.0, "隐藏元素等待未快速失败，耗时 %.2fs" % elapsed)
        self.assertIn("不可见", str(ctx.exception))

    def test_g_flow_passes(self):
        self.bc.call(self.bc.open, self.url, timeout=30)
        self.bc.call(self.bc.click, "#next", "", timeout=8)
        self.bc.call(self.bc.type, "基准测试", selector="#name", timeout=8)
        self.bc.call(self.bc.click, "#submit", "", timeout=8)
        result = self.bc.call(self.bc.extract, "#result")
        self.assertIn("TOKEN-7X2K9", result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
