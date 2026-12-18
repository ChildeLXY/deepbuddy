# -*- coding: utf-8 -*-
"""DeepBuddy Runtime 2.0（v1.4.0 内核）

统一任务运行记录（Run）、事件流（Event）、检查点（Checkpoint）、
产物索引（Artifact Store）、预算与成本统计，以及蜂群 5.0 预览的自适应路由。

落盘目录（默认 <数据根>/runtime）：
  runs/<run_id>.json      运行元数据（状态、模型、Token、费用、预算、产物索引）
  runs/<run_id>.jsonl     统一协议事件流（seq / run_id / ts / time / kind / ...）
  checkpoints/<run_id>.json  断点消息（可用于恢复）
  artifacts/<run_id>/...  工具的完整文本产物（Artifact Store）
  budget.json             任务级预算、单价表、蜂群分级配置

设计原则：与 Rust 探索版共享同一份事件/元数据字段；任何统计失败都不能影响主任务。
"""
import json
import os
import re
import threading
import time

SCHEMA_VERSION = 1
_BASE_DIR = None
_LOCK = threading.RLock()

_SKIP_EVENT_KINDS = {"think_delta", "think_start", "long_progress"}
_TERMINAL = {"done", "failed", "cancelled"}
_MAX_EVENTS_RETURN = 2000
_MAX_ARTIFACTS = 120

_DEFAULT_BUDGET = {
    "max_tokens": 0,           # 0 = 不限
    "max_cost_usd": 0.0,       # 0 = 不限
    "max_wall_secs": 0,        # 0 = 不限
    "enforce": False,          # 预览：默认只提示不强制终止
    "prices": {},              # {"模型名|default": {"input_per_m":0,"cached_input_per_m":0,"output_per_m":0}}
    "swarm_adaptive": True,    # 蜂群 5.0 预览：自适应路由
    "swarm_worker_model": "",  # 非空时子 Agent 用轻量模型，规划/审计/汇总仍用主模型
}


def _now():
    return time.time()


def _fmt_time(ts=None):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts is not None else _now()))


def init(base_dir):
    """设置数据根目录并做一次崩溃恢复（把上次残留的 running 标成 interrupted）。"""
    global _BASE_DIR
    with _LOCK:
        _BASE_DIR = os.path.abspath(base_dir) if base_dir else None
    try:
        recover_interrupted()
    except Exception:
        pass


def configure(base_dir):
    """测试用：只设置数据根目录，不触发恢复。"""
    global _BASE_DIR
    with _LOCK:
        _BASE_DIR = os.path.abspath(base_dir) if base_dir else None


def _root():
    global _BASE_DIR
    if not _BASE_DIR:
        _BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_runtime")
    return _BASE_DIR


def _runs_dir():
    p = os.path.join(_root(), "runs")
    os.makedirs(p, exist_ok=True)
    return p


def _ckpt_dir():
    p = os.path.join(_root(), "checkpoints")
    os.makedirs(p, exist_ok=True)
    return p


def _artifacts_dir():
    p = os.path.join(_root(), "artifacts")
    os.makedirs(p, exist_ok=True)
    return p


def _run_path(run_id):
    return os.path.join(_runs_dir(), "%s.json" % _safe_id(run_id))


def _events_path(run_id):
    return os.path.join(_runs_dir(), "%s.jsonl" % _safe_id(run_id))


def _ckpt_path(run_id):
    return os.path.join(_ckpt_dir(), "%s.json" % _safe_id(run_id))


def _budget_path():
    return os.path.join(_root(), "budget.json")


def _safe_id(run_id):
    s = re.sub(r"[^0-9A-Za-z_-]+", "_", str(run_id or ""))[:64]
    return s or "run"


def _atomic_write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, default=str)
    os.replace(tmp, path)


