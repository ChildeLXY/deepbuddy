# -*- coding: utf-8 -*-
"""workspace_monitor.py —— 工作区监控 Agent（确定性，不烧 token）
================================================================
每 3 秒扫一次任务工作区，把「文件总数 / 新增 / 修改 / 删除 / 体积」推成
workspace 事件；前端执行图谱据此点亮「工作区」节点，并显示实时监控条。

为什么不用 LLM 做监控：监控要长期常驻、按秒级刷新，走模型既贵又慢；
这里只做可验证的事实采集，把「解读」留给用户点开节点时看。
"""
import os
import threading
import time

SKIP_DIRS = {"_runs", "_bg", "_sessions", "_long", "browser_profile", "node_modules",
             ".git", "__pycache__", "dist", "build", ".venv", "venv",
             "site-packages", ".idea", ".vscode"}
MAX_FILES = 3000
MAX_DEPTH = 7


def _snapshot(root):
    """返回 {相对路径: (mtime, size)}；目录不存在就返回空。"""
    out = {}
    if not os.path.isdir(root):
        return out
    root = os.path.abspath(root)
    base_depth = root.rstrip("\\/").count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        if dirpath.count(os.sep) - base_depth >= MAX_DEPTH:
            dirnames[:] = []
        for name in filenames:
            p = os.path.join(dirpath, name)
            try:
                st = os.stat(p)
            except Exception:
                continue
            out[os.path.relpath(p, root)] = (st.st_mtime, st.st_size)
            if len(out) >= MAX_FILES:
                return out
    return out


class WorkspaceMonitor(threading.Thread):
    def __init__(self, tid, root, emit, interval=3.0):
        threading.Thread.__init__(self, name="WorkspaceMonitor-%s" % tid, daemon=True)
        self.tid = tid
        self.root = root
        self.emit = emit
        self.interval = max(1.0, float(interval))
        self._stop_event = threading.Event()
        self._last = None

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                snap = _snapshot(self.root)
                sig = (len(snap), sum(m for m, _ in snap.values()))
                if self._last is None:
                    self._push(snap, [], [], 0.0)
                elif snap != self._last:
                    old = self._last
                    added = [k for k in snap if k not in old]
                    removed = [k for k in old if k not in snap]
                    changed = [k for k, v in snap.items()
                               if k in old and old[k] != v]
                    self._push(snap, added + changed, removed, 0.0)
                self._last = snap
            except Exception:
                pass
            self._stop_event.wait(self.interval)

    def _push(self, snap, changed, removed, _):
        size_mb = sum(s for _, s in snap.values()) / 1048576.0
        try:
            self.emit(self.tid, "workspace",
                      files=len(snap), changed=changed[:12],
                      changed_n=len(changed), removed=removed[:12],
                      removed_n=len(removed), size_mb=round(size_mb, 2),
                      root=os.path.abspath(self.root), ts=time.time())
        except Exception:
            pass


def start(tid, root, emit, interval=3.0):
    m = WorkspaceMonitor(tid, root, emit, interval)
    m.start()
    return m