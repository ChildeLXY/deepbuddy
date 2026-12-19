"""DeepBuddy V1.5.0 模块化组件系统（轻量底座 + 按需下载 + 独立更新）。

设计要点（与 V1.5.0 架构方案一一对应）：
  * 官方组件索引 index.json 使用 Ed25519 签名，客户端内置公钥验签（第一版就带）。
  * 组件包下载：多下载源自动选线 / 失败切换、断点续传（HTTP Range）、SHA256 校验。
  * 安装：先解到 staging 校验（防路径穿越、体积上限、入口文件、包内 component.json），
    再 os.replace 原子切换版本目录，最后原子写 installed.json；任何一步失败旧版本不受影响。
  * 依赖管理：min_app 版本约束 + depends 约束，安装/禁用/卸载前检查依赖冲突。
  * 支持 安装 / 卸载 / 启用 / 禁用 / 回滚 / 修复 / 清理缓存 / 磁盘占用 / 检查更新。
  * 下载源可增删改排序，默认 官网 → CDN → Gitee → GitHub 镜像。

本模块不依赖 PyInstaller / pywebview，可单独单元测试。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

SCHEMA_VERSION = 1
USER_AGENT = "DeepBuddy-Components/1.5"
OFFICIAL_KEY_ID = "official-1"
# Ed25519 公钥（raw 32 字节 hex）。私钥只保存在作者本机 D:\DeepBuddy\_keys，不进仓库。
OFFICIAL_PUBLIC_KEYS = {
    "official-1": "33451dbca931aec71777d6dd3d16c241a29c6a0863f3e389933eb327be893128",
}

# 官方默认下载源（按优先级从高到低依次尝试）。组件库发布前请求失败会被安全忽略。
DEFAULT_SOURCES = [
    {"id": "official", "name": "官网", "url": "https://dabaifan.cn/components/", "enabled": True},
    {"id": "cdn", "name": "对象存储 CDN", "url": "https://dabaifan.cn/download/components/", "enabled": True},
    {"id": "gitee", "name": "Gitee", "url": "https://gitee.com/liu-xingyuec/deepbuddy-components/raw/master/", "enabled": True},
    {"id": "github", "name": "GitHub", "url": "https://raw.githubusercontent.com/liu-xingyuec/deepbuddy-components/main/", "enabled": True},
]

# 首批官方可选组件目录（index.json 未发布时 UI 也能显示「待发布」的完整蓝图）。
# 实际安装包大小 / sha256 / 下载地址由 component_tool.py 打包后写入签名索引。
OFFICIAL_CATALOG_BLUEPRINT = [
    {"id": "voice-input", "name": "离线语音识别", "version": "1.1.0", "category": "audio", "kind": "official",
     "min_app": "1.5.0", "size": 0, "sha256": "", "urls": [], "depends": [],
     "summary": "本地 Whisper 离线转写，不联网也能语音输入", "entry": "voice_input.py",
     "permissions": ["audio.capture", "model.infer"]},
    {"id": "browser-automation", "name": "浏览器自动化", "version": "1.3.0", "category": "browser", "kind": "official",
     "min_app": "1.5.0", "size": 0, "sha256": "", "urls": [], "depends": [],
     "summary": "Playwright 驱动浏览器，自动打开网页、填表、抓取", "entry": "browser_tools.py",
     "permissions": ["browser.control", "network.access"]},
    {"id": "media-tools", "name": "图片与视频处理", "version": "1.0.0", "category": "media", "kind": "official",
     "min_app": "1.5.0", "size": 0, "sha256": "", "urls": [], "depends": [],
     "summary": "截图、缩放、裁剪、视频抽帧与转码", "entry": "media_tools.py",
     "permissions": ["screen.capture", "file.write"]},
    {"id": "office-docs", "name": "Office 文档处理", "version": "1.0.0", "category": "office", "kind": "official",
     "min_app": "1.5.0", "size": 0, "sha256": "", "urls": [], "depends": [],
     "summary": "生成与读写 Word / PowerPoint / Excel 文档", "entry": "office_tools.py",
     "permissions": ["file.read", "file.write"]},
    {"id": "local-model", "name": "本地模型引擎", "version": "1.2.0", "category": "model", "kind": "official",
     "min_app": "1.5.0", "size": 0, "sha256": "", "urls": [], "depends": [],
     "summary": "本地推理运行时，离线可用的模型加速", "entry": "llama_runtime.py",
     "permissions": ["model.infer", "process.spawn"]},
    {"id": "rust-kernel", "name": "Rust 加速引擎", "version": "0.8.0", "category": "kernel", "kind": "official",
     "min_app": "1.5.0", "size": 0, "sha256": "", "urls": [], "depends": [],
     "summary": "Rust 高性能内核，逐步替换 Python 核心热点", "entry": "deepbuddy_kernel.exe",
     "permissions": ["process.spawn"]},
]

# 旧版（1.4.x 及之前）把依赖全部打进主程序；开发源码环境下组件未安装时允许回退到内置模块。
LEGACY_MODULES = {
    "voice-input": ["voice_input", "faster_whisper", "sounddevice"],
    "browser-automation": ["browser_tools", "playwright"],
    "media-tools": ["media_tools"],
    "office-docs": ["docx", "pptx"],
}


class ComponentError(Exception):
    """组件系统里可直接展示给用户的错误。"""


class Cancelled(ComponentError):
    pass


class _HashMismatch(ComponentError):
    pass


# --------------------------------------------------------------------------
# 版本号
# --------------------------------------------------------------------------
def parse_version(v):
    """'1.5.0-preview' -> (1, 5, 0)；返回 (数字元组, 是否预发布)。"""
    s = str(v or "").strip().lstrip("vV")
    m = re.match(r"^(\d+(?:\.\d+)*)(.*)$", s)
    if not m:
        return (0,), True
    nums = tuple(int(x) for x in m.group(1).split("."))
    rest = (m.group(2) or "").strip()
    return nums, bool(rest)


def version_key(v):
    nums, pre = parse_version(v)
    # 同数字段时：正式版 > 预发布版
    return (nums, 0 if pre else 1)


def compare_versions(a, b):
    ka, kb = version_key(a), version_key(b)
    return (ka > kb) - (ka < kb)


def version_satisfies(version, spec):
    """支持 '*', '>=1.5.0', '==1.2.3', '<2.0.0', 以及逗号组合 '>=1.0.0,<2.0.0'。

    约束比较只看数字段：1.5.0-preview 视为 1.5.0，允许安装 min_app=1.5.0 的组件。
    """
    spec = str(spec or "*").strip() or "*"
    if spec == "*":
        return True
    va = parse_version(version)[0]
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        m = re.match(r"^(>=|<=|==|!=|>|<|=)?\s*(.+)$", part)
        if not m:
            raise ComponentError("版本约束格式错误：%s" % spec)
        op = m.group(1) or "=="
        if op == "=":
            op = "=="
        vb = parse_version(m.group(2).strip())[0]
        c = (va > vb) - (va < vb)
        ok = {
            ">=": c >= 0, "<=": c <= 0, "==": c == 0, "!=": c != 0, ">": c > 0, "<": c < 0,
        }[op]
        if not ok:
            return False
    return True


# --------------------------------------------------------------------------
# 签名 / 验签
# --------------------------------------------------------------------------
def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sign_index(payload, private_key_hex, key_id=OFFICIAL_KEY_ID):
    """用 Ed25519 私钥给索引 payload 签名，返回带签名的信封（component_tool.py 使用）。"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    raw = bytes.fromhex(str(private_key_hex).strip())
    key = Ed25519PrivateKey.from_private_bytes(raw)
    sig = key.sign(canonical_json(payload))
    return {"schema": SCHEMA_VERSION, "alg": "ed25519", "key_id": key_id,
            "payload": payload, "sig": sig.hex()}