def _read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _meta_defaults(meta):
    meta.setdefault("schema", SCHEMA_VERSION)
    meta.setdefault("run_id", "")
    meta.setdefault("title", "")
    meta.setdefault("user_text", "")
    meta.setdefault("status", "running")
    meta.setdefault("mode", "agent")
    meta.setdefault("expert", "general")
    meta.setdefault("model", "")
    meta.setdefault("workspace", "")
    meta.setdefault("started_at", 0.0)
    meta.setdefault("updated_at", meta.get("started_at") or _now())
    meta.setdefault("finished_at", 0.0)
    meta.setdefault("duration_secs", 0.0)
    meta.setdefault("event_count", 0)
    meta.setdefault("next_seq", 1)
    meta.setdefault("tokens", {"calls": 0, "prompt_tokens": 0, "cached_tokens": 0,
                               "completion_tokens": 0, "total_tokens": 0,
                               "cache_hit_pct": 0.0})
    meta.setdefault("cost", {"currency": "USD", "estimated": 0.0, "pricing_configured": False})
    meta.setdefault("budget", {"used_tokens": 0, "used_wall_secs": 0.0, "used_cost_usd": 0.0,
                               "pct": 0.0, "over": False, "limits": {}})
    meta.setdefault("artifacts", [])
    meta.setdefault("checkpoint", {"step": 0, "saved_at": 0.0, "available": False})
    meta.setdefault("resumable", False)
    meta.setdefault("parent_run_id", "")
    meta.setdefault("attempt", 1)
    meta.setdefault("route", {})
    meta.setdefault("final_text", "")
    meta.setdefault("error", "")
    return meta


def _load_meta(run_id):
    m = _read_json(_run_path(run_id))
    if isinstance(m, dict):
        return _meta_defaults(m)
    return None


def _save_meta(meta):
    meta["updated_at"] = _now()
    _atomic_write(_run_path(meta.get("run_id", "")), meta)
    return meta


def _ensure_meta(run_id):
    meta = _load_meta(run_id)
    if meta is None:
        meta = _meta_defaults({
            "run_id": _safe_id(run_id),
            "title": "",
            "started_at": _now(),
            "status": "running",
        })
        _save_meta(meta)
    return meta


# ---------------- 预算 / 单价 / 蜂群分级配置 ----------------
def load_budget():
    data = _read_json(_budget_path(), {})
    out = dict(_DEFAULT_BUDGET)
    if isinstance(data, dict):
        for k in ("max_tokens", "max_cost_usd", "max_wall_secs", "enforce",
                  "swarm_adaptive", "swarm_worker_model"):
            if k in data:
                out[k] = data[k]
        if isinstance(data.get("prices"), dict):
            out["prices"] = data["prices"]
    try:
        out["max_tokens"] = max(0, int(out.get("max_tokens") or 0))
    except Exception:
        out["max_tokens"] = 0
    try:
        out["max_wall_secs"] = max(0, int(out.get("max_wall_secs") or 0))
    except Exception:
        out["max_wall_secs"] = 0
    try:
        out["max_cost_usd"] = max(0.0, float(out.get("max_cost_usd") or 0.0))
    except Exception:
        out["max_cost_usd"] = 0.0
    out["enforce"] = bool(out.get("enforce"))
    out["swarm_adaptive"] = bool(out.get("swarm_adaptive", True))
    out["swarm_worker_model"] = str(out.get("swarm_worker_model") or "").strip()
    return out


def save_budget(cfg):
    _atomic_write(_budget_path(), cfg)
    return cfg


def _norm_prices(raw):
    out = {}
    if not isinstance(raw, dict):
        return out
    for name, row in raw.items():
        if not isinstance(row, dict):
            continue
        key = str(name or "").strip()[:120]
        if not key:
            continue
        def _num(k):
            try:
                return max(0.0, float(row.get(k) or 0.0))
            except Exception:
                return 0.0
        out[key] = {
            "input_per_m": _num("input_per_m"),
            "cached_input_per_m": _num("cached_input_per_m"),
            "output_per_m": _num("output_per_m"),
        }
    return out


