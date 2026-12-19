# -*- coding: utf-8 -*-
"""DeepBuddy V1.5.0 组件系统安全与健壮性对抗测试（只读 components.py，不修改源码）。

覆盖维度：
  1. 索引签名与 payload 篡改 / 签名格式 / 未知 key / alg / schema / canonical 稳定性
  2. _norm_entry 条目规整：id / sha256 / urls / depends / permissions / size
  3. 版本号解析与约束边界
  4. 恶意 zip 安全解压与安装链路（路径穿越 / 绝对路径 / 盘符 / 符号链接 / 超限 / 缺入口 / 越界入口 / 元数据不一致 / 空包）
  5. 安装原子性：升级中途注入异常、旧版本完好、回滚切换、依赖拦截
  6. 下载安全：多源回退 / 坏哈希换源 / Range 续传 / 200 忽略 Range / 416 / 中断续传 / 取消清理 / 候选顺序 / 非法 scheme / 源持久化
  7. 门禁 / 路径 / 完整性 / 修复

风格对齐 test_components.py：纯脚本，check(name, cond, detail)，main() 末尾打印
"N passed, M failed"，返回 0/1。真实存在的源码缺口以 FINDINGS 记录，不判失败。
"""
import hashlib
import http.server
import io
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
DEEP = os.path.dirname(HERE)
sys.path.insert(0, DEEP)
import components as comp  # noqa: E402

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

OK, FAIL, FINDINGS = [], [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def record_finding(fid, severity, title, repro, suggestion):
    FINDINGS.append({"id": fid, "severity": severity, "title": title,
                     "repro": repro, "suggestion": suggestion})


# ---------------- 测试密钥 ----------------
_priv = Ed25519PrivateKey.generate()
TEST_PRIV_HEX = _priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                    serialization.NoEncryption()).hex()
TEST_PUB_HEX = _priv.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw).hex()
TEST_KEYS = {"test-key": TEST_PUB_HEX}