def verify_index(doc, public_keys=None):
    """验签并校验索引结构。返回 (ok, payload 或 错误文本)。"""
    keys = public_keys if public_keys is not None else OFFICIAL_PUBLIC_KEYS
    if not isinstance(doc, dict):
        return False, "索引不是 JSON 对象"
    if doc.get("alg") != "ed25519":
        return False, "索引签名算法不支持（需要 ed25519）"
    key_id = str(doc.get("key_id") or "")
    pub_hex = (keys or {}).get(key_id)
    if not pub_hex:
        return False, "索引签名密钥未知：%s" % (key_id or "(空)")
    payload = doc.get("payload")
    sig_hex = str(doc.get("sig") or "")
    if not isinstance(payload, dict):
        return False, "索引缺少 payload"
    if not re.fullmatch(r"[0-9a-fA-F]{128}", sig_hex):
        return False, "索引签名字段格式不对"
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub_hex))
        pub.verify(bytes.fromhex(sig_hex), canonical_json(payload))
    except Exception:
        return False, "索引签名校验失败（内容被篡改或不是官方索引）"
    if int(payload.get("schema") or 0) != SCHEMA_VERSION:
        return False, "索引 schema 版本不支持：%s" % payload.get("schema")
    if not isinstance(payload.get("components"), list):
        return False, "索引 components 字段缺失"
    return True, payload


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def _sha256_file(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        left = limit
        while True:
            n = 262144 if left is None else min(262144, left)
            if n <= 0:
                break
            b = f.read(n)
            if not b:
                break
            h.update(b)
            if left is not None:
                left -= len(b)
    return h.hexdigest()


def _dir_size(path):
    total = 0
    try:
        for base, _dirs, files in os.walk(path):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(base, fn))
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _hash_tree(root):
    """返回 ({相对路径: sha256}, 总字节数)。"""
    files = {}
    total = 0
    root = os.path.abspath(root)
    for base, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for fn in names:
            if fn.endswith((".pyc", ".pyo")):
                continue
            full = os.path.join(base, fn)
            rel = os.path.relpath(full, root).replace("\\", "/")
            try:
                files[rel] = _sha256_file(full)
                total += os.path.getsize(full)
            except OSError:
                continue
    return files, total


def _safe_extract(zip_path, dest_dir, max_files=20000, max_total=2 * 1024 * 1024 * 1024):
    """防路径穿越 / 绝对路径 / 符号链接 / zip 炸弹的安全解压。"""
    dest_dir = os.path.abspath(dest_dir)
    with zipfile.ZipFile(zip_path) as zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ComponentError("组件包文件数超过上限（%d）" % max_files)
        declared = 0
        for zi in infos:
            name = zi.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                raise ComponentError("组件包包含绝对路径：%s" % zi.filename)
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if any(p == ".." for p in parts):
                raise ComponentError("组件包包含非法路径（..）：%s" % zi.filename)
            mode = (zi.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ComponentError("组件包不允许包含符号链接：%s" % zi.filename)
            declared += max(0, int(zi.file_size or 0))
            if declared > max_total:
                raise ComponentError("组件包解压后体积超过上限")
        for zi in infos:
            name = zi.filename.replace("\\", "/")
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if not parts:
                continue
            target = os.path.abspath(os.path.join(dest_dir, *parts))
            if not (target == dest_dir or target.startswith(dest_dir + os.sep)):
                raise ComponentError("组件包路径越界：%s" % zi.filename)
            if zi.is_dir() or name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(zi) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)