def set_budget(data):
    """更新预算/单价/蜂群分级配置，返回规范化后的完整配置。"""
    cur = load_budget()
    data = data if isinstance(data, dict) else {}
    if "max_tokens" in data:
        try:
            cur["max_tokens"] = max(0, int(data.get("max_tokens") or 0))
        except Exception:
            pass
    if "max_wall_secs" in data:
        try:
            cur["max_wall_secs"] = max(0, int(data.get("max_wall_secs") or 0))
        except Exception:
            pass
    if "max_cost_usd" in data:
        try:
            cur["max_cost_usd"] = max(0.0, float(data.get("max_cost_usd") or 0.0))
        except Exception:
            pass
    if "enforce" in data:
        cur["enforce"] = bool(data.get("enforce"))
    if "prices" in data:
        cur["prices"] = _norm_prices(data.get("prices"))
    if "swarm_adaptive" in data:
        cur["swarm_adaptive"] = bool(data.get("swarm_adaptive"))
    if "swarm_worker_model" in data:
        cur["swarm_worker_model"] = str(data.get("swarm_worker_model") or "").strip()[:120]
    save_budget(cur)
    return cur


def _price_for(model, prices):
    prices = prices if isinstance(prices, dict) else {}
    m = str(model or "").strip()
    row = None
    if m and isinstance(prices.get(m), dict):
        row = prices.get(m)
    elif m:
        # 允许模型名带 #api:xxx 后缀或版本后缀时按前缀匹配
        for k, v in prices.items():
            if isinstance(v, dict) and k != "default" and m.startswith(k):
                row = v
                break
    if row is None and isinstance(prices.get("default"), dict):
        row = prices.get("default")
    if not isinstance(row, dict):
        return None
    try:
        inp = float(row.get("input_per_m") or 0.0)
        cached = float(row.get("cached_input_per_m") or 0.0)
        out = float(row.get("output_per_m") or 0.0)
    except Exception:
        return None
    if inp <= 0 and cached <= 0 and out <= 0:
        return None
    return inp, cached, out


def estimate_cost(prompt_tokens, cached_tokens, completion_tokens, model="", prices=None):
    p = max(0, int(prompt_tokens or 0))
    c = min(p, max(0, int(cached_tokens or 0)))
    o = max(0, int(completion_tokens or 0))
    price = _price_for(model, prices if prices is not None else load_budget().get("prices"))
    if not price:
        return None
    inp, cached_rate, out = price
    cost = ((p - c) * inp + c * cached_rate + o * out) / 1_000_000.0
    return round(cost, 6)


def _budget_state(meta, cfg, now=None):
    tok = meta.get("tokens") or {}
    used_tokens = int(tok.get("total_tokens") or 0)
    started = float(meta.get("started_at") or 0)
    finished = float(meta.get("finished_at") or 0)
    now = now or _now()
    wall = max(0.0, (finished or now) - started) if started else 0.0
    cost = float((meta.get("cost") or {}).get("estimated") or 0.0)
    pcts = []
    over = False
    if cfg.get("max_tokens", 0) > 0:
        pcts.append(used_tokens * 100.0 / cfg["max_tokens"])
        over = over or used_tokens > cfg["max_tokens"]
    if cfg.get("max_cost_usd", 0.0) > 0:
        pcts.append(cost * 100.0 / cfg["max_cost_usd"])
        over = over or cost > cfg["max_cost_usd"]
    if cfg.get("max_wall_secs", 0) > 0:
        pcts.append(wall * 100.0 / cfg["max_wall_secs"])
        over = over or wall > cfg["max_wall_secs"]
    return {
        "used_tokens": used_tokens,
        "used_wall_secs": round(wall, 2),
        "used_cost_usd": round(cost, 6),
        "pct": round(max(pcts) if pcts else 0.0, 1),
        "over": bool(over),
        "enforce": bool(cfg.get("enforce")),
        "limits": {
            "max_tokens": int(cfg.get("max_tokens") or 0),
            "max_cost_usd": float(cfg.get("max_cost_usd") or 0.0),
            "max_wall_secs": int(cfg.get("max_wall_secs") or 0),
        },
    }


