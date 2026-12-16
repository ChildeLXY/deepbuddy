# -*- coding: utf-8 -*-
"""DeepBuddy 应用内更新。

- 后台线程下载安装包，实时提供进度 / 速度；
- 支持取消、SHA256 校验与 PE 文件头校验；
- 应用退出后由隐藏的 PowerShell 脚本替换正在运行的程序并重新启动。
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request

CHUNK = 256 * 1024
MIN_EXE_FALLBACK_SIZE = 20 * 1024 * 1024
CREATE_NO_WINDOW = 0x08000000


class _Cancelled(Exception):
    pass


def default_update_dir():
    """安装包下载目录（用户本地缓存目录，不写程序目录，避免权限问题）。"""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "DeepBuddy", "updates")


def _err_text(e):
    if isinstance(e, urllib.error.HTTPError):
        return "下载服务器返回 HTTP %s" % e.code
    if isinstance(e, urllib.error.URLError):
        return "网络连接失败：%s" % (e.reason,)
    return str(e) or e.__class__.__name__


class AppUpdater:
    """单个安装包下载任务的状态机。"""

    def __init__(self, update_dir=None):
        self.update_dir = update_dir or default_update_dir()
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._state = "idle"
        self._downloaded = 0
        self._total = 0
        self._speed = 0.0
        self._message = ""
        self._error = ""
        self._file = ""
        self._version = ""
        self._sha256 = ""

    def snapshot(self):
        with self._lock:
            total = int(self._total)
            got = int(self._downloaded)
            pct = round(min(100.0, got * 100.0 / total), 1) if total > 0 else 0.0
            return {
                "ok": True,
                "state": self._state,
                "downloaded": got,
                "total": total,
                "percent": pct,
                "speed": round(float(self._speed), 0),
                "message": self._message,
                "error": self._error,
                "version": self._version,
                "file": self._file,
                "sha256": self._sha256,
                "active": self._state in ("downloading", "verifying"),
                "ready": self._state == "ready",
            }

    def _set(self, **kw):
        with self._lock:
            for k, v in kw.items():
                setattr(self, "_" + k, v)

    def start(self, url, version="", sha256=""):
        url = str(url or "").strip()
        version = str(version or "").strip().lstrip("vV")
        if not re.match(r"^https?://", url, re.I):
            return {"ok": False, "error": "下载地址无效"}
        if not version or not re.match(r"^[0-9A-Za-z._-]+$", version):
            version = "latest"
        sha = str(sha256 or "").strip().lower()
        if sha and not re.match(r"^[0-9a-f]{64}$", sha):
            sha = ""
        with self._lock:
            if self._state in ("downloading", "verifying", "applying"):
                return self.snapshot()
            self._cancel.clear()
            self._state = "downloading"
            self._downloaded = 0
            self._total = 0
            self._speed = 0.0
            self._message = "正在连接下载服务器…"
            self._error = ""
            self._file = ""
            self._version = version
            self._sha256 = sha
        self._thread = threading.Thread(
            target=self._run, args=(url, version, sha),
            name="DeepBuddy-Updater", daemon=True)
        self._thread.start()
        return self.snapshot()

    def cancel(self):
        with self._lock:
            if self._state in ("downloading", "verifying"):
                self._cancel.set()
        return self.snapshot()

    def wait(self, timeout=30.0):
        t = self._thread
        if t is not None:
            t.join(timeout)
        return self.snapshot()

    def mark_applying(self):
        self._set(state="applying", speed=0.0, error="",
                  message="正在重启并替换新版本…")
        return self.snapshot()

    def reset(self):
        with self._lock:
            if self._state in ("downloading", "verifying", "applying"):
                return self.snapshot()
            self._state = "idle"
            self._downloaded = 0
            self._total = 0
            self._speed = 0.0
            self._message = ""
            self._error = ""
            self._file = ""
            return self.snapshot()

    # ------------------------------------------------------------------
    def _run(self, url, version, sha):
        os.makedirs(self.update_dir, exist_ok=True)
        safe_version = re.sub(r"[^0-9A-Za-z._-]", "_", version) or "latest"
        final_path = os.path.join(self.update_dir, "DeepBuddy-v%s.exe" % safe_version)
        part_path = final_path + ".part"
        try:
            try:
                os.remove(part_path)
            except FileNotFoundError:
                pass
            req = urllib.request.Request(url, headers={
                "User-Agent": "DeepBuddy-Updater/1.0",
                "Accept": "application/octet-stream,*/*",
            })
            last_t = time.time()
            last_bytes = 0
            speed = 0.0
            with urllib.request.urlopen(req, timeout=30) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if "text/html" in ctype:
                    raise RuntimeError("下载地址返回的是网页而不是安装包")
                total = int(resp.headers.get("Content-Length") or 0)
                self._set(total=total, message="正在下载安装包…")
                with open(part_path, "wb") as f:
                    while True:
                        if self._cancel.is_set():
                            raise _Cancelled()
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        f.write(chunk)
                        with self._lock:
                            self._downloaded += len(chunk)
                            got = self._downloaded
                        now = time.time()
                        if now - last_t >= 0.3:
                            inst = (got - last_bytes) / max(now - last_t, 1e-6)
                            speed = inst if speed <= 0 else (speed * 0.65 + inst * 0.35)
                            last_t, last_bytes = now, got
                            self._set(speed=speed)
            if self._cancel.is_set():
                raise _Cancelled()
            with self._lock:
                got = self._downloaded
                total = self._total
            if total and got != total:
                raise RuntimeError("下载不完整（%d / %d 字节）" % (got, total))
            self._set(state="verifying", speed=0.0, message="正在校验安装包完整性…")
            self._verify_file(part_path, sha, self._cancel)
            os.replace(part_path, final_path)
            self._set(state="ready", file=final_path, speed=0.0,
                      total=got or total, downloaded=got,
                      message="V%s 已下载并通过校验" % version, error="")
        except _Cancelled:
            try:
                os.remove(part_path)
            except OSError:
                pass
            self._set(state="cancelled", speed=0.0, message="已取消下载",
                      error="", file="")
        except Exception as e:
            try:
                os.remove(part_path)
            except OSError:
                pass
            msg = str(e) if isinstance(e, (RuntimeError, ValueError)) else _err_text(e)
            self._set(state="error", speed=0.0, message="下载失败",
                      error=msg, file="")

    @staticmethod
    def _verify_file(path, expected_sha, cancel_event):
        size = os.path.getsize(path)
        if size < 2:
            raise RuntimeError("下载的安装包为空")
        with open(path, "rb") as f:
            if f.read(2) != b"MZ":
                raise RuntimeError("下载的文件不是有效的 Windows 安装包")
        if expected_sha:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                while True:
                    if cancel_event.is_set():
                        raise _Cancelled()
                    buf = f.read(1024 * 1024)
                    if not buf:
                        break
                    h.update(buf)
            if h.hexdigest().lower() != expected_sha:
                raise RuntimeError("安装包校验失败（SHA256 不匹配）")
        elif size < MIN_EXE_FALLBACK_SIZE:
            raise RuntimeError("安装包大小异常")


def _ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def build_install_script(source_exe, target_exe, wait_pid=None, log_path=None, relaunch=True):
    """生成隐藏执行的替换脚本（PowerShell）。"""
    src = os.path.abspath(str(source_exe))
    dst = os.path.abspath(str(target_exe))
    log = os.path.abspath(str(log_path or (src + ".update.log")))
    pid = int(wait_pid or 0)
    relaunch_ps = "$true" if relaunch else "$false"
    return """$ErrorActionPreference = 'Stop'
