# -*- coding: utf-8 -*-
"""DeepBuddy 官方组件 · 本地模型引擎（local-model v1.2.0）

职责：在本机以无窗口方式管理 llama-server（OpenAI 兼容端点）的探测、扫描、
启动、停止与状态查询。不依赖 venv 的 site-packages，仅使用标准库。

公开 API：
    runtime_dir()            -> str   组件自带 runtime 目录
    find_exe()               -> str   定位 llama-server 可执行文件（找不到返回 ""）
    runtime_info()           -> dict  {"available","exe","source","version"}
    scan_gguf(roots=None, limit=200) -> list[{"path","name","gb"}]
    start_server(model_path, n_ctx=32768, port=8080, exe=None, mmproj=None, extra=None)
    stop_server()            -> dict
    status()                 -> dict

所有面向用户的错误均为中文、可操作；子进程一律 CREATE_NO_WINDOW，不弹黑窗。
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.error

# ---------------------------------------------------------------------------
# 自举：把自身目录、vendor/、runtime/ 插到 sys.path 最前，保证隔离加载可用。
# ---------------------------------------------------------------------------
_HERE = os.path.dirname(os.path.abspath(__file__))
for _sub in ("", "vendor", "runtime"):
    _p = os.path.join(_HERE, _sub)
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

# Windows 下创建进程时不弹出控制台窗口（0x08000000 = CREATE_NO_WINDOW）。
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_LLAMA_LOCK = threading.RLock()
_PROC = None          # subprocess.Popen | None
_INFO = {}            # 本次启动记录：model / n_ctx / mmproj / started
_PORT = 0
_LOG_PATH = ""

# 常见 llama.cpp 安装位置（探测用，不写死为唯一来源）。
_COMMON_EXE_DIRS = [
    r"D:\llama-cuda",
    r"D:\llama.cpp",
]

_DEFAULT_MODEL_DIR = r"D:\models"
_MIN_CTX = 512
_MAX_CTX = 1_010_000
_PROBE_TIMEOUT = 8
_UP_TIMEOUT_S = 10
_PORT_BASE = 8080


def runtime_dir() -> str:
    """组件自带 runtime 目录（随包携带的 llama-server 运行时放在这里）。"""
    return os.path.join(_HERE, "runtime")


def _env_exe() -> str:
    p = os.environ.get("DEEPBUDDY_LLAMA_EXE") or ""
    p = p.strip()
    return p if p and os.path.isfile(p) else ""


def _common_exe() -> str:
    for d in _COMMON_EXE_DIRS:
        candidate = os.path.join(d, "llama-server.exe")
        if os.path.isfile(candidate):
            return candidate
    w = shutil.which("llama-server")
    return w or ""


def find_exe() -> str:
    """定位 llama-server 可执行文件。

    优先级：组件自带 runtime/llama-server.exe > 环境变量 DEEPBUDDY_LLAMA_EXE
    > 常见安装目录 > PATH 中的 llama-server。找不到返回 ""。
    """
    bundled = os.path.join(runtime_dir(), "llama-server.exe")
    if os.path.isfile(bundled):
        return bundled
    return _env_exe() or _common_exe()


def _resolve(exe: str | None) -> tuple[str, str]:
    """返回 (可执行路径, 来源标记)。来源：bundled / config / system / none。"""
    if exe and str(exe).strip():
        p = str(exe).strip()
        if os.path.isfile(p):
            return p, "config"
        return "", "none"
    bundled = os.path.join(runtime_dir(), "llama-server.exe")
    if os.path.isfile(bundled):
        return bundled, "bundled"
    env_p = _env_exe()
    if env_p:
        return env_p, "config"
    common_p = _common_exe()
    if common_p:
        return common_p, "system"
    return "", "none"


def _probe_version(exe: str) -> str:
    """用短超时、无窗口方式探测版本号；失败返回空字符串。"""
    for args in (["--version"], ["--help"]):
        try:
            p = subprocess.run(
                [exe] + args, capture_output=True, text=True,
                timeout=_PROBE_TIMEOUT, creationflags=_CREATE_NO_WINDOW,
                cwd=os.path.dirname(exe) or None)
        except Exception:
            continue
        text = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
        if not text:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            low = line.lower()
            if "version" in low:
                # 形如 "version: 1.0.0-dev (build 12651, commit ...)"
                if ":" in line:
                    line = line.split(":", 1)[1].strip()
                return line.split("(")[0].strip()
            return line.split("(")[0].strip()
    return ""


def runtime_info() -> dict:
    """返回本地运行时信息：是否可用、exe 路径、来源、版本。

    source 取值：bundled（随包自带）/ config（环境变量或指定路径）/
    system（常见目录或 PATH）/ none（未找到）。
    """
    exe, source = _resolve(None)
    available = False
    version = ""
    if exe:
        version = _probe_version(exe)
        available = bool(version)
    return {"available": available, "exe": exe, "source": source, "version": version}


def _free_port(preferred: int) -> int:
    """优先用指定端口；被占用则从 8080 向上找一个空闲端口。"""
    def _is_free(port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(1)
            try:
                s.bind(("127.0.0.1", port))
                return True
            except OSError:
                return False

    if preferred and _is_free(preferred):
        return preferred
    for port in range(_PORT_BASE, _PORT_BASE + 100):
        if _is_free(port):
            return port
    raise OSError("没有可用的本地端口（%d 起的 100 个端口均被占用）" % _PORT_BASE)


def _model_roots(roots) -> list[str]:
    if roots:
        return [str(r) for r in roots if str(r).strip()]
    env = os.environ.get("DEEPBUDDY_MODEL_DIRS") or ""
    if env.strip():
        sep = ";" if ";" in env else ","
        return [x.strip() for x in env.split(sep) if x.strip()]
    return [_DEFAULT_MODEL_DIR]


def scan_gguf(roots=None, limit: int = 200) -> list[dict]:
    """扫描本地 .gguf 模型文件，返回路径 / 名称 / 大小（GB）列表。

    跳过文件名含 mmproj 的视觉投影文件（那不是可对话模型）。
    roots 为空时读环境变量 DEEPBUDDY_MODEL_DIRS，再否则用常见目录。
    """
    out, seen = [], set()
    for root in _model_roots(roots):
        if not os.path.isdir(root):
            continue
        base_depth = root.rstrip("\\/").count(os.sep)
        for cur, subdirs, files in os.walk(root):
            if cur.count(os.sep) - base_depth >= 3:
                subdirs[:] = []
            subdirs[:] = [d for d in subdirs if not d.startswith(".")]
            for fn in files:
                if not fn.lower().endswith(".gguf"):
                    continue
                if "mmproj" in fn.lower():
                    continue
                p = os.path.join(cur, fn)
                if p in seen:
                    continue
                seen.add(p)
                try:
                    size = os.path.getsize(p)
                except OSError:
                    size = 0
                out.append({"path": p, "name": fn,
                            "gb": round(size / 1024.0 / 1024.0 / 1024.0, 2)})
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break
    out.sort(key=lambda x: x["path"].lower())
    return out


def _endpoint(port: int) -> str:
    return "http://127.0.0.1:%d" % port


def _probe_models(endpoint: str) -> dict:
    """探测 /v1/models，返回 {"running":bool,"model":str}。"""
    try:
        req = urllib.request.Request(endpoint + "/v1/models")
        with urllib.request.urlopen(req, timeout=3) as r:
            data = json.loads(r.read().decode("utf-8"))
        ids = [m.get("id", "") for m in (data.get("data") or []) if m.get("id")]
        return {"running": True, "model": ids[0] if ids else ""}
    except Exception:
        return {"running": False, "model": ""}


def _status_locked() -> dict:
    info = {"running": False, "endpoint": _endpoint(_PORT) if _PORT else "",
            "model": "", "pid": 0, "owned": False, "exe": find_exe(),
            "log": _LOG_PATH}
    if _PORT:
        probe = _probe_models(info["endpoint"])
        info["running"] = probe["running"]
        info["model"] = probe["model"]
    proc = _PROC
    owned = bool(proc is not None and proc.poll() is None)
    info["owned"] = owned
    info["pid"] = proc.pid if owned else 0
    if _INFO.get("model"):
        info["started_model"] = _INFO["model"]
    return info


def status() -> dict:
    """查询当前 llama-server 状态（运行中端点、模型、归属、pid、日志路径）。"""
    with _LLAMA_LOCK:
        return _status_locked()


def _log_tail(n: int = 12) -> str:
    if not _LOG_PATH or not os.path.isfile(_LOG_PATH):
        return ""
    try:
        with open(_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        return "".join(lines[-n:]).strip()
    except OSError:
        return ""


def _extra_list(extra) -> list[str]:
    if isinstance(extra, str):
        try:
            extra = shlex.split(extra, posix=False)
        except ValueError:
            extra = extra.split()
    return [str(x) for x in (extra or []) if str(x).strip()]


def start_server(model_path, n_ctx: int = 32768, port: int = 8080,
                 exe: str | None = None, mmproj: str | None = None,
                 extra=None) -> dict:
    """启动 llama-server。

    参数：
        model_path:  .gguf 模型文件路径（必填）
        n_ctx:       上下文长度，默认 32768，范围 512–1,010,000
        port:        指定端口；传 None 时自动选空闲端口
        exe:         llama-server 路径；不传则按 find_exe() 解析
        mmproj:      可选视觉投影 .gguf 文件
        extra:       额外启动参数（字符串或列表）

    返回：
        成功 {"ok": True, "pid":..., "endpoint":..., "log":...}
        失败 {"ok": False, "error": "中文可操作原因"}
    """
    global _PROC, _INFO, _PORT, _LOG_PATH
    path = str(model_path or "").strip()
    if not path:
        return {"ok": False, "error": "模型文件路径为空，请选择一个 .gguf 模型文件。"}
    if not os.path.isfile(path):
        return {"ok": False, "error": "模型文件不存在：%s，请检查路径或重新选择。" % path}
    if not path.lower().endswith(".gguf"):
        return {"ok": False, "error": "只支持 .gguf 模型文件（当前文件不是 .gguf 格式）。"}

    proj = str(mmproj or "").strip()
    if proj:
        if not os.path.isfile(proj):
            return {"ok": False, "error": "视觉投影文件不存在：%s，请检查路径。" % proj}
        if not proj.lower().endswith(".gguf"):
            return {"ok": False, "error": "视觉投影必须是 .gguf 文件（当前不是 .gguf）。"}

    try:
        n = int(n_ctx)
    except (TypeError, ValueError):
        n = 0
    if not (_MIN_CTX <= n <= _MAX_CTX):
        return {"ok": False, "error": "上下文长度需要在 %d–%d 之间（当前 %s）。"
                                       % (_MIN_CTX, _MAX_CTX, n_ctx)}

    with _LLAMA_LOCK:
        cur = _status_locked()
        if cur.get("running"):
            if cur.get("owned"):
                return {"ok": False, "error":
                        "llama-server 已经在运行（模型 %s）。要换模型请先调用 stop_server() 停止。"
                        % cur.get("model")}
            return {"ok": False, "error":
                    "端口 %d 已有其他 llama-server 在运行（不是本组件启动的），"
                    "请先手动关闭再启动。" % _PORT}

        exe_path, source = _resolve(exe)
        if not exe_path:
            return {"ok": False, "error":
                    "找不到 llama-server 可执行文件：请把 llama-server.exe 放入组件 runtime/ 目录，"
                    "或设置环境变量 DEEPBUDDY_LLAMA_EXE，或安装到常见目录后重试。"}

        try:
            chosen_port = _free_port(int(port) if port is not None else _PORT_BASE)
        except OSError as e:
            return {"ok": False, "error": "端口选择失败：%s" % e}

        ngl = 99
        cmd = [exe_path, "-m", path, "--host", "127.0.0.1",
               "--port", str(chosen_port), "-c", str(n), "-ngl", str(ngl)]
        if proj:
            cmd += ["--mmproj", proj]
        cmd += _extra_list(extra)

        log_dir = os.path.join(tempfile.gettempdir(), "deepbuddy_local_model")
        try:
            os.makedirs(log_dir, exist_ok=True)
        except OSError:
            pass
        log_path = os.path.join(log_dir, "server_%d.log" % chosen_port)
        try:
            logf = open(log_path, "a", encoding="utf-8", errors="replace")
            logf.write("\n\n=== %s  start %s  ctx=%d%s ===\n"
                       % (time.strftime("%Y-%m-%d %H:%M:%S"), path, n,
                          ("  mmproj=" + proj) if proj else ""))
            logf.flush()
        except OSError as e:
            return {"ok": False, "error": "无法写入服务日志：%s" % e}

        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL, stdout=logf,
                stderr=subprocess.STDOUT, creationflags=_CREATE_NO_WINDOW,
                cwd=os.path.dirname(exe_path) or None)
        except Exception as e:
            try:
                logf.close()
            except OSError:
                pass
            return {"ok": False, "error": "启动失败：%s" % e}

        _PROC = proc
        _INFO = {"model": path, "n_ctx": n, "mmproj": proj,
                 "started": time.time(), "source": source}
        _PORT = chosen_port
        _LOG_PATH = log_path

        up = False
        deadline = time.time() + _UP_TIMEOUT_S
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            if _status_locked().get("running"):
                up = True
                break
            time.sleep(0.5)

        if proc.poll() is not None:
            tail = _log_tail()
            _PROC = None
            _INFO = {}
            _PORT = 0
            return {"ok": False, "error":
                    "llama-server 启动后立刻退出（退出码 %s）。\n%s"
                    % (proc.returncode, tail[-500:])}

        return {"ok": True, "pid": proc.pid,
                "endpoint": _endpoint(chosen_port), "log": log_path,
                "model": path, "n_ctx": n, "starting": not up,
                "status": _status_locked()}


def stop_server() -> dict:
    """停止本组件启动的 llama-server，并等待进程退出。

    非本组件启动的进程不会被误杀，会返回明确错误说明。
    """
    global _PROC, _INFO, _PORT, _LOG_PATH
    with _LLAMA_LOCK:
        proc = _PROC
        if proc is None or proc.poll() is not None:
            _PROC = None
            if _status_locked().get("running"):
                return {"ok": False, "error":
                        "llama-server 不是本组件启动的，没有权限停止它。"}
            return {"ok": True, "status": _status_locked()}

        try:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=8)
        except Exception as e:
            return {"ok": False, "error": "停止失败：%s" % e}

        _PROC = None
        _INFO = {}
        _PORT = 0
        time.sleep(0.4)
        return {"ok": True, "status": _status_locked()}


# 便于直接作为模块被检测：导出版本号。
__version__ = "1.2.0"