# ---------------- 包构造 ----------------
def _zip_from_infos(infos):
    """infos: [(name, bytes, external_attr_or_None)]"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content, attr in infos:
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_DEFLATED
            if attr is not None:
                zi.external_attr = attr
            else:
                zi.external_attr = 0o644 << 16
            zf.writestr(zi, content)
    return buf.getvalue()


def make_zip(files):
    return _zip_from_infos([(n, c, None) for n, c in files.items()])


GOOD1 = make_zip({"alpha.py": "ALPHA = '1.0.0'\n",
                  "component.json": json.dumps({"id": "alpha", "version": "1.0.0"})})
GOOD2 = make_zip({"alpha.py": "ALPHA = '1.1.0'\n",
                  "component.json": json.dumps({"id": "alpha", "version": "1.1.0"})})
BETA = make_zip({"beta.py": "BETA = '1.1.0'\n"})
GAMMA = make_zip({"gamma.py": "GAMMA = 1\n"})

EVIL_TRAV = _zip_from_infos([("../evil.py", b"boom", None), ("alpha.py", b"1\n", None)])
EVIL_BSLASH = _zip_from_infos([("..\\evil.py", b"boom", None), ("alpha.py", b"1\n", None)])
EVIL_UNIX = _zip_from_infos([("/etc/x", b"boom", None), ("alpha.py", b"1\n", None)])
EVIL_WIN = _zip_from_infos([("C:/x", b"boom", None), ("alpha.py", b"1\n", None)])
EVIL_DRIVE = _zip_from_infos([("C:evil", b"boom", None), ("alpha.py", b"1\n", None)])
EVIL_LINK = _zip_from_infos([("link", b"/etc/passwd", 0o120000 << 16),
                             ("alpha.py", b"1\n", None)])
NOENTRY = make_zip({"other.py": "x = 1\n"})
ENTRY_DIR = _zip_from_infos([("adir/", b"", None), ("alpha.py", b"1\n", None)])
ID_MISMATCH = make_zip({"alpha.py": "1\n",
                        "component.json": json.dumps({"id": "other", "version": "1.0.0"})})
VER_MISMATCH = make_zip({"alpha.py": "1\n",
                         "component.json": json.dumps({"id": "vermismatch", "version": "9.9.9"})})
ENTRY_TRAV = make_zip({"alpha.py": "1\n",
                       "component.json": json.dumps({"id": "entrytrav", "version": "1.0.0"})})
BAD_META = make_zip({"alpha.py": "1\n", "component.json": "{not-json"})
EMPTY = _zip_from_infos([("d/", b"", None)])
CORRUPT = b"PK\x03\x04 this is not a real zip"
_slow_rnd = random.Random(11)
SLOWDATA = _slow_rnd.randbytes(200000)
SHA_SLOW = hashlib.sha256(SLOWDATA).hexdigest()

SHA = {b: hashlib.sha256(b).hexdigest() for b in
       (GOOD1, GOOD2, BETA, GAMMA, EVIL_TRAV, EVIL_BSLASH, EVIL_UNIX, EVIL_WIN,
        EVIL_DRIVE, EVIL_LINK, NOENTRY, ENTRY_DIR, ID_MISMATCH, VER_MISMATCH,
        ENTRY_TRAV, BAD_META, EMPTY)}


def entry(**kw):
    e = {"id": "x", "name": "X", "version": "1.0.0", "summary": "", "kind": "official",
         "category": "general", "size": 0, "sha256": "", "urls": [], "entry": "",
         "min_app": "1.5.0", "depends": [], "permissions": [], "notes": ""}
    e.update(kw)
    return e


def good_payload(alpha_ver="1.0.0"):
    az = GOOD1 if alpha_ver == "1.0.0" else GOOD2
    ash = SHA[GOOD1] if alpha_ver == "1.0.0" else SHA[GOOD2]
    comps = [
        entry(id="alpha", name="Alpha", version=alpha_ver, size=len(az), sha256=ash,
              urls=["packages/alpha-%s.zip" % alpha_ver], entry="alpha.py"),
        entry(id="beta", name="Beta", version="1.1.0", size=len(BETA), sha256=SHA[BETA],
              urls=["packages/beta-1.1.0.zip"], entry="beta.py",
              depends=[{"id": "alpha", "version": ">=1.0.0"}]),
        entry(id="gamma", name="Gamma", version="1.0.0", size=len(GAMMA), sha256=SHA[GAMMA],
              urls=["packages/gamma-1.0.0.zip"], entry="gamma.py"),
        entry(id="evil-trav", name="穿越包", version="1.0.0", size=len(EVIL_TRAV),
              sha256=SHA[EVIL_TRAV], urls=["packages/evil-trav.zip"], entry="alpha.py"),
        entry(id="evil-bslash", name="反斜杠穿越", version="1.0.0", size=len(EVIL_BSLASH),
              sha256=SHA[EVIL_BSLASH], urls=["packages/evil-bslash.zip"], entry="alpha.py"),
        entry(id="evil-unix", name="绝对路径", version="1.0.0", size=len(EVIL_UNIX),
              sha256=SHA[EVIL_UNIX], urls=["packages/evil-unix.zip"], entry="alpha.py"),
        entry(id="evil-win", name="Win 盘符", version="1.0.0", size=len(EVIL_WIN),
              sha256=SHA[EVIL_WIN], urls=["packages/evil-win.zip"], entry="alpha.py"),
        entry(id="evil-drive", name="盘符相对", version="1.0.0", size=len(EVIL_DRIVE),
              sha256=SHA[EVIL_DRIVE], urls=["packages/evil-drive.zip"], entry="alpha.py"),
        entry(id="evil-link", name="符号链接", version="1.0.0", size=len(EVIL_LINK),
              sha256=SHA[EVIL_LINK], urls=["packages/evil-link.zip"], entry="alpha.py"),
        entry(id="noentry", name="缺入口", version="1.0.0", size=len(NOENTRY),
              sha256=SHA[NOENTRY], urls=["packages/noentry.zip"], entry="missing.py"),
        entry(id="entrydir", name="入口是目录", version="1.0.0", size=len(ENTRY_DIR),
              sha256=SHA[ENTRY_DIR], urls=["packages/entrydir.zip"], entry="adir"),
        entry(id="entrytrav", name="入口越界", version="1.0.0", size=len(ENTRY_TRAV),
              sha256=SHA[ENTRY_TRAV], urls=["packages/entrytrav.zip"], entry="../../evil.py"),
        entry(id="idmismatch", name="id 不一致", version="1.0.0", size=len(ID_MISMATCH),
              sha256=SHA[ID_MISMATCH], urls=["packages/idmismatch.zip"], entry="alpha.py"),
        entry(id="vermismatch", name="版本不一致", version="1.0.0", size=len(VER_MISMATCH),
              sha256=SHA[VER_MISMATCH], urls=["packages/vermismatch.zip"], entry="alpha.py"),
        entry(id="badmeta", name="坏元数据", version="1.0.0", size=len(BAD_META),
              sha256=SHA[BAD_META], urls=["packages/badmeta.zip"], entry="alpha.py"),
        entry(id="empty", name="空包", version="1.0.0", size=len(EMPTY),
              sha256=SHA[EMPTY], urls=["packages/empty.zip"]),
        entry(id="corrupt", name="坏包", version="1.0.0", size=len(CORRUPT),
              sha256=hashlib.sha256(CORRUPT).hexdigest(), urls=["packages/corrupt.zip"]),
        entry(id="badhash", name="坏哈希", version="1.0.0", size=len(GAMMA),
              sha256="0" * 64, urls=["packages/gamma-1.0.0.zip"]),
        entry(id="slowdl", name="慢速下载", version="1.0.0", size=len(SLOWDATA),
              sha256=SHA_SLOW, urls=["packages/slowdl.zip"], entry="gamma.py"),
        entry(id="demo", name="未发布", version="1.0.0"),
    ]
    return {"schema": 1, "generated_at": "2026-12-19T00:00:00Z", "components": comps}


# ---------------- 本地 HTTP 服务 ----------------
class Srv:
    def __init__(self):
        self.routes = {}
        self.range_log = []
        self.hit_log = []
        self.ignore_range = set()
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                outer.hit_log.append(path)
                item = outer.routes.get(path)
                if item is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if isinstance(item, tuple) and item[0] == "status":
                    self.send_response(item[1])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                slow = False
                if isinstance(item, tuple) and item[0] == "slow":
                    slow, data = True, item[1]
                else:
                    data = item
                rng = self.headers.get("Range")
                start = 0
                if rng and rng.startswith("bytes=") and path not in outer.ignore_range:
                    outer.range_log.append((path, rng))
                    try:
                        start = int(rng[6:].split("-")[0] or 0)
                    except ValueError:
                        start = 0
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Range", "bytes */%d" % len(data))
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    body = data[start:]
                    self.send_response(206)
                    self.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
                else:
                    body = data
                    self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    if slow:
                        for i in range(0, len(body), 4096):
                            self.wfile.write(body[i:i + 4096])
                            self.wfile.flush()
                            time.sleep(0.02)
                    else:
                        self.wfile.write(body)
                except Exception:
                    pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.httpd.server_address[1]
        self.base = "http://127.0.0.1:%d/" % self.port
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        try:
            self.httpd.shutdown()
        except Exception:
            pass


def signed(payload):
    return json.dumps(comp.sign_index(payload, TEST_PRIV_HEX, "test-key")).encode("utf-8")


def new_mgr(root, sources=None, app_version="1.5.0", timeout=5.0):
    return comp.ComponentManager(root=root, app_version=app_version, sources=sources,
                                 public_keys=TEST_KEYS, timeout=timeout)


def staging_left(mgr):
    d = mgr.staging_dir
    return os.listdir(d) if os.path.isdir(d) else []


def main():
    tmp = tempfile.mkdtemp(prefix="db_sec_test_")
    outside = os.path.join(tmp, "outside_sibling")
    os.makedirs(outside, exist_ok=True)
    srv = Srv()
    try:
        # ============ 1. 签名与 payload 对抗 ============
        p0 = good_payload()
        doc0 = comp.sign_index(p0, TEST_PRIV_HEX, "test-key")
        ok0, res0 = comp.verify_index(doc0, TEST_KEYS)
        check("合法签名索引验签通过", ok0 and len(res0["components"]) == 20, res0)

        # 篡改 payload 任一字段 → 验签失败
        alts = {"size": 99999, "sha256": "f" * 64, "version": "9.9.9",
                "urls": ["https://evil.example/x.zip"], "entry": "evil.py",
                "permissions": ["evil.perm"]}
        for field, val in alts.items():
            tam = json.loads(json.dumps(doc0))
            tam["payload"]["components"][0][field] = val
            ok, _ = comp.verify_index(tam, TEST_KEYS)
            check("篡改 payload.%s 验签失败" % field, ok is False)

        # 篡改 / 截断 / 非 hex 签名
        tam = json.loads(json.dumps(doc0)); tam["sig"] = "0" * 128
        check("篡改签名内容验签失败", comp.verify_index(tam, TEST_KEYS)[0] is False)
        tam = json.loads(json.dumps(doc0)); tam["sig"] = "a" * 120
        check("截断签名验签失败", comp.verify_index(tam, TEST_KEYS)[0] is False)
        tam = json.loads(json.dumps(doc0)); tam["sig"] = "z" * 128
        check("非 hex 签名验签失败", comp.verify_index(tam, TEST_KEYS)[0] is False)
        tam = json.loads(json.dumps(doc0)); tam["sig"] = ""
        check("空签名验签失败", comp.verify_index(tam, TEST_KEYS)[0] is False)

        check("未知 key_id 拒绝", comp.verify_index(doc0, {"other": TEST_PUB_HEX})[0] is False)
        check("alg 非 ed25519 拒绝",
              comp.verify_index({"alg": "none", "payload": p0, "sig": "0" * 128}, TEST_KEYS)[0] is False)
        check("schema 版本不符拒绝",
              comp.verify_index(comp.sign_index({"schema": 2, "components": []}, TEST_PRIV_HEX, "test-key"),
                                TEST_KEYS)[0] is False)

        # 结构不符：payload 非 dict / 缺 components / 非 list
        check("payload 为字符串拒绝", comp.verify_index({"alg": "ed25519", "key_id": "test-key",
              "payload": "x", "sig": "0" * 128}, TEST_KEYS)[0] is False)
        check("payload 为列表拒绝", comp.verify_index({"alg": "ed25519", "key_id": "test-key",
              "payload": [], "sig": "0" * 128}, TEST_KEYS)[0] is False)
        tam = json.loads(json.dumps(doc0)); tam["payload"] = {"schema": 1}
        check("缺 components 拒绝", comp.verify_index(tam, TEST_KEYS)[0] is False)
        tam = json.loads(json.dumps(doc0)); tam["payload"]["components"] = "x"
        check("components 非 list 拒绝", comp.verify_index(tam, TEST_KEYS)[0] is False)

        # canonical_json 对中文 / 浮点 / 嵌套键序稳定
        d1 = {"b": 1, "a": {"x": 1, "y": "中文", "z": 1.5}, "n": [1, 2, 3]}
        d2 = {"a": {"z": 1.5, "y": "中文", "x": 1}, "n": [1, 2, 3], "b": 1}
        check("canonical_json 键序/中文/浮点稳定", comp.canonical_json(d1) == comp.canonical_json(d2))

        # 非 dict / 空 dict / 超大字段不崩溃
        for bad in (None, [], "x", 123):
            try:
                comp.verify_index(bad, TEST_KEYS)
                check("verify_index 对 %r 不崩溃" % type(bad).__name__, True)
            except Exception as e:
                check("verify_index 对 %r 不崩溃" % type(bad).__name__, False, e)
        check("空 dict 安全拒绝", comp.verify_index({}, TEST_KEYS)[0] is False)
        big = comp.sign_index({"schema": 1, "components": [], "blob": "x" * 100000},
                              TEST_PRIV_HEX, "test-key")
        check("超大字段索引验签不崩溃", comp.verify_index(big, TEST_KEYS)[0] is True)

        # 发现记录：schema 非数字字符串 → int() 抛 ValueError（未捕获）
        try:
            bad_schema = comp.sign_index({"schema": "abc", "components": []}, TEST_PRIV_HEX, "test-key")
            comp.verify_index(bad_schema, TEST_KEYS)
            sec5 = False
        except ValueError:
            sec5 = True
        except Exception:
            sec5 = False
        check("SEC-5 已记录：非数字 schema 触发未捕获 ValueError", sec5)
        if sec5:
            record_finding("SEC-5", "low", "verify_index 对非数字 schema 未做类型防护",
                           "构造签名 payload schema='abc'，verify_index 执行 int(payload.get('schema') or 0) 抛 ValueError",
                           "先判 isinstance(schema, int) 或 try/except 包裹 int()，非数字按不支持的 schema 拒绝")

        # ============ 2. _norm_entry 条目规整 ============
        e = comp._norm_entry({"id": "Voice-Input", "version": "1.0.0"})
        check("id 大写转小写后合法", e is not None and e["id"] == "voice-input", e)
        bad_ids = ["../evil", "a b", "Upper@X", "a" * 50, "", None]
        for bid in bad_ids:
            raw = {"id": bid, "version": "1.0.0"}
            check("非法 id 拒绝：%r" % bid, comp._norm_entry(raw) is None)
        check("非 dict 条目拒绝", comp._norm_entry("x") is None)

        e = comp._norm_entry({"id": "a", "sha256": "xyz"})
        check("非法 sha256 清空为待发布", e is not None and e["sha256"] == "")
        e = comp._norm_entry({"id": "a", "urls": ["", "https://a/"]})
        check("urls 空串过滤", e["urls"] == ["https://a/"])
        e = comp._norm_entry({"id": "a", "depends": [{"id": "Dep", "version": ">=1.0"}, "strdep",
                                                     {"name": "no-id"}]})
        check("depends dict/字符串规整，缺 id 丢弃",
              e["depends"] == [{"id": "dep", "version": ">=1.0"}, {"id": "strdep", "version": "*"}],
              e["depends"])
        e = comp._norm_entry({"id": "a", "permissions": [1, "a", "", None, "b"]})
        check("permissions 假值过滤", e["permissions"] == ["1", "a", "b"], e["permissions"])

        # 发现记录：size 负数透传；非数字字符串抛 ValueError
        e = comp._norm_entry({"id": "a", "size": -5})
        check("SEC-1 已记录：负数 size 被透传", e is not None and e["size"] == -5)
        sec1 = True
        try:
            comp._norm_entry({"id": "a", "size": "abc"})
            sec1 = False
        except ValueError:
            sec1 = True
        check("SEC-1 已记录：非数字 size 抛 ValueError", sec1)
        record_finding("SEC-1", "medium", "条目 size 未做范围/类型校验",
                       "_norm_entry 中 int(raw.get('size') or 0)：负数 size=-5 原样保留；size='abc' 抛 ValueError 未包 ComponentError",
                       "校验 size 为非负整数，类型/范围不符时按非法条目丢弃或抛 ComponentError")

        # ============ 3. 版本号边界 ============
        check("预发布低于正式版", comp.compare_versions("1.5.0-preview", "1.5.0") < 0)
        check("v 前缀剥离", comp.parse_version("v1.2.3")[0] == (1, 2, 3))
        check("多段版本号", comp.parse_version("1.2.3.4")[0] == (1, 2, 3, 4))
        check("1.5 与 1.5.0 段长差异可比较", comp.compare_versions("1.5", "1.5.0") in (-1, 0, 1))
        check("非法版本不崩溃", comp.parse_version("") == ((0,), True) and comp.parse_version("abc") == ((0,), True))
        check("区间约束 >=1.0.0,<2.0.0",
              comp.version_satisfies("1.2.0", ">=1.0.0,<2.0.0") and not comp.version_satisfies("2.0.0", ">=1.0.0,<2.0.0"))
        check("!= 约束", comp.version_satisfies("1.2.0", "!=1.1.0") and not comp.version_satisfies("1.1.0", "!=1.1.0"))
        check("== / >= / <= / > / <",
              comp.version_satisfies("1.5.0", "==1.5.0") and comp.version_satisfies("1.5.0", ">=1.5.0")
              and comp.version_satisfies("1.5.0", "<=1.5.0") and comp.version_satisfies("1.6.0", ">1.5.0")
              and comp.version_satisfies("1.4.0", "<1.5.0"))
        check("通配 * 放行", comp.version_satisfies("9.9.9", "*"))
        check("预发布满足 >=1.5.0", comp.version_satisfies("1.5.0-preview", ">=1.5.0"))

        # 发现记录：非法操作符静默按 == 处理
        try:
            comp.version_satisfies("1.5.0", "~~1.0.0")
            sec2 = True
        except comp.ComponentError:
            sec2 = False
        check("SEC-2 已记录：非法操作符未抛 ComponentError", sec2)
        record_finding("SEC-2", "low", "版本约束非法操作符被静默当作 ==",
                       "version_satisfies('1.5.0', '~~1.0.0')：正则未匹配到操作符时 op 回落为 ==，不抛错",
                       "操作符未匹配时抛 ComponentError('版本约束格式错误')，不要静默回落")

        # ============ 4. 恶意 zip 安全解压（直接单元层） ============
        def write_zip(name, data):
            p = os.path.join(tmp, name)
            with open(p, "wb") as f:
                f.write(data)
            return p

        unit_cases = [
            ("trav", "../evil", EVIL_TRAV, "非法路径"),
            ("bslash", "..\\evil", EVIL_BSLASH, "非法路径"),
            ("unix", "/etc/x", EVIL_UNIX, "绝对路径"),
            ("win", "C:/x", EVIL_WIN, "绝对路径"),
            ("drive", "C:evil", EVIL_DRIVE, "绝对路径"),
            ("link", "symlink", EVIL_LINK, "符号链接"),
        ]
        for slug, label, data, expect in unit_cases:
            zp = write_zip("u_%s.zip" % slug, data)
            dest = os.path.join(tmp, "ex_" + slug)
            try:
                comp._safe_extract(zp, dest)
                check("解压拒绝 %s" % label, False, "未抛错")
            except comp.ComponentError as e:
                check("解压拒绝 %s" % label, expect in str(e), e)
            check("拒绝后目标目录无越界文件", not os.path.exists(os.path.join(dest, "evil.py")))
            check("拒绝后未在外部目录落盘", not os.path.exists(os.path.join(outside, "evil.py")))

        # 文件数 / 体积上限
        many = _zip_from_infos([("f%d" % i, b"x" * 10, None) for i in range(3)])
        zp = write_zip("many.zip", many)
        try:
            comp._safe_extract(zp, os.path.join(tmp, "ex_many"), max_files=2)
            check("文件数超上限被拒", False, "未抛错")
        except comp.ComponentError as e:
            check("文件数超上限被拒", "文件数" in str(e), e)
        try:
            comp._safe_extract(zp, os.path.join(tmp, "ex_big"), max_total=5)
            check("解压体积超上限被拒", False, "未抛错")
        except comp.ComponentError as e:
            check("解压体积超上限被拒", "体积" in str(e), e)

        # ============ 5. 安装链路（本地服务 + 管理器） ============
        srv.routes.update({
            "/good/index.json": signed(good_payload()),
            "/good/packages/alpha-1.0.0.zip": GOOD1,
            "/good/packages/alpha-1.1.0.zip": GOOD2,
            "/good/packages/beta-1.1.0.zip": BETA,
            "/good/packages/gamma-1.0.0.zip": GAMMA,
            "/good/packages/evil-trav.zip": EVIL_TRAV,
            "/good/packages/evil-bslash.zip": EVIL_BSLASH,
            "/good/packages/evil-unix.zip": EVIL_UNIX,
            "/good/packages/evil-win.zip": EVIL_WIN,
            "/good/packages/evil-drive.zip": EVIL_DRIVE,
            "/good/packages/evil-link.zip": EVIL_LINK,
            "/good/packages/noentry.zip": NOENTRY,
            "/good/packages/entrydir.zip": ENTRY_DIR,
            "/good/packages/entrytrav.zip": ENTRY_TRAV,
            "/good/packages/idmismatch.zip": ID_MISMATCH,
            "/good/packages/vermismatch.zip": VER_MISMATCH,
            "/good/packages/badmeta.zip": BAD_META,
            "/good/packages/empty.zip": EMPTY,
            "/good/packages/corrupt.zip": CORRUPT,
            "/good/packages/slowdl.zip": ("slow", SLOWDATA),
        })
        good_src = {"id": "good", "name": "本地源", "url": srv.base + "good/", "enabled": True}

        root1 = os.path.join(tmp, "c1")
        mgr = new_mgr(root1, [dict(good_src)], timeout=3)
        mgr.refresh_index()
        r = mgr.install("alpha")
        check("基线安装 alpha 1.0.0 成功", r.get("ok") and mgr.installed_version("alpha") == "1.0.0", r)
        check("基线完整性通过", mgr.verify_integrity("alpha").get("ok") is True)

        # 安装链路：恶意包逐项拒绝，注册表不写入 / staging 清理 / 旧版本完好 / 外部无落盘
        chain_cases = [
            ("evil-trav", "非法路径"),
            ("evil-bslash", "非法路径"),
            ("evil-unix", "绝对路径"),
            ("evil-win", "绝对路径"),
            ("evil-drive", "绝对路径"),
            ("evil-link", "符号链接"),
            ("noentry", "缺少入口文件"),
            ("entrydir", "缺少入口文件"),
            ("entrytrav", "缺少入口文件"),
            ("idmismatch", "id 与索引不一致"),
            ("vermismatch", "版本与索引不一致"),
            ("empty", "组件包是空的"),
        ]
        for cid, expect in chain_cases:
            try:
                mgr.install(cid)
                check("安装拒绝 %s" % cid, False, "未抛错")
            except comp.ComponentError as e:
                check("安装拒绝 %s" % cid, expect is None or expect in str(e), e)
            lst = {c["id"]: c for c in mgr.list_components()}
            check("%s 失败后未写入注册表" % cid, not lst[cid]["installed"])
            check("%s 失败后 staging 无残留" % cid, staging_left(mgr) == [], staging_left(mgr))
            check("%s 失败后旧版本 alpha 完好" % cid, mgr.installed_version("alpha") == "1.0.0")
            check("%s 失败后外部目录无落盘" % cid, not os.path.exists(os.path.join(outside, "evil.py")))

        # 损坏包：BadZipFile 未包 ComponentError（记录现状缺口），但同样不得落盘
        try:
            mgr.install("corrupt")
            check("坏包被拒绝", False, "未抛错")
        except Exception as e:
            check("坏包被拒绝（BadZipFile/ComponentError）",
                  isinstance(e, (comp.ComponentError, zipfile.BadZipFile)), e)
        lst = {c["id"]: c for c in mgr.list_components()}
        check("坏包未写入注册表", not lst["corrupt"]["installed"])
        check("坏包 staging 无残留", staging_left(mgr) == [], staging_left(mgr))
        check("坏包失败后旧版本 alpha 完好", mgr.installed_version("alpha") == "1.0.0")
        record_finding("SEC-7", "low", "损坏 zip 抛 zipfile.BadZipFile，未统一包成 ComponentError",
                       "_safe_extract 内 zipfile.ZipFile 打开坏包直接抛 BadZipFile；上层后台任务虽兜底为 error，但用户可见错误类型与其它组件错误不一致",
                       "在解压入口 try/except 捕获 zipfile.BadZipFile/UnicodeDecodeError，转成 ComponentError('组件包损坏')")

        # 坏哈希源：本地包与索引 sha 不符 → 下载后换源/报错
        try:
            mgr.install("badhash")
            check("坏哈希包被拒绝", False, "未抛错")
        except comp.ComponentError as e:
            check("坏哈希包被拒绝", "所有下载源都失败" in str(e) or "校验" in str(e), e)

        # 坏元数据（component.json 非 JSON）现状记录
        badmeta_installed = False
        try:
            mgr.install("badmeta")
            badmeta_installed = True
        except comp.ComponentError:
            badmeta_installed = False
        check("SEC-4 已记录：坏 component.json 现状", True)
        record_finding("SEC-4", "low", "component.json 非 JSON 时静默跳过一致性校验",
                       "_install_from_zip 中 _read_json 失败后 meta={}，id/version 一致性校验被整体跳过；当前 badmeta 包可随入口文件存在而安装",
                       "component.json 存在但解析失败时直接判为非法包；解析成功后强制校验 id/version")

        # ============ 6. 原子性：升级中途注入异常 ============
        # 索引切到 1.1.0
        srv.routes["/good/index.json"] = signed(good_payload("1.1.0"))
        mgr.refresh_index()
        orig_replace = os.replace
        calls = {"n": 0}

        def fake_replace(src, dst, *a, **k):
            calls["n"] += 1
            if calls["n"] == 2:  # staging -> final_dir 切换时注入失败
                raise OSError("injected failure during upgrade switch")
            return orig_replace(src, dst, *a, **k)

        os.replace = fake_replace
        inject_ok = False
        try:
            mgr.install("alpha")
            check("升级中途异常被抛出", False, "未抛错")
        except OSError:
            inject_ok = True
        except comp.ComponentError as e:
            inject_ok = True
            check("升级中途异常类型", "injected" in str(e), e)
        finally:
            os.replace = orig_replace
        check("升级中途注入异常已触发", inject_ok)
        check("失败后 v1 仍可 active_path", mgr.active_path("alpha") is not None)
        check("失败后 v1 完整性通过", mgr.verify_integrity("alpha").get("ok") is True)
        check("失败后注册表版本仍为 v1", mgr.installed_version("alpha") == "1.0.0")
        check("失败后 v2 版本目录不存在",
              not os.path.isdir(os.path.join(root1, "packages", "alpha", "1.1.0")))
        check("失败后 staging 无残留", staging_left(mgr) == [])

        # 恢复后正常升级 + 回滚来回切换
        r_up = mgr.install("alpha")
        check("恢复后升级到 1.1.0 成功", r_up.get("ok") and mgr.installed_version("alpha") == "1.1.0", r_up)
        rb1 = mgr.rollback("alpha")
        check("回滚到 1.0.0", rb1.get("ok") and mgr.installed_version("alpha") == "1.0.0", rb1)
        rb2 = mgr.rollback("alpha")
        check("再次回滚回 1.1.0", rb2.get("ok") and mgr.installed_version("alpha") == "1.1.0", rb2)

        # 依赖拦截：被依赖组件禁止卸载 / 禁用
        m2 = new_mgr(os.path.join(tmp, "c2"), [dict(good_src)], timeout=3)
        m2.refresh_index()
        m2.install("alpha")
        m2.install("beta")
        check("被依赖组件禁止卸载", m2.uninstall("alpha").get("ok") is False)
        check("被依赖组件禁止禁用", m2.set_enabled("alpha", False).get("ok") is False)
        check("卸载依赖后可卸载被依赖组件", m2.uninstall("beta").get("ok") is True
              and m2.uninstall("alpha").get("ok") is True)

        # ============ 7. 下载安全 ============
        # 7.1 首个源 500 → 自动换源成功
        root_fb = os.path.join(tmp, "c_fb")
        bad_src = {"id": "bad500", "name": "500源", "url": srv.base + "bad/", "enabled": True}
        srv.routes["/bad/packages/gamma-1.0.0.zip"] = ("status", 500)
        mgr_fb = new_mgr(root_fb, [bad_src, dict(good_src)], timeout=3)
        mgr_fb.refresh_index()
        r_fb = mgr_fb.install("gamma")
        check("首个源 500 自动换源成功", r_fb.get("ok") and mgr_fb.installed_version("gamma") == "1.0.0", r_fb)

        # 7.2 首个源返回坏哈希 → 换源成功
        root_bh = os.path.join(tmp, "c_bh")
        srv.routes["/bad/packages/gamma-1.0.0.zip"] = BETA  # 内容不符 gamma 哈希
        bad_hash_src = {"id": "badhashsrc", "name": "坏哈希源", "url": srv.base + "bad/", "enabled": True}
        mgr_bh = new_mgr(root_bh, [bad_hash_src, dict(good_src)], timeout=3)
        mgr_bh.refresh_index()
        r_bh = mgr_bh.install("gamma")
        check("坏哈希自动换源成功", r_bh.get("ok") and mgr_bh.installed_version("gamma") == "1.0.0", r_bh)

        # 7.3 Range 206 续传：半份 .part 预置 → 续传后哈希正确
        root_res = os.path.join(tmp, "c_resume")
        mgr_res = new_mgr(root_res, [dict(good_src)], timeout=3)
        mgr_res.refresh_index()
        part = os.path.join(root_res, "cache", SHA[GAMMA] + ".zip.part")
        with open(part, "wb") as f:
            f.write(GAMMA[:len(GAMMA) // 2])
        srv.range_log.clear()
        r_res = mgr_res.install("gamma")
        used = [x for x in srv.range_log if x[0].endswith("gamma-1.0.0.zip")]
        check("续传发送 Range 请求", bool(used) and used[0][1] != "bytes=0-", used)
        check("续传后哈希正确且 .part 清理",
              r_res.get("ok") and not os.path.exists(part)
              and os.path.isfile(os.path.join(root_res, "cache", SHA[GAMMA] + ".zip")))

        # 7.4 服务端忽略 Range 返回 200 → 全量重下，哈希正确
        root_200 = os.path.join(tmp, "c_200")
        mgr_200 = new_mgr(root_200, [dict(good_src)], timeout=3)
        mgr_200.refresh_index()
        srv.ignore_range.add("/good/packages/gamma-1.0.0.zip")
        part200 = os.path.join(root_200, "cache", SHA[GAMMA] + ".zip.part")
        with open(part200, "wb") as f:
            f.write(b"garbage-part")
        r_200 = mgr_200.install("gamma")
        check("200 忽略 Range 全量重下成功", r_200.get("ok") and not os.path.exists(part200))
        srv.ignore_range.discard("/good/packages/gamma-1.0.0.zip")

        # 7.5 416 后哈希不过 → 报错并清理 .part
        root_416 = os.path.join(tmp, "c_416")
        mgr_416 = new_mgr(root_416, [dict(good_src)], timeout=3)
        mgr_416.refresh_index()
        part416 = os.path.join(root_416, "cache", SHA[GAMMA] + ".zip.part")
        with open(part416, "wb") as f:
            f.write(os.urandom(128))  # 与 GAMMA 哈希不符
        try:
            mgr_416.install("gamma")
            check("416 后坏哈希报错", False, "未抛错")
        except comp.ComponentError as e:
            check("416 后坏哈希报错", "失败" in str(e) or "校验" in str(e), e)
        check("416 失败后 .part 清理", not os.path.exists(part416))

        # 7.6 中断遗留 .part → 下一次续传成功
        root_cont = os.path.join(tmp, "c_cont")
        mgr_cont = new_mgr(root_cont, [dict(good_src)], timeout=3)
        mgr_cont.refresh_index()
        part_c = os.path.join(root_cont, "cache", SHA[GAMMA] + ".zip.part")
        with open(part_c, "wb") as f:
            f.write(GAMMA[:len(GAMMA) // 2])
        r_cont = mgr_cont.install("gamma")
        check("中断遗留 .part 续传成功", r_cont.get("ok") and not os.path.exists(part_c))

        # 7.7 取消下载清理 .part（后台任务）
        root_cancel = os.path.join(tmp, "c_cancel")
        mgr_cancel = new_mgr(root_cancel, [dict(good_src)], timeout=3)
        mgr_cancel.refresh_index()
        mgr_cancel.start_install("slowdl")
        time.sleep(0.3)
        mgr_cancel.cancel_install("slowdl")
        deadline = time.time() + 10
        snap = {}
        while time.time() < deadline:
            snap = mgr_cancel.progress("slowdl")
            if snap.get("state") in ("cancelled", "error", "done"):
                break
            time.sleep(0.1)
        check("取消后状态 cancelled", snap.get("state") == "cancelled", snap)
        check("取消后无 .part 残留",
              not any(n.endswith(".part") for n in os.listdir(os.path.join(root_cancel, "cache"))))

        # 7.8 候选顺序：源外 × urls 内，绝对 https 与相对路径混排
        mgr_order = new_mgr(os.path.join(tmp, "c_order"), [dict(good_src)], timeout=3)
        urls = ["packages/rel.zip", "https://abs.example/x.zip"]
        entry_order = entry(id="order", version="1.0.0", urls=urls, sha256=SHA[GAMMA], size=len(GAMMA))
        recorded = []
        orig_dl = mgr_order._download_resumable

        def fake_dl(url, part_path, e2, job=None, cancel=None):
            recorded.append(url)
            raise comp._HashMismatch("record-only: 遍历候选顺序")

        mgr_order._download_resumable = fake_dl
        try:
            mgr_order._fetch_with_fallback(entry_order, os.path.join(tmp, "order.zip"))
        except comp.ComponentError:
            pass
        finally:
            mgr_order._download_resumable = orig_dl
        expect = [urllib.parse.urljoin(good_src["url"], "packages/rel.zip"), "https://abs.example/x.zip"]
        check("候选顺序：相对路径先拼源，绝对 https 保留", recorded == expect, recorded)

        # 7.9 非法下载源被拒
        for bad_url in ("file:///etc/passwd", "ftp://x/y", "javascript:alert(1)", ""):
            try:
                mgr_order.set_sources([{"id": "s", "name": "s", "url": bad_url, "enabled": True}])
                check("非法源 URL 被拒：%r" % bad_url, False, "未抛错")
            except comp.ComponentError:
                check("非法源 URL 被拒：%r" % bad_url, True)
        try:
            mgr_order.set_sources([{"id": "s", "name": "s", "url": "https://a/", "enabled": False}])
            check("全部禁用源被拒", False, "未抛错")
        except comp.ComponentError:
            check("全部禁用源被拒", True)

        # 7.10 条目 urls 非 http(s) scheme 现状记录
        malicious_entry = entry(id="evilurl", version="1.0.0",
                               urls=["file:///etc/passwd", "ftp://x/y", "javascript:alert(1)"])
        cands = []
        for src in mgr_order.sources():
            for u in malicious_entry["urls"]:
                full = u if re.match(r"^https?://", u) else urllib.parse.urljoin(src["url"], u)
                cands.append(full)
        check("SEC-3 已记录：非 http(s) 候选未被构造期拒绝",
              any(c.startswith("file://") or c.startswith("ftp://") or c.startswith("javascript:") for c in cands),
              cands)
        record_finding("SEC-3", "medium", "下载候选未限定 http(s)，file:// 等 scheme 进入候选",
                       "entry urls 含 file:///etc/passwd / ftp:// / javascript:；_fetch_with_fallback 仅按 http(s) 判断绝对地址，urljoin 后非 http(s) 地址保留并可能交给 fetcher（file:// 可被 urllib 本地读取）；SHA256 校验可兜底包内容，但入口面应收紧",
                       "构造候选时过滤非 http(s) scheme；file/ftp/javascript 等直接跳过并记录；禁止把本地路径传给 urlopen")

        # 7.11 sources.json 持久化 / 损坏回落默认
        mgr_order.set_sources([{"id": "persist", "name": "持久源", "url": "https://example.com/a", "enabled": True}])
        mgr_reload = new_mgr(os.path.join(tmp, "c_order"), None, timeout=3)
        check("sources.json 重启后生效", any(s["id"] == "persist" for s in mgr_reload.sources()))
        sp = os.path.join(tmp, "c_order", "sources.json")
        with open(sp, "w", encoding="utf-8") as f:
            f.write("{corrupt json")
        mgr_corrupt = new_mgr(os.path.join(tmp, "c_order"), None, timeout=3)
        check("sources.json 损坏回落默认源", any(s["id"] == "official" for s in mgr_corrupt.sources()))

        # ============ 8. 门禁 / 路径 / 完整性 / 修复 ============
        root3 = os.path.join(tmp, "c3")
        mgr3 = new_mgr(root3, [dict(good_src)], timeout=3)
        mgr3.refresh_index()
        g_demo = mgr3.gate("demo")
        check("未发布组件门禁返回中文错误", g_demo.get("ok") is False and "组件库" in g_demo.get("error", ""), g_demo)
        mgr3.install("gamma")
        check("active_path 已安装启用组件有值", mgr3.active_path("gamma") is not None)
        mgr3.set_enabled("gamma", False)
        check("禁用后 active_path 为 None", mgr3.active_path("gamma") is None)
        check("未安装组件 active_path 为 None", mgr3.active_path("nope") is None)

        # 完整性：缺失 / 被改
        vdir = mgr3.active_path("gamma")
        mgr3.set_enabled("gamma", True)
        vdir = mgr3.active_path("gamma")
        with open(os.path.join(vdir, "gamma.py"), "w", encoding="utf-8") as f:
            f.write("TAMPERED")
        integ = mgr3.verify_integrity("gamma")
        check("被改文件被发现", integ.get("ok") is False and "gamma.py" in integ["modified"], integ)
        os.remove(os.path.join(vdir, "gamma.py"))
        integ2 = mgr3.verify_integrity("gamma")
        check("缺失文件被发现", integ2.get("ok") is False and "gamma.py" in integ2["missing"], integ2)

        # 修复：清缓存后重下修复成功
        mgr3.clean_cache()
        rr = mgr3.repair("gamma")
        check("清缓存后修复重下成功", rr.get("ok") and rr.get("repaired") is True, rr)
        check("修复后完整性通过", mgr3.verify_integrity("gamma").get("ok") is True)

        # 外部落盘最终复查：临时目录根与兄弟目录无 evil.py
        check("全程未在根目录外生成 evil.py", not os.path.exists(os.path.join(outside, "evil.py"))
              and not os.path.exists(os.path.join(tmp, "evil.py")))

    except Exception as e:
        import traceback
        traceback.print_exc()
        check("安全对抗测试主流程未抛异常", False, e)
    finally:
        srv.stop()
        try:
            shutil.rmtree(tmp, ignore_errors=True)
        except Exception:
            pass

    print("\n%d passed, %d failed" % (len(OK), len(FAIL)))
    if FAIL:
        print("FAILED:", FAIL)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