$oldPid = %d
$src = %s
$dst = %s
$log = %s
$relaunch = %s
function Write-Log($m) {
  try { Add-Content -LiteralPath $log -Value ("[" + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "] " + $m) -Encoding UTF8 } catch {}
}
try {
  Write-Log "等待旧进程退出 pid=$oldPid"
  $deadline = (Get-Date).AddSeconds(45)
  while ($oldPid -gt 0) {
    $p = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
    if (-not $p) { break }
    if ((Get-Date) -gt $deadline) {
      Write-Log "旧进程超时未退出，尝试结束"
      try { Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue } catch {}
      Start-Sleep -Milliseconds 600
      break
    }
    Start-Sleep -Milliseconds 200
  }
  Start-Sleep -Milliseconds 600
  $ok = $false
  for ($i = 0; $i -lt 20; $i++) {
    try {
      Copy-Item -LiteralPath $src -Destination $dst -Force -ErrorAction Stop
      $ok = $true
      break
    } catch {
      if ($i -eq 19) { Write-Log ("覆盖失败: " + $_.Exception.Message) }
      Start-Sleep -Milliseconds 500
    }
  }
  if ($ok) {
    Write-Log "覆盖成功，准备启动新版本"
    if ($relaunch) {
      Start-Sleep -Milliseconds 900
      try { Start-Process -FilePath $dst } catch { Write-Log ("启动失败: " + $_.Exception.Message) }
    }
    try { Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue } catch {}
  } else {
    Write-Log "更新失败，重新启动原版本"
    if ($relaunch) {
      try { Start-Process -FilePath $dst } catch {}
    }
  }
} catch {
  Write-Log ("更新脚本异常: " + $_.Exception.Message)
  if ($relaunch) {
    try { Start-Process -FilePath $dst } catch {}
  }
}
try { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue } catch {}
""" % (pid, _ps_quote(src), _ps_quote(dst), _ps_quote(log), relaunch_ps)


def launch_installer(source_exe, target_exe, wait_pid=None, log_path=None, relaunch=True):
    """把替换脚本写到临时目录并以无窗口方式启动，返回脚本路径。"""
    if not os.path.isfile(source_exe):
        raise FileNotFoundError("安装包不存在")
    script = build_install_script(source_exe, target_exe, wait_pid, log_path, relaunch)
    script_dir = os.path.dirname(os.path.abspath(str(source_exe))) or tempfile.gettempdir()
    script_path = os.path.join(script_dir, "apply_update.ps1")
    with open(script_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(script)
    flags = CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-File", script_path],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, close_fds=True,
    )
    return script_path