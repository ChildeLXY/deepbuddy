# -*- coding: utf-8 -*-
"""DeepBuddy 应用内更新。

- 后台线程下载安装包，实时提供进度 / 速度；
- 支持取消、SHA256 校验与 PE 文件头校验；
- 应用退出后由隐藏的 PowerShell 脚本替换正在运行的程序并重新启动。
"""
from __future__ import annotations

import hashlib
import sys
import uuid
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


def notify_window_ready(version):
    """Acknowledge only the independent instance launched by the updater."""
    token = os.environ.pop("DEEPBUDDY_UPDATE_TOKEN", "")
    if not re.fullmatch("[a-f0-9]{32}", token):
        return
    path = os.path.join(tempfile.gettempdir(), "db-ready-" + token)
    try:
        with open(path + ".tmp", "x", encoding="utf8") as f:
            f.write(f"version={version} pid={os.getpid()} parent={os.getppid()} MEI={getattr(sys, '_MEIPASS', '')}")
        os.replace(path + ".tmp", path)
    except OSError:
        pass


def build_install_script(source_exe, target_exe, wait_pid=None, log_path=None, relaunch=True,
                         old_version="", new_version="", sha256=""):
    src, dst = map(os.path.abspath, (source_exe, target_exe))
    if os.path.normcase(src) == os.path.normcase(dst):
        raise ValueError("安装包路径与运行文件冲突")
    log = os.path.abspath(log_path or src + ".update.log")
    token = uuid.uuid4().hex
    ready = os.path.join(tempfile.gettempdir(), "db-ready-" + token)
    return r"""$ErrorActionPreference = 'Stop'
$oldPid = %d
$src = %s
$dst = %s
$log = %s
$relaunch = %s
$token = %s
$ready = %s
$expected = %s
$versions = %s
$stage = "$dst.$token.pending"
$backup = "$dst.$token.bak"
$dir = [IO.Path]::GetDirectoryName($dst)
$name = [IO.Path]::GetFileNameWithoutExtension($dst)
function Write-Log($m) {
  try { Add-Content -LiteralPath $log -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $m" -Encoding UTF8 } catch {}
}
function File-Hash($path) {
  $stream = [IO.File]::OpenRead($path)
  $algo = [Security.Cryptography.SHA256]::Create()
  try { return [BitConverter]::ToString($algo.ComputeHash($stream)).Replace('-','') }
  finally { $stream.Dispose(); $algo.Dispose() }
}
function Instances {
  Get-Process -Name $name -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $dst }
}
function Restart-App {
  $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
  $p = Start-Process -FilePath $dst -WorkingDirectory $dir -PassThru
  Write-Log "独立启动 pid=$($p.Id)"
  return $p
}
function Swap-File($file, $save) {
  $limit = [Diagnostics.Stopwatch]::StartNew()
  do {
    try {
      $ids = @((Instances) | ForEach-Object { $_.Id })
      if ($old -and !$old.HasExited -and $old.Path -eq $dst) { throw "等待旧进程退出 pid=$oldPid" }
      if ($ids.Count) { throw "仍在运行 pid=$ids" }
      $handle = [IO.File]::Open($dst,'Open','ReadWrite','None')
      $handle.Dispose()
      [IO.File]::Replace($file,$dst,$save)
      Write-Log "同路径进程已退出，文件锁已释放，覆盖成功"
      return
    } catch {
      $reason = $_.Exception.Message
      if ($lastReason -ne $reason) { Write-Log $reason; $lastReason = $reason }
      Start-Sleep -Milliseconds 500
    }
  } while ($limit.Elapsed.TotalSeconds -lt 60)
  throw "替换超时 $reason"
}
$swapped = $false
$committed = $false
$child = $null
Remove-Item Env:DEEPBUDDY_UPDATE_TOKEN -ErrorAction SilentlyContinue
try {
  Write-Log "版本=$versions 更新器=$PID 父进程=$oldPid 关联进程=$((Instances).Id)"
  if ($oldPid -gt 0) {
    $old = Get-Process -Id $oldPid -ErrorAction SilentlyContinue
    Write-Log "旧进程存活=$([bool]$old)"
  }
  [IO.File]::Copy($src,$stage)
  $hash = File-Hash $stage
  if (!$expected) { $expected = File-Hash $src }
  if ($hash -ne $expected) { throw 'SHA256 不匹配' }
  Write-Log "校验通过 SHA256=$hash 备份=$backup"
  Swap-File $stage $backup
  $swapped = $true
  if ($relaunch) {
    $env:DEEPBUDDY_UPDATE_TOKEN = $token
    $child = Restart-App
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while (!(Test-Path -LiteralPath $ready)) {
      if ($child.HasExited) { throw "新版提前退出 exit=$($child.ExitCode)" }
      if ($timer.Elapsed.TotalSeconds -gt 90) { throw '新版初始化超时' }
      Start-Sleep -Milliseconds 250
    }
    Write-Log "主窗口加载 $([IO.File]::ReadAllText($ready))"
    if ($child.WaitForExit(3000)) { throw "新版异常退出 exit=$($child.ExitCode)" }
    Write-Log '新版初始化成功'
  }
  $committed = $true
  Remove-Item -LiteralPath $backup,$src -ErrorAction SilentlyContinue
} catch {
  Write-Log "更新失败 $_"
  Remove-Item Env:DEEPBUDDY_UPDATE_TOKEN -ErrorAction SilentlyContinue
  try {
    if ($swapped -and !$committed) {
      if ($child -and !$child.HasExited) {
        foreach ($proc in (Instances)) {
          if ($proc.MainWindowHandle -and $proc.StartTime -ge $child.StartTime) {
            if ((Get-CimInstance Win32_Process -Filter "ProcessId=$($proc.Id)").ParentProcessId -eq $child.Id) {
              [void]$proc.CloseMainWindow()
            }
          }
        }
      }
      Swap-File $backup $stage
      Write-Log '回滚成功'
      $swapped = $false
    }
    if ($relaunch -and !$swapped -and !(Instances)) { $null = Restart-App }
  } catch { Write-Log "回滚或重启失败 $_" }
  if ($relaunch) {
    $msg = if ($swapped) { "自动回滚未完成。关闭 DeepBuddy 后请从备份恢复：$backup" } else { '已保留原版本。请关闭所有 DeepBuddy 窗口并检查文件占用后再试。' }
    (New-Object -ComObject WScript.Shell).Popup("$msg 日志：$log",30,'DeepBuddy 更新失败',48) | Out-Null
  }
  exit 1
} finally {
  Remove-Item -LiteralPath $stage,$ready,$PSCommandPath -ErrorAction SilentlyContinue
}
""" % (int(wait_pid or 0), _ps_quote(src), _ps_quote(dst), _ps_quote(log),
       "$true" if relaunch else "$false", _ps_quote(token), _ps_quote(ready),
       _ps_quote(sha256 or ""), _ps_quote(f"{old_version} -> {new_version}"))


def launch_installer(source_exe, target_exe, wait_pid=None, log_path=None, relaunch=True, **metadata):
    """把替换脚本写到临时目录并以无窗口方式启动，返回脚本路径。"""
    if not os.path.isfile(source_exe):
        raise FileNotFoundError("安装包不存在")
    script = build_install_script(source_exe, target_exe, wait_pid, log_path, relaunch, **metadata)
    script_dir = os.path.dirname(os.path.abspath(str(source_exe))) or tempfile.gettempdir()
    script_path = os.path.join(script_dir, f"apply_update_{uuid.uuid4().hex}.ps1")
    with open(script_path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(script)
    flags = CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-File", script_path],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags, close_fds=True,
        env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
    )
    return script_path