def _atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp-" + uuid.uuid4().hex[:8]
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _default_fetcher(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(4 * 1024 * 1024)
    return data


def _norm_entry(raw):
    """规整化索引里的单条组件记录；不合法返回 None。"""
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("id") or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,47}", cid):
        return None
    ver = str(raw.get("version") or "").strip()
    sha = str(raw.get("sha256") or "").strip().lower()
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        sha = ""
    urls = []
    for u in (raw.get("urls") or []):
        u = str(u or "").strip()
        if u:
            urls.append(u)
    deps = []
    for d in (raw.get("depends") or []):
        if isinstance(d, dict) and d.get("id"):
            deps.append({"id": str(d["id"]).strip().lower(), "version": str(d.get("version") or "*")})
        elif isinstance(d, str) and d.strip():
            deps.append({"id": d.strip().lower(), "version": "*"})
    entry = {
        "id": cid,
        "name": str(raw.get("name") or cid),
        "version": ver,
        "summary": str(raw.get("summary") or ""),
        "kind": str(raw.get("kind") or "official"),
        "category": str(raw.get("category") or "general"),
        "size": int(raw.get("size") or 0),
        "sha256": sha,
        "urls": urls,
        "entry": str(raw.get("entry") or ""),
        "min_app": str(raw.get("min_app") or "1.0.0"),
        "depends": deps,
        "permissions": [str(p) for p in (raw.get("permissions") or []) if p],
        "notes": str(raw.get("notes") or ""),
    }
    return entry


def _module_available(name):
    try:
        import importlib.util
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


