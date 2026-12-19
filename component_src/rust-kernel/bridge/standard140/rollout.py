# -*- coding: utf-8 -*-
"""
DeepBuddy · 运行事件流（rollout）
==================================
参考 openai/codex 的 rollout 思路（Apache-2.0，独立实现）：
把任务里发生过的事件按行写进 `<工作区>/_rollout/<tid>.jsonl`，
一行一个 JSON（时间 + 类型 + 关键字段）。

用途：
  1. 长任务跑了一夜，第二天能逐条回看哪一步做了什么、花了多久；
  2. 进程被杀/崩溃后，配合 `_long/<tid>.json` 检查点做断点排查；
  3. 只做记录，不参与任何权限判定——破甲模式下照常全量记录，
     不拦任何调用。
"""

import json
import os
import re
import threading
import time

__all__ = ["set_dir", "rollout_dir", "path_for", "append_event",
           "read_events", "list_rollouts"]

_LOCK = threading.Lock()
_DIR = None
_TID_RE = re.compile(r"^[0-9a-f]{12}$")


def set_dir(path):
    """自定 rollout 目录（测试用）；传 None 恢复默认。"""
    global _DIR
    _DIR = path


def rollout_dir(base_dir=None):
    if _DIR:
        return _DIR
    if base_dir:
        return os.path.join(base_dir, "_rollout")
    try:
        import deepbuddy  # 延迟导入避免循环依赖
        return os.path.join(deepbuddy.WORK_DIR, "_rollout")
    except Exception:
        return os.path.join(os.getcwd(), "_rollout")


def path_for(tid, base_dir=None):
    return os.path.join(rollout_dir(base_dir), "%s.jsonl" % tid)


def append_event(tid, kind, base_dir=None, **data):
    """追加一条事件。任何异常都吞掉——记录层绝不能影响任务本身。"""
    tid = str(tid or "")
    if not _TID_RE.match(tid):
        return False
    try:
        rec = {"ts": round(time.time(), 3),
               "time": time.strftime("%Y-%m-%d %H:%M:%S"),
               "kind": str(kind)}
        for k, v in (data or {}).items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                rec[k] = v
            else:
                try:
                    rec[k] = str(v)[:1000]
                except Exception:
                    pass
        line = json.dumps(rec, ensure_ascii=False)
        p = path_for(tid, base_dir)
        with _LOCK:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return True
    except Exception:
        return False


def read_events(tid, limit=None, base_dir=None):
    tid = str(tid or "")
    if not _TID_RE.match(tid):
        return []
    p = path_for(tid, base_dir)
    out = []
    try:
        if not os.path.isfile(p):
            return []
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(json.loads(ln))
                except Exception:
                    continue
    except Exception:
        return []
    if limit:
        return out[-int(limit):]
    return out


def list_rollouts(base_dir=None):
    d = rollout_dir(base_dir)
    try:
        names = [n for n in os.listdir(d) if n.endswith(".jsonl")]
    except Exception:
        return []
    return [{"id": n[:-6], "size": os.path.getsize(os.path.join(d, n))}
            for n in names]