# ---------------- Run 生命周期 ----------------
def _archive_existing(run_id):
    """同一会话再次执行时，把上一次运行归档成独立 run_id，保留任务中心历史。"""
    old = _load_meta(run_id)
    if not old or not old.get("started_at"):
        return
    if int(old.get("event_count") or 0) <= 0 and old.get("status") in ("running", "queued"):
        return
    archived = "%s-%d" % (run_id, int(old.get("started_at") or 0))
    n = 1
    while os.path.isfile(_run_path(archived)):
        archived = "%s-%d-%d" % (run_id, int(old.get("started_at") or 0), n)
        n += 1
    old["run_id"] = archived
    old["archived_from"] = run_id
    old["resumable"] = bool((old.get("checkpoint") or {}).get("available")) or bool(old.get("user_text"))
    try:
        _atomic_write(_run_path(archived), old)
    except Exception:
        pass
    for src, dst in ((_events_path(run_id), _events_path(archived)),
                     (_ckpt_path(run_id), _ckpt_path(archived))):
        try:
            if os.path.isfile(src):
                os.replace(src, dst)
        except Exception:
            pass
    # 旧产物目录不搬迁，产物索引里保存的是绝对路径，任务中心按路径仍可打开
    try:
        if os.path.isfile(_run_path(run_id)):
            os.remove(_run_path(run_id))
    except Exception:
        pass


def start_run(run_id, user_text="", model="", mode="agent", expert="general",
              workspace="", title="", parent_run_id="", attempt=1, route=None, extra=None):
    rid = _safe_id(run_id)
    with _LOCK:
        _archive_existing(rid)
        now = _now()
        ttl = str(title or "").strip()
        if not ttl:
            ttl = str(user_text or "").strip().replace("\n", " ")[:24] or "附件任务"
        meta = _meta_defaults({
            "schema": SCHEMA_VERSION,
            "run_id": rid,
            "title": ttl[:60],
            "user_text": str(user_text or "")[:20000],
            "status": "running",
            "mode": mode if mode in ("agent", "plan", "ask", "long") else "agent",
            "expert": expert or "general",
            "model": str(model or ""),
            "workspace": str(workspace or ""),
            "started_at": now,
            "updated_at": now,
            "finished_at": 0.0,
            "duration_secs": 0.0,
            "event_count": 0,
            "next_seq": 1,
            "artifacts": [],
            "route": route if isinstance(route, dict) else {},
            "parent_run_id": str(parent_run_id or ""),
            "attempt": int(attempt or 1),
        })
        if extra and isinstance(extra, dict):
            for k, v in extra.items():
                if k not in ("events", "tokens"):
                    meta[k] = v
        _save_meta(meta)
        return meta