# --------------------------------------------------------------------------
# 组件管理器
# --------------------------------------------------------------------------
class ComponentManager:
    def __init__(self, root, app_version="0.0.0", sources=None, public_keys=None,
                 fetcher=None, timeout=8.0):
        self.root = os.path.abspath(root)
        self.app_version = str(app_version or "0.0.0")
        self.public_keys = dict(public_keys) if public_keys is not None else dict(OFFICIAL_PUBLIC_KEYS)
        self.fetcher = fetcher or _default_fetcher
        self.timeout = float(timeout)
        self._lock = threading.RLock()
        self._jobs = {}
        self._cancel = {}
        self._registry_path = os.path.join(self.root, "installed.json")
        self._sources_path = os.path.join(self.root, "sources.json")
        self._cache_index_path = os.path.join(self.root, "index_cache.json")
        self.cache_dir = os.path.join(self.root, "cache")
        self.staging_dir = os.path.join(self.root, "staging")
        self.packages_dir = os.path.join(self.root, "packages")
        for d in (self.root, self.cache_dir, self.staging_dir, self.packages_dir):
            os.makedirs(d, exist_ok=True)
        self._registry = self._load_registry()
        self._sources = self._load_sources(sources)
        self._index = None
        self._index_meta = {}
        self._load_cached_index()

    # ---------------- 持久化 ----------------
    def _load_registry(self):
        data = _read_json(self._registry_path)
        if isinstance(data, dict) and isinstance(data.get("installed"), dict):
            return data
        return {"schema": SCHEMA_VERSION, "installed": {}}

    def _save_registry(self):
        _atomic_write_json(self._registry_path, self._registry)

    def _load_sources(self, override=None):
        if override is not None:
            data = override
        else:
            data = _read_json(self._sources_path)
            if not isinstance(data, list):
                data = [dict(s) for s in DEFAULT_SOURCES]
        out = []
        for i, s in enumerate(data or []):
            if not isinstance(s, dict):
                continue
            url = str(s.get("url") or "").strip()
            if not re.match(r"^https?://", url):
                continue
            if not url.endswith("/"):
                url += "/"
            out.append({"id": str(s.get("id") or ("src%d" % i)), "name": str(s.get("name") or s.get("id") or url),
                        "url": url, "enabled": bool(s.get("enabled", True))})
        if not out:
            out = [dict(s) for s in DEFAULT_SOURCES]
        return out

    def _save_sources(self):
        _atomic_write_json(self._sources_path, self._sources)

    def _load_cached_index(self):
        c = _read_json(self._cache_index_path)
        if isinstance(c, dict) and isinstance(c.get("payload"), dict):
            self._index = c["payload"]
            self._index_meta = {"fetched_at": c.get("fetched_at") or 0,
                                "source_id": c.get("source_id") or "", "from_cache": True}

    # ---------------- 下载源 ----------------
    def sources(self):
        with self._lock:
            return [dict(s) for s in self._sources]

    def set_sources(self, items):
        """保存下载源：只接受 http(s) 地址；至少保留一个启用的源。"""
        if not isinstance(items, list):
            raise ComponentError("下载源格式不对")
        cleaned = []
        seen = set()
        for i, s in enumerate(items):
            if not isinstance(s, dict):
                continue
            url = str(s.get("url") or "").strip()
            if not re.match(r"^https?://", url):
                raise ComponentError("下载源地址必须以 http:// 或 https:// 开头：%s" % (url or "(空)"))
            if not url.endswith("/"):
                url += "/"
            sid = str(s.get("id") or "").strip() or ("src%d" % i)
            if sid in seen:
                sid = sid + "_%d" % i
            seen.add(sid)
            cleaned.append({"id": sid, "name": str(s.get("name") or url).strip(),
                            "url": url, "enabled": bool(s.get("enabled", True))})
        if not cleaned:
            raise ComponentError("至少需要一个下载源")
        if not any(s["enabled"] for s in cleaned):
            raise ComponentError("至少需要启用一个下载源")
        with self._lock:
            self._sources = cleaned
            self._save_sources()
            return [dict(s) for s in self._sources]

    def reset_sources(self):
        with self._lock:
            self._sources = [dict(s) for s in DEFAULT_SOURCES]
            self._save_sources()
            return [dict(s) for s in self._sources]

    # ---------------- 索引 ----------------
    def _validate_payload(self, payload):
        comps = []
        for raw in payload.get("components") or []:
            e = _norm_entry(raw)
            if e and e.get("version"):
                comps.append(e)
        payload = dict(payload)
        payload["components"] = comps
        return payload

    def refresh_index(self):
        """依次尝试所有启用的下载源拉取 index.json 并验签；全部失败抛 ComponentError。"""
        errors = []
        with self._lock:
            sources = [dict(s) for s in self._sources if s.get("enabled", True)]
        for src in sources:
            url = urllib.parse.urljoin(src["url"], "index.json")
            try:
                raw = self.fetcher(url, self.timeout)
                doc = json.loads(raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else raw)
                ok, payload = verify_index(doc, self.public_keys)
                if not ok:
                    raise ComponentError(payload)
                payload = self._validate_payload(payload)
                meta = {"fetched_at": time.time(), "source_id": src["id"], "source_name": src["name"], "from_cache": False}
                with self._lock:
                    self._index = payload
                    self._index_meta = meta
                _atomic_write_json(self._cache_index_path,
                                   {"fetched_at": meta["fetched_at"], "source_id": src["id"], "payload": payload})
                return payload, meta
            except Exception as e:
                errors.append("%s：%s" % (src.get("name") or src.get("id"), e))
                continue
        raise ComponentError("所有下载源都不可用（%s）" % "；".join(errors[-3:]))

    def _catalog_entries(self):
        with self._lock:
            payload = self._index
        if payload and payload.get("components") is not None:
            return list(payload.get("components") or [])
        return [dict(b) for b in OFFICIAL_CATALOG_BLUEPRINT]

    # ---------------- 状态 / 列表 ----------------
    def _version_dir(self, cid, ver):
        return os.path.join(self.packages_dir, cid, ver)

    def _state_of(self, entry, rec):
        if not rec:
            return "available" if (entry.get("sha256") and entry.get("urls")) else "coming_soon"
        if not entry or not entry.get("version"):
            return "local"
        c = compare_versions(rec.get("version", ""), entry.get("version", ""))
        if c == 0:
            return "latest"
        if c < 0:
            return "update" if (entry.get("sha256") and entry.get("urls")) else "latest"
        return "local_newer"

    def _merge(self, entry, rec):
        out = dict(entry)
        out["installed"] = bool(rec)
        out["installed_version"] = (rec or {}).get("version", "")
        out["enabled"] = bool((rec or {}).get("enabled", True)) if rec else False
        out["installed_size"] = int((rec or {}).get("size") or 0)
        out["installed_at"] = float((rec or {}).get("installed_at") or 0)
        rb = (rec or {}).get("rollback") or {}
        out["rollback_version"] = rb.get("version", "") if rb else ""
        out["rollback_available"] = bool(rb and os.path.isdir(self._version_dir(entry["id"], rb["version"])))
        out["available"] = bool(entry.get("sha256") and entry.get("urls"))
        out["state"] = self._state_of(entry, rec)
        return out

    def list_components(self):
        with self._lock:
            installed = {k: dict(v) for k, v in self._registry["installed"].items()}
        catalog = self._catalog_entries()
        seen = set()
        out = []
        for e in catalog:
            rec = installed.get(e["id"])
            out.append(self._merge(e, rec))
            seen.add(e["id"])
        for cid, rec in installed.items():
            if cid in seen:
                continue
            manifest = dict(rec.get("manifest") or {})
            manifest.setdefault("id", cid)
            manifest.setdefault("name", manifest.get("name") or cid)
            manifest.setdefault("version", rec.get("version", ""))
            manifest.setdefault("summary", "")
            manifest.setdefault("kind", "external")
            manifest.setdefault("category", "general")
            manifest.setdefault("size", rec.get("size", 0))
            manifest.setdefault("sha256", rec.get("sha256", ""))
            manifest.setdefault("urls", [])
            manifest.setdefault("min_app", "0.0.0")
            manifest.setdefault("depends", [])
            manifest.setdefault("permissions", [])
            out.append(self._merge(manifest, rec))
        # 已安装的排前面（保持目录相对顺序）
        out.sort(key=lambda x: (0 if x["installed"] else 1,))
        return out

    def state(self):
        comps = self.list_components()
        installed = [c for c in comps if c["installed"]]
        usage = self.disk_usage()
        return {
            "ok": True,
            "root": self.root,
            "app_version": self.app_version,
            "installed_count": len(installed),
            "installed_size": sum(int(c.get("installed_size") or 0) for c in installed),
            "cache_size": usage["cache"],
            "components": comps,
            "sources": self.sources(),
            "index": {"fetched_at": self._index_meta.get("fetched_at") or 0,
                      "source_id": self._index_meta.get("source_id") or "",
                      "from_cache": bool(self._index_meta.get("from_cache"))},
            "jobs": self.jobs_snapshot(),
        }

    # ---------------- 进度任务 ----------------
    def _job_update(self, job, **kw):
        with self._lock:
            if job is None:
                return
            job.update(kw)
            if job.get("id"):
                self._jobs[job["id"]] = dict(job)

    def jobs_snapshot(self):
        with self._lock:
            return {k: dict(v) for k, v in self._jobs.items()}

    def progress(self, cid=None):
        with self._lock:
            if cid:
                return dict(self._jobs.get(cid) or {})
            return {k: dict(v) for k, v in self._jobs.items()}

    def _is_busy(self, cid):
        with self._lock:
            j = self._jobs.get(cid)
            return bool(j and j.get("state") in ("queued", "downloading", "verifying", "installing", "cancelling"))

    def start_install(self, cid, version=None):
        cid = str(cid or "").strip().lower()
        if not cid:
            return {"ok": False, "error": "组件 id 为空"}
        if self._is_busy(cid):
            return {"ok": False, "error": "该组件正在处理中，请稍候"}
        job = {"id": cid, "state": "queued", "version": version or "", "downloaded": 0, "total": 0,
               "percent": 0, "error": "", "source": "", "message": "准备中"}
        cancel = threading.Event()
        with self._lock:
            self._jobs[cid] = dict(job)
            self._cancel[cid] = cancel
        t = threading.Thread(target=self._run_install, args=(cid, version, job, cancel),
                             name="component-install-" + cid, daemon=True)
        t.start()
        return {"ok": True, "job": dict(job)}

    def _run_install(self, cid, version, job, cancel):
        try:
            self.install(cid, version=version, job=job, cancel=cancel)
        except Cancelled as e:
            self._job_update(job, state="cancelled", error=str(e), message="已取消")
        except Exception as e:
            self._job_update(job, state="error", error=str(e), message="安装失败")
        finally:
            with self._lock:
                self._cancel.pop(cid, None)

    def cancel_install(self, cid):
        cid = str(cid or "").strip().lower()
        with self._lock:
            ev = self._cancel.get(cid)
            j = self._jobs.get(cid)
        if not ev or not j or j.get("state") not in ("queued", "downloading", "verifying", "installing"):
            return {"ok": False, "error": "当前没有可取消的下载"}
        ev.set()
        self._job_update(j, state="cancelling", message="正在取消")
        return {"ok": True}

    # ---------------- 下载 ----------------
    def _fetch_with_fallback(self, entry, zip_path, job=None, cancel=None):
        """按下载源顺序尝试 entry['urls']，支持断点续传；下载后校验 SHA256。"""
        sha = entry["sha256"]
        part = zip_path + ".part"
        errors = []
        cands = []
        for src in self.sources():
            if not src.get("enabled", True):
                continue
            for u in entry.get("urls") or []:
                full = u if re.match(r"^https?://", u) else urllib.parse.urljoin(src["url"], u)
                if full not in cands:
                    cands.append((src, full))
        if not cands:
            raise ComponentError("该组件没有可用的下载地址")

        # 如果缓存里已有完整且校验通过的包，直接复用
        if os.path.isfile(zip_path) and _sha256_file(zip_path) == sha:
            self._job_update(job, state="installing", downloaded=os.path.getsize(zip_path),
                             total=os.path.getsize(zip_path), percent=100, message="已复用缓存")
            return zip_path

        for src, url in cands:
            for attempt in range(2):  # 单个地址最多试 2 次，处理偶发 503/断流
                if cancel is not None and cancel.is_set():
                    try:
                        os.remove(part)
                    except OSError:
                        pass
                    raise Cancelled("下载已取消")
                self._job_update(job, state="downloading", source=src.get("name") or src.get("id"),
                                 message="正在下载", error="")
                try:
                    self._download_resumable(url, part, entry, job, cancel)
                    self._job_update(job, state="verifying", message="校验 SHA256")
                    got = _sha256_file(part)
                    if got != sha:
                        try:
                            os.remove(part)
                        except OSError:
                            pass
                        raise _HashMismatch("SHA256 校验失败（下载包损坏或被替换）")
                    os.replace(part, zip_path)
                    return zip_path
                except Cancelled:
                    try:
                        os.remove(part)
                    except OSError:
                        pass
                    raise
                except _HashMismatch as e:
                    errors.append("%s：%s" % (src.get("name") or src.get("id"), e))
                    break  # 地址内容不对，换下一个源，不原样重试
                except Exception as e:
                    errors.append("%s：%s" % (src.get("name") or src.get("id"), e))
                    if attempt == 0:
                        time.sleep(0.25)
                        continue
                    break
        raise ComponentError("所有下载源都失败（%s）" % "；".join(errors[-3:]))

    def _download_resumable(self, url, part_path, entry, job=None, cancel=None):
        total_hint = int(entry.get("size") or 0)
        existing = os.path.getsize(part_path) if os.path.isfile(part_path) else 0
        headers = {"User-Agent": USER_AGENT}
        if existing > 0:
            headers["Range"] = "bytes=%d-" % existing
        req = urllib.request.Request(url, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=max(self.timeout, 15.0))
        except urllib.error.HTTPError as e:
            if e.code == 416 and existing > 0:
                # Range 超出文件尾：已有内容就是全部
                self._job_update(job, downloaded=existing, total=existing, percent=100)
                return existing
            raise
        with resp:
            status = int(getattr(resp, "status", None) or resp.getcode() or 200)
            if existing > 0 and status == 206:
                mode, start = "ab", existing
                cr = resp.headers.get("Content-Range") or ""
                m = re.search(r"/(\d+)\s*$", cr)
                total = int(m.group(1)) if m else (total_hint or 0)
                if total and total < existing:
                    total = existing
            else:
                mode, start = "wb", 0
                cl = resp.headers.get("Content-Length")
                try:
                    total = int(cl) if cl else total_hint
                except ValueError:
                    total = total_hint
            if job is not None:
                self._job_update(job, downloaded=start, total=total or total_hint, state="downloading",
                                 percent=int(start * 100 / total) if total else 0)
            done = start
            last_push = 0.0
            with open(part_path, mode) as f:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled("下载已取消")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    now = time.time()
                    if job is not None and (now - last_push > 0.15):
                        last_push = now
                        self._job_update(job, downloaded=done,
                                         percent=(min(99, int(done * 100 / total)) if total else 0))
            if total and done < total:
                raise ComponentError("下载不完整（%d / %d 字节）" % (done, total))
            self._job_update(job, downloaded=done, total=total or done, percent=100)
            return done

    # ---------------- 依赖检查 ----------------
    def _check_deps(self, entry, installed):
        min_app = entry.get("min_app") or "1.0.0"
        if not version_satisfies(self.app_version, ">=" + min_app):
            raise ComponentError("「%s」需要 DeepBuddy %s 及以上版本（当前 %s）"
                                 % (entry.get("name") or entry["id"], min_app, self.app_version))
        for d in entry.get("depends") or []:
            did, spec = d.get("id"), d.get("version") or "*"
            rec = installed.get(did)
            if not rec:
                raise ComponentError("缺少依赖组件「%s」（要求 %s）" % (did, spec))
            if not rec.get("enabled", True):
                raise ComponentError("依赖组件「%s」已被禁用，请先启用" % did)
            if not version_satisfies(rec.get("version", ""), spec):
                raise ComponentError("依赖组件「%s」版本不满足（已装 %s，要求 %s）"
                                     % (did, rec.get("version", ""), spec))
        # 反向检查：已安装的组件如果依赖本组件，新版本必须仍然满足它们的约束
        new_ver = entry.get("version") or ""
        for other_id, rec in installed.items():
            if other_id == entry["id"]:
                continue
            manifest = rec.get("manifest") or {}
            for d in manifest.get("depends") or []:
                if d.get("id") == entry["id"] and not version_satisfies(new_ver, d.get("version") or "*"):
                    raise ComponentError("版本冲突：组件「%s」依赖 %s %s，当前要装的是 %s"
                                         % (other_id, entry["id"], d.get("version") or "*", new_ver))

    def _catalog_entry(self, cid):
        for e in self._catalog_entries():
            if e["id"] == cid:
                return e
        return None

    # ---------------- 安装（同步实现，后台线程调用） ----------------
    def install(self, cid, version=None, job=None, cancel=None):
        cid = str(cid or "").strip().lower()
        if not cid:
            raise ComponentError("组件 id 为空")
        if job is None:
            job = {"id": cid, "state": "queued", "version": version or "", "downloaded": 0,
                   "total": 0, "percent": 0, "error": "", "source": "", "message": ""}
            with self._lock:
                self._jobs[cid] = dict(job)
        with self._lock:
            payload = self._index
        if payload is None:
            payload, _meta = self.refresh_index()
        entry = self._catalog_entry(cid)
        if not entry:
            raise ComponentError("组件库中没有「%s」" % cid)
        ver = str(entry.get("version") or "")
        if not ver:
            raise ComponentError("「%s」缺少版本号" % (entry.get("name") or cid))
        if version and str(version) != ver:
            raise ComponentError("仅支持安装组件库当前版本 %s（请求的是 %s）" % (ver, version))
        if not entry.get("sha256") or not entry.get("urls"):
            raise ComponentError("「%s」尚未发布安装包" % (entry.get("name") or cid))
        with self._lock:
            installed = {k: dict(v) for k, v in self._registry["installed"].items()}
            rec = installed.get(cid)
            if rec and rec.get("version") == ver and os.path.isdir(self._version_dir(cid, ver)):
                self._job_update(job, state="done", version=ver, percent=100, message="已是最新")
                return {"ok": True, "id": cid, "version": ver, "unchanged": True}
            self._check_deps(entry, installed)
        self._job_update(job, state="downloading", version=ver, total=int(entry.get("size") or 0),
                         downloaded=0, percent=0, error="", message="开始下载")
        zip_path = os.path.join(self.cache_dir, entry["sha256"] + ".zip")
        self._fetch_with_fallback(entry, zip_path, job=job, cancel=cancel)
        if cancel is not None and cancel.is_set():
            raise Cancelled("安装已取消")
        self._job_update(job, state="installing", message="正在安装")
        res = self._install_from_zip(entry, zip_path, job=job)
        self._job_update(job, state="done", percent=100, message="安装完成", size=res.get("size"))
        return {"ok": True, "id": cid, "version": ver, "size": res.get("size"),
                "files": res.get("files"), "unchanged": False}

    def _install_from_zip(self, entry, zip_path, job=None):
        cid, ver = entry["id"], entry["version"]
        staging = os.path.join(self.staging_dir, "%s-%s-%s" % (cid, ver, uuid.uuid4().hex[:8]))
        os.makedirs(staging, exist_ok=False)
        final_dir = self._version_dir(cid, ver)
        old_bak = None
        try:
            _safe_extract(zip_path, staging)
            meta_path = os.path.join(staging, "component.json")
            if os.path.isfile(meta_path):
                try:
                    meta = _read_json(meta_path) or {}
                except Exception:
                    meta = {}
                if meta.get("id") and str(meta["id"]).lower() != cid:
                    raise ComponentError("组件包 id 与索引不一致：%s" % meta.get("id"))
                if meta.get("version") and str(meta["version"]) != ver:
                    raise ComponentError("组件包版本与索引不一致：%s" % meta.get("version"))
            entry_rel = str(entry.get("entry") or "").strip()
            if entry_rel:
                ep = os.path.abspath(os.path.join(staging, entry_rel))
                if not ep.startswith(os.path.abspath(staging) + os.sep) or not os.path.isfile(ep):
                    raise ComponentError("组件包缺少入口文件：%s" % entry_rel)
            files, total = _hash_tree(staging)
            if not files:
                raise ComponentError("组件包是空的")
            os.makedirs(os.path.dirname(final_dir), exist_ok=True)
            if os.path.isdir(final_dir):
                old_bak = final_dir + ".old-" + uuid.uuid4().hex[:6]
                os.replace(final_dir, old_bak)
            try:
                os.replace(staging, final_dir)
            except Exception:
                if old_bak and not os.path.isdir(final_dir):
                    os.replace(old_bak, final_dir)
                raise
            if old_bak:
                shutil.rmtree(old_bak, ignore_errors=True)
            with self._lock:
                reg = self._registry["installed"]
                prev = reg.get(cid)
                manifest = {k: entry.get(k) for k in
                            ("id", "name", "version", "summary", "entry", "permissions",
                             "depends", "min_app", "kind", "category", "notes")}
                manifest["urls"] = list(entry.get("urls") or [])
                manifest["sha256"] = entry.get("sha256", "")
                manifest["size"] = int(entry.get("size") or 0)
                rec = {"version": ver, "enabled": bool(prev.get("enabled", True)) if prev else True,
                       "installed_at": time.time(), "sha256": entry["sha256"], "size": total,
                       "files": files, "manifest": manifest}
                if prev and prev.get("version") and prev.get("version") != ver:
                    rec["rollback"] = {"version": prev.get("version"), "sha256": prev.get("sha256", "")}
                elif prev and prev.get("rollback"):
                    rec["rollback"] = prev["rollback"]
                reg[cid] = rec
                self._save_registry()
                keep = {ver}
                if rec.get("rollback"):
                    keep.add(rec["rollback"]["version"])
                self._prune_versions(cid, keep)
            return {"ok": True, "size": total, "files": len(files)}
        finally:
            if os.path.isdir(staging):
                shutil.rmtree(staging, ignore_errors=True)

    def _prune_versions(self, cid, keep):
        base = os.path.join(self.packages_dir, cid)
        if not os.path.isdir(base):
            return
        for name in os.listdir(base):
            if name in keep:
                continue
            p = os.path.join(base, name)
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                pass

    # ---------------- 卸载 / 启用 / 禁用 / 回滚 / 修复 ----------------
    def _dependents(self, cid, installed):
        out = []
        for other_id, rec in installed.items():
            if other_id == cid:
                continue
            for d in (rec.get("manifest") or {}).get("depends") or []:
                if d.get("id") == cid and rec.get("enabled", True):
                    out.append(other_id)
        return out

    def uninstall(self, cid):
        cid = str(cid or "").strip().lower()
        with self._lock:
            reg = self._registry["installed"]
            if cid not in reg:
                return {"ok": False, "error": "该组件尚未安装"}
            deps = self._dependents(cid, reg)
            if deps:
                return {"ok": False, "error": "组件「%s」正被依赖，请先卸载/禁用它们" % "、".join(deps)}
            reg.pop(cid, None)
            self._save_registry()
            d = os.path.join(self.packages_dir, cid)
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
            with self._lock:
                self._jobs.pop(cid, None)
        return {"ok": True, "id": cid}

    def set_enabled(self, cid, enabled):
        cid = str(cid or "").strip().lower()
        enabled = bool(enabled)
        with self._lock:
            reg = self._registry["installed"]
            rec = reg.get(cid)
            if not rec:
                return {"ok": False, "error": "该组件尚未安装"}
            if not enabled:
                deps = self._dependents(cid, reg)
                if deps:
                    return {"ok": False, "error": "组件「%s」正被依赖，不能禁用" % "、".join(deps)}
            rec["enabled"] = enabled
            self._save_registry()
        return {"ok": True, "id": cid, "enabled": enabled}

    def rollback(self, cid):
        cid = str(cid or "").strip().lower()
        with self._lock:
            reg = self._registry["installed"]
            rec = reg.get(cid)
            if not rec:
                return {"ok": False, "error": "该组件尚未安装"}
            rb = rec.get("rollback") or {}
            pv = str(rb.get("version") or "")
            if not pv or not os.path.isdir(self._version_dir(cid, pv)):
                return {"ok": False, "error": "没有可回滚的旧版本"}
            cur = rec.get("version", "")
            files, total = _hash_tree(self._version_dir(cid, pv))
            new_rec = dict(rec)
            new_rec.update({"version": pv, "sha256": rb.get("sha256", ""), "size": total,
                            "files": files, "installed_at": time.time(),
                            "rollback": {"version": cur, "sha256": rec.get("sha256", "")}})
            reg[cid] = new_rec
            self._save_registry()
        return {"ok": True, "id": cid, "version": pv, "from": cur}

    def verify_integrity(self, cid):
        cid = str(cid or "").strip().lower()
        with self._lock:
            rec = (self._registry["installed"].get(cid) or {}).copy()
        if not rec:
            return {"ok": False, "error": "该组件尚未安装"}
        vdir = self._version_dir(cid, rec.get("version", ""))
        missing, modified = [], []
        if not os.path.isdir(vdir):
            return {"ok": False, "missing": ["<版本目录不存在>"], "modified": []}
        for rel, sha in (rec.get("files") or {}).items():
            fp = os.path.join(vdir, *rel.split("/"))
            if not os.path.isfile(fp):
                missing.append(rel)
            elif _sha256_file(fp) != sha:
                modified.append(rel)
        return {"ok": not missing and not modified, "missing": missing, "modified": modified}

    def repair(self, cid, job=None, cancel=None):
        cid = str(cid or "").strip().lower()
        integ = self.verify_integrity(cid)
        if integ.get("error"):
            return {"ok": False, "error": integ["error"]}
        if integ.get("ok"):
            return {"ok": True, "id": cid, "repaired": False, "message": "文件完整，无需修复"}
        with self._lock:
            rec = dict(self._registry["installed"].get(cid) or {})
        manifest = dict(rec.get("manifest") or {})
        cat = self._catalog_entry(cid) or {}
        if cat and cat.get("version") == rec.get("version") and cat.get("sha256") == rec.get("sha256"):
            entry = dict(cat)
        else:
            entry = {
                "id": cid, "name": manifest.get("name") or cid,
                "version": rec.get("version", ""), "summary": manifest.get("summary", ""),
                "entry": manifest.get("entry", ""), "permissions": manifest.get("permissions") or [],
                "depends": manifest.get("depends") or [], "min_app": manifest.get("min_app", "0.0.0"),
                "sha256": rec.get("sha256") or manifest.get("sha256", ""),
                "urls": list(manifest.get("urls") or []), "size": int(rec.get("size") or 0),
            }
        if not entry.get("sha256") or not entry.get("urls"):
            raise ComponentError("缺少修复该组件所需的安装包信息（组件库中已下架且本地无缓存）")
        if job is None:
            job = {"id": cid, "state": "queued", "version": rec.get("version", ""), "downloaded": 0,
                   "total": 0, "percent": 0, "error": "", "source": "", "message": ""}
            with self._lock:
                self._jobs[cid] = dict(job)
        zip_path = os.path.join(self.cache_dir, entry["sha256"] + ".zip")
        self._fetch_with_fallback(entry, zip_path, job=job, cancel=cancel)
        self._job_update(job, state="installing", message="正在修复安装")
        res = self._install_from_zip(entry, zip_path, job=job)
        self._job_update(job, state="done", percent=100, message="修复完成")
        return {"ok": True, "id": cid, "repaired": True, "version": entry.get("version"),
                "size": res.get("size"), "files": res.get("files")}

    def start_repair(self, cid):
        cid = str(cid or "").strip().lower()
        if self._is_busy(cid):
            return {"ok": False, "error": "该组件正在处理中，请稍候"}
        job = {"id": cid, "state": "queued", "version": "", "downloaded": 0, "total": 0,
               "percent": 0, "error": "", "source": "", "message": "准备修复"}
        cancel = threading.Event()
        with self._lock:
            self._jobs[cid] = dict(job)
            self._cancel[cid] = cancel
        def _run():
            try:
                self.repair(cid, job=job, cancel=cancel)
            except Cancelled as e:
                self._job_update(job, state="cancelled", error=str(e), message="已取消")
            except Exception as e:
                self._job_update(job, state="error", error=str(e), message="修复失败")
            finally:
                with self._lock:
                    self._cancel.pop(cid, None)
        threading.Thread(target=_run, name="component-repair-" + cid, daemon=True).start()
        return {"ok": True, "job": dict(job)}

    # ---------------- 缓存 / 磁盘 ----------------
    def disk_usage(self):
        comps = {}
        total = 0
        try:
            for cid in os.listdir(self.packages_dir):
                sz = _dir_size(os.path.join(self.packages_dir, cid))
                comps[cid] = sz
                total += sz
        except OSError:
            pass
        cache = _dir_size(self.cache_dir) + _dir_size(self.staging_dir)
        return {"total": total, "cache": cache, "components": comps, "root": self.root}

    def clean_cache(self):
        freed = 0
        for d in (self.cache_dir, self.staging_dir):
            try:
                for name in os.listdir(d):
                    p = os.path.join(d, name)
                    sz = _dir_size(p) if os.path.isdir(p) else (os.path.getsize(p) if os.path.isfile(p) else 0)
                    if os.path.isdir(p):
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                    freed += sz
            except OSError:
                pass
        return {"ok": True, "freed": freed}

    # ---------------- 运行时入口 / 首次使用门禁 ----------------
    def active_path(self, cid, *parts):
        """返回已安装且启用的组件目录（或其中某文件）绝对路径；未启用返回 None。"""
        cid = str(cid or "").strip().lower()
        with self._lock:
            rec = (self._registry["installed"].get(cid) or {}).copy()
        if not rec or not rec.get("enabled", True):
            return None
        d = self._version_dir(cid, rec.get("version", ""))
        if not os.path.isdir(d):
            return None
        return os.path.join(d, *parts) if parts else d

    def installed_version(self, cid):
        cid = str(cid or "").strip().lower()
        with self._lock:
            rec = self._registry["installed"].get(cid)
        return (rec or {}).get("version", "") if rec and rec.get("enabled", True) else ""

    def gate(self, cid):
        """首次使用门禁：已安装→放行；旧版内置模块→放行；否则返回安装提示信息。"""
        cid = str(cid or "").strip().lower()
        rec = None
        with self._lock:
            rec = (self._registry["installed"].get(cid) or {}).copy()
        if rec and rec.get("enabled", True) and os.path.isdir(self._version_dir(cid, rec.get("version", ""))):
            return {"ok": True, "installed": True, "enabled": True, "version": rec.get("version", ""),
                    "bundled": False, "id": cid}
        legacy = LEGACY_MODULES.get(cid) or []
        if legacy and all(_module_available(m) for m in legacy):
            return {"ok": True, "installed": True, "enabled": True, "version": "bundled",
                    "bundled": True, "id": cid}
        entry = self._catalog_entry(cid)
        if entry and entry.get("sha256") and entry.get("urls"):
            return {"ok": True, "installed": False, "need_install": True, "id": cid,
                    "name": entry.get("name") or cid, "summary": entry.get("summary") or "",
                    "version": entry.get("version") or "", "size": int(entry.get("size") or 0),
                    "permissions": entry.get("permissions") or []}
        name = (entry or {}).get("name") or cid
        return {"ok": False, "installed": False, "id": cid,
                "error": "「%s」需要安装可选组件，但组件库暂时不可用，请稍后到「设置 → 组件中心」重试" % name}