def append_event(run_id, event):
    """追加一条统一协议事件：{seq, run_id, ts, time, kind, ...}，跳过思考增量等高噪声事件。"""
    if not isinstance(event, dict):
        return None
    kind = str(event.get("kind") or "").strip()
    if not kind or kind in _SKIP_EVENT_KINDS:
        return None
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _ensure_meta(rid)
        seq = int(meta.get("next_seq") or 1)
        env = {"seq": seq, "run_id": rid, "ts": round(_now(), 3),
               "time": _fmt_time().split(" ")[-1], "kind": kind}
        for k, v in event.items():
            if k in ("seq", "run_id", "ts", "time"):
                continue
            if k == "kind":
                continue
            if k == "t" and "time" in env:
                continue
            env[k] = v
        try:
            line = json.dumps(env, ensure_ascii=False, default=str)
            with open(_events_path(rid), "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
        meta["next_seq"] = seq + 1
        meta["event_count"] = int(meta.get("event_count") or 0) + 1
        meta["updated_at"] = _now()
        if kind == "artifact":
            p = str(env.get("path") or "").strip()
            if p:
                _register_artifact_locked(meta, p, name=str(env.get("name") or ""),
                                          kind="file", tool=str(env.get("tool") or ""))
        elif kind == "error":
            meta["error"] = str(env.get("text") or env.get("error") or "")[:500]
        elif kind == "final":
            meta["final_text"] = str(env.get("text") or "")[:4000]
        # 事件元数据更新频率高，但单文件只有几百字节；直接原子写保证崩溃后可读
        try:
            _atomic_write(_run_path(rid), meta)
        except Exception:
            pass
    return env


def set_route(run_id, route):
    """记录蜂群 5.0 自适应路由决策到 Run 元数据。"""
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _ensure_meta(rid)
        meta["route"] = route if isinstance(route, dict) else {}
        _save_meta(meta)
        return meta["route"]


def update_usage(run_id, usage, model=""):
    """模型每次返回后同步累计 Token、缓存命中、费用估算与预算进度。"""
    if not isinstance(usage, dict):
        return None
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _ensure_meta(rid)
        p = int(usage.get("prompt_tokens") or 0)
        c = int(usage.get("completion_tokens") or 0)
        k = int(usage.get("cached_tokens") or 0)
        if p > 0 and k > p:
            k = p
        tok = {"calls": int(usage.get("calls") or 0),
               "prompt_tokens": p, "cached_tokens": k,
               "completion_tokens": c, "total_tokens": p + c,
               "cache_hit_pct": round(k * 100.0 / p, 1) if p > 0 else 0.0}
        obs = int(usage.get("cache_observed",p) or 0)
        tok.update(cache_observed=obs,cache_known=bool(obs),
                   cache_hit_pct=round(k*100.0/obs,1) if obs else 0.0,
                   request_tps=usage.get("request_tps"),decode_tps=usage.get("decode_tps"))
        meta["tokens"] = tok
        m = str(model or meta.get("model") or "")
        if model:
            meta["model"] = m
        cfg = load_budget()
        tok["unknown_calls"] = int(usage.get("unknown_calls") or 0)
        breakdown = usage.get("by_model") or {}
        if breakdown:
            tok["by_model"] = breakdown
            costs = [estimate_cost(row["prompt_tokens"], row["cached_tokens"],
                                   row["completion_tokens"], name, cfg.get("prices"))
                     for name, row in breakdown.items()]
            est = sum(x for x in costs if x is not None) if any(x is not None for x in costs) else None
        else:
            est = estimate_cost(p, k, c, m, cfg.get("prices"))
        meta["cost"] = {"currency": "USD", "estimated": round(est or 0.0, 6),
                        "pricing_configured": est is not None and (not breakdown or None not in costs)}
        meta["budget"] = _budget_state(meta, cfg)
        _save_meta(meta)
        return dict(meta["budget"],cost=dict(meta["cost"]))


def finish_run(run_id, status="done", error="", final_text=""):
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _load_meta(rid)
        if meta is None:
            return None
        now = _now()
        meta["status"] = status if status in ("done", "failed", "cancelled", "interrupted") else "done"
        if error:
            meta["error"] = str(error)[:1000]
        if meta["status"] != "done":
            meta["final_text"] = ""
        elif final_text:
            meta["final_text"] = str(final_text)[:4000]
        meta["finished_at"] = now
        started = float(meta.get("started_at") or now)
        meta["duration_secs"] = round(max(0.0, now - started), 2)
        ck = meta.get("checkpoint") or {}
        meta["resumable"] = bool(ck.get("available")) or bool(meta.get("user_text"))
        meta["budget"] = _budget_state(meta, load_budget(), now=now)
        _save_meta(meta)
        return meta


def recover_interrupted():
    """程序启动时扫描：上次异常退出留下的 running/queued 运行标为 interrupted。"""
    changed = []
    rd = _runs_dir()
    for fn in os.listdir(rd):
        if not fn.endswith(".json"):
            continue
        meta = _load_meta(fn[:-5])
        if meta and meta.get("status") in ("running", "queued", "resuming"):
            meta["status"] = "interrupted"
            meta["error"] = meta.get("error") or "程序上次退出时任务未完成"
            meta["finished_at"] = _now()
            meta["resumable"] = True
            meta["budget"] = _budget_state(meta, load_budget())
            _save_meta(meta)
            changed.append(meta.get("run_id"))
    return changed


def save_checkpoint(run_id, messages, step, model="", title="", extra=None):
    """保存可恢复的完整消息检查点（任意模式均可用；长任务另有 _long 检查点）。"""
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _ensure_meta(rid)
        data = {"run_id": rid, "step": int(step or 0), "saved_at": _now(),
                "model": str(model or meta.get("model") or ""),
                "title": str(title or meta.get("title") or "")[:60],
                "messages": list(messages or [])}
        if isinstance(extra, dict):
            data.update(extra)
        _atomic_write(_ckpt_path(rid), data)
        meta["checkpoint"] = {"step": data["step"], "saved_at": data["saved_at"],
                              "available": True, "model": data["model"]}
        meta["resumable"] = True
        _save_meta(meta)
        return True


def load_checkpoint(run_id):
    d = _read_json(_ckpt_path(run_id))
    if not isinstance(d, dict) or not isinstance(d.get("messages"), list):
        return None
    d.setdefault("run_id", _safe_id(run_id))
    d.setdefault("step", 0)
    d.setdefault("saved_at", 0.0)
    d.setdefault("title", "")
    return d


# ---------------- Artifact Store ----------------
def _artifact_id(path, tool=""):
    raw = "%s|%s" % (str(path), str(tool))
    # 稳定短 id：避免依赖 Python hash 随机化
    h = 2166136261
    for ch in raw.encode("utf-8", "ignore"):
        h = (h ^ ch) * 16777619 & 0xFFFFFFFF
    return "a-%08x" % h


def _register_artifact_locked(meta, path, name="", kind="", tool="", size=0, source="workspace"):
    rid = meta.get("run_id") or ""
    path = str(path or "").strip()
    if not path:
        return None
    arts = meta.setdefault("artifacts", [])
    for a in arts:
        if a.get("path") == path:
            return a
    if len(arts) >= _MAX_ARTIFACTS:
        return None
    if not size:
        try:
            size = os.path.getsize(path)
        except Exception:
            size = 0
    if not kind:
        ext = os.path.splitext(path.lower())[1]
        kind = "text" if ext in (".txt", ".md", ".json", ".csv", ".log") else "file"
    rec = {
        "id": _artifact_id(path, tool),
        "run_id": rid,
        "name": str(name or os.path.basename(path) or "产物")[:160],
        "path": path,
        "kind": kind,
        "tool": str(tool or "")[:60],
        "size": int(size or 0),
        "source": source,
        "created_at": _now(),
    }
    arts.append(rec)
    return rec


def register_artifact(run_id, path, name="", kind="", tool="", size=0, source="workspace"):
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _ensure_meta(rid)
        rec = _register_artifact_locked(meta, path, name=name, kind=kind, tool=tool,
                                        size=size, source=source)
        if rec:
            _save_meta(meta)
        return rec


def save_text_artifact(run_id, tool, text, path=""):
    """把完整工具输出/大段文本存入 Artifact Store（与 spill 文件并存），返回索引记录。"""
    rid = _safe_id(run_id)
    raw = str(text or "")
    if not raw:
        return None
    with _LOCK:
        meta = _ensure_meta(rid)
        out_dir = os.path.join(_artifacts_dir(), rid)
        os.makedirs(out_dir, exist_ok=True)
        aid = _artifact_id("%s|%s|%d" % (tool, rid, len(raw)), tool)
        target = os.path.join(out_dir, aid + ".txt")
        try:
            with open(target, "w", encoding="utf-8", errors="replace") as f:
                f.write(raw[:4 * 1024 * 1024])
        except Exception:
            target = path or target
        rec = _register_artifact_locked(meta, target, name="%s 输出（完整）" % (tool or "工具"),
                                        kind="text", tool=tool, size=len(raw.encode("utf-8", "ignore")),
                                        source="artifact_store")
        if rec and path:
            rec["spill_path"] = path
        _save_meta(meta)
        return rec


# ---------------- 查询 / 回放 / 删除 ----------------
def list_runs(limit=50, status="", query=""):
    out = []
    rd = _runs_dir()
    for fn in os.listdir(rd):
        if not fn.endswith(".json"):
            continue
        meta = _load_meta(fn[:-5])
        if not meta:
            continue
        if status and meta.get("status") != status:
            continue
        if query:
            q = str(query).lower()
            hay = (str(meta.get("title") or "") + " " + str(meta.get("user_text") or "") + " " +
                   str(meta.get("model") or "")).lower()
            if q not in hay:
                continue
        out.append(meta)
    out.sort(key=lambda m: float(m.get("updated_at") or m.get("started_at") or 0), reverse=True)
    try:
        limit = max(1, min(int(limit or 50), 200))
    except Exception:
        limit = 50
    return out[:limit]


def read_events(run_id, offset=0, limit=1000):
    from collections import deque
    p = _events_path(run_id)
    tail = offset == "tail"
    try:
        offset = 0 if tail else max(0, int(offset or 0))
        limit = max(1, min(int(limit or 1000), _MAX_EVENTS_RETURN))
    except (ValueError, TypeError):
        offset, limit = 0, 1000
    evs = deque(maxlen=limit)
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if offset:
                    offset -= 1
                    continue
                evs.append(event)
                if not tail and len(evs) == limit:
                    break
    except OSError:
        pass
    return list(evs)


def count_events(run_id):
    p = _events_path(run_id)
    n = 0
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    n += 1
    except Exception:
        pass
    return n


def get_run(run_id):
    meta = _load_meta(run_id)
    if meta is None:
        return None
    meta["events_total"] = count_events(run_id)
    meta["checkpoint"]["available"] = bool(meta["checkpoint"].get("available")) or os.path.isfile(_ckpt_path(run_id))
    return meta


def get_run_detail(run_id, offset=0, limit=1000):
    meta = get_run(run_id)
    if meta is None:
        return None
    events = read_events(run_id, offset=offset, limit=limit)
    return {"ok": True, "run": meta, "events": events,
            "artifacts": list(meta.get("artifacts") or []),
            "checkpoint": dict(meta.get("checkpoint") or {}),
            "events_total": meta.get("events_total", len(events))}


def delete_run(run_id):
    rid = _safe_id(run_id)
    with _LOCK:
        meta = _load_meta(rid)
        if meta is None:
            return False
        if meta.get("status") in ("running", "queued", "resuming"):
            return False
        for p in (_run_path(rid), _events_path(rid), _ckpt_path(rid)):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass
        ad = os.path.join(_artifacts_dir(), rid)
        if os.path.isdir(ad):
            try:
                for fn in os.listdir(ad):
                    try:
                        os.remove(os.path.join(ad, fn))
                    except Exception:
                        pass
                os.rmdir(ad)
            except Exception:
                pass
        return True


def list_artifacts(run_id="", limit=100):
    out = []
    with _LOCK:
        if run_id:
            meta = _load_meta(run_id)
            out = list((meta or {}).get("artifacts") or [])
        else:
            for meta in list_runs(limit=30):
                for a in meta.get("artifacts") or []:
                    rec = dict(a)
                    rec.setdefault("run_title", meta.get("title") or "")
                    out.append(rec)
    try:
        limit = max(1, min(int(limit or 100), 300))
    except Exception:
        limit = 100
    out.sort(key=lambda a: float(a.get("created_at") or 0), reverse=True)
    return out[:limit]


def budget_summary():
    cfg = load_budget()
    runs = list_runs(limit=200)
    total_observed = total_tokens = total_cached = total_prompt = total_completion = 0
    total_cost = 0.0
    by_status = {}
    pricing_any = False
    for m in runs:
        tok = m.get("tokens") or {}
        total_tokens += int(tok.get("total_tokens") or 0)
        observed = int(tok.get("cache_observed",0) or 0)
        if observed:
            total_observed += observed
            total_cached += int(tok.get("cached_tokens") or 0)
        total_prompt += int(tok.get("prompt_tokens") or 0)
        total_completion += int(tok.get("completion_tokens") or 0)
        cost = m.get("cost") or {}
        total_cost += float(cost.get("estimated") or 0.0)
        if cost.get("pricing_configured"):
            pricing_any = True
        st = m.get("status") or "unknown"
        by_status[st] = by_status.get(st, 0) + 1
    return {
        "ok": True,
        "budget": cfg,
        "summary": {
            "runs": len(runs),
            "by_status": by_status,
            "prompt_tokens": total_prompt,
            "cached_tokens": total_cached,
            "completion_tokens": total_completion,
            "total_tokens": total_tokens,
            "cache_known":bool(total_observed),"cache_observed":total_observed,
            "cache_hit_pct": round(total_cached * 100.0 / total_observed, 1) if total_observed else 0.0,
            "total_cost_usd": round(total_cost, 6),
            "pricing_configured": pricing_any,
        },
    }


# ---------------- 蜂群 5.0 预览：自适应路由 + 模型分级 ----------------
_MULTI_HINTS = ("调研", "分析", "对比", "重构", "实现", "开发", "优化", "修复", "架构",
                "迁移", "测试", "审计", "批量", "文档", "方案", "规划", "整个项目", "多文件",
                "swarm", "refactor", "migrate", "research", "audit")
_SIMPLE_HINTS = ("一句话", "简单", "列出", "翻译", "解释", "是什么", "怎么写", "示例", "hello")


def swarm_route(goal, context="", mode="work"):
    """启发式路由：判断任务该单 Agent 直干还是蜂群并行，并给出子 Agent 模型分级。

    这是蜂群 5.0 的预览实现（零额外模型调用、零额外 Token）：
      - score < 3：solo（单 Agent 直干，省掉规划/审计/汇总开销）
      - score >= 3：swarm，按复杂度建议 2–4 个子 Agent
      - 配置了 swarm_worker_model 时：worker 用轻量模型，planner/audit/merge 用主模型
    """
    cfg = load_budget()
    text = "%s\n%s" % (str(goal or ""), str(context or ""))
    score = 0
    reasons = []
    ln = len(text.strip())
    if ln >= 120:
        score += 2
        reasons.append("任务描述较长（%d 字）" % ln)
    elif ln >= 40:
        score += 1
        reasons.append("任务描述中等（%d 字）" % ln)
    hits = [k for k in _MULTI_HINTS if k.lower() in text.lower()]
    if hits:
        score += min(2, len(hits))
        reasons.append("命中复杂任务关键词：%s" % "、".join(hits[:4]))
    if any(k in text for k in ("并且", "同时", "分别", "多维度", "端到端", "全链路", "交叉验证")):
        score += 1
        reasons.append("包含并行/多维度要求")
    if any(k in text for k in ("/", "\\", ".py", ".rs", ".js", ".ts", ".md", "D:", "F:")):
        score += 1
        reasons.append("涉及多文件或具体路径")
    if str(mode or "").lower() in ("advice", "work"):
        score += 0
    if any(k in text.lower() for k in _SIMPLE_HINTS) and ln < 80:
        score -= 2
        reasons.append("包含简单任务特征")
    score = max(0, score)
    adaptive = bool(cfg.get("swarm_adaptive", True))
    decision = "swarm" if (not adaptive or score >= 3) else "solo"
    workers = 2 if score <= 3 else (3 if score <= 4 else 4)
    worker_model = str(cfg.get("swarm_worker_model") or "").strip()
    return {
        "decision": decision,
        "score": score,
        "reasons": reasons[:6],
        "adaptive": adaptive,
        "suggested_workers": workers if decision == "swarm" else 1,
        "tiering": {
            "main_model": "main",
            "worker_model": worker_model or "main",
            "planner": "main",
            "worker": worker_model or "main",
            "audit": "main",
            "merge": "main",
            "enabled": bool(worker_model),
        },
    }


def run_summary_for_prompt(limit=5):
    """给主 Agent / 蜂群参考的近期运行摘要（轻量，≤5 条）。"""
    rows = []
    for m in list_runs(limit=limit):
        tok = m.get("tokens") or {}
        rows.append({
            "run_id": m.get("run_id"), "title": m.get("title"), "status": m.get("status"),
            "mode": m.get("mode"), "model": m.get("model"),
            "tokens": int(tok.get("total_tokens") or 0),
            "duration_secs": float(m.get("duration_secs") or 0),
        })
    return rows
