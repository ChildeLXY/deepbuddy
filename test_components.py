# -*- coding: utf-8 -*-
"""V1.5.0 组件系统测试：签名/验签、断点续传、多源切换、原子安装、回滚、修复、依赖与门禁。"""
import hashlib
import http.server
import io
import json
import os
import random
import shutil
import sys
import tempfile
import threading
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import components as comp  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives import serialization  # noqa: E402

OK, FAIL = [], []


def check(name, cond, detail=""):
    (OK if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (("  -> " + str(detail)) if (detail and not cond) else ""))


def make_zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def make_zip_raw(infos):
    """infos: [(name, bytes)] 允许构造恶意路径。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in infos:
            zf.writestr(name, content)
    return buf.getvalue()


# ---------------- 测试密钥 ----------------
_priv = Ed25519PrivateKey.generate()
TEST_PRIV_HEX = _priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                                    serialization.NoEncryption()).hex()
TEST_PUB_HEX = _priv.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw).hex()
TEST_KEYS = {"test-key": TEST_PUB_HEX}

ALPHA1 = make_zip({"alpha.py": "ALPHA = '1.0.0'\n", "component.json": json.dumps({"id": "alpha", "version": "1.0.0"})})
ALPHA2 = make_zip({"alpha.py": "ALPHA = '1.1.0'\n", "lib/util.py": "X = 1\n",
                   "component.json": json.dumps({"id": "alpha", "version": "1.1.0"})})
BETA1 = make_zip({"beta.py": "BETA = '1.1.0'\n"})
GAMMA1 = make_zip({"gamma.py": "GAMMA = 1\n"})
EVIL = make_zip_raw([("../evil.py", b"boom"), ("ok.py", b"1")])
NOENTRY = make_zip({"other.py": "x = 1\n"})
_slow_rnd = random.Random(7)
SLOW = make_zip({"slow.bin": _slow_rnd.randbytes(200000)})  # 不可压缩，约 200 KB

SHA_ALPHA1 = hashlib.sha256(ALPHA1).hexdigest()
SHA_ALPHA2 = hashlib.sha256(ALPHA2).hexdigest()
SHA_BETA1 = hashlib.sha256(BETA1).hexdigest()
SHA_GAMMA1 = hashlib.sha256(GAMMA1).hexdigest()
SHA_EVIL = hashlib.sha256(EVIL).hexdigest()
SHA_NOENTRY = hashlib.sha256(NOENTRY).hexdigest()
SHA_SLOW = hashlib.sha256(SLOW).hexdigest()


def entry(**kw):
    e = {"id": "x", "name": "X", "version": "1.0.0", "summary": "", "kind": "official",
         "category": "general", "size": 0, "sha256": "", "urls": [], "entry": "", "min_app": "1.5.0",
         "depends": [], "permissions": [], "notes": ""}
    e.update(kw)
    return e


def payload_v1(extra=None, alpha_ver="1.0.0"):
    alpha_zip = ALPHA1 if alpha_ver == "1.0.0" else ALPHA2
    alpha_sha = SHA_ALPHA1 if alpha_ver == "1.0.0" else SHA_ALPHA2
    comps = [
        entry(id="alpha", name="Alpha 组件", version=alpha_ver, size=len(alpha_zip), sha256=alpha_sha,
              urls=["packages/alpha-%s.zip" % alpha_ver], entry="alpha.py", permissions=["file.read"]),
        entry(id="beta", name="Beta 组件", version="1.1.0", size=len(BETA1), sha256=SHA_BETA1,
              urls=["packages/beta-1.1.0.zip"], entry="beta.py",
              depends=[{"id": "alpha", "version": ">=1.0.0"}]),
        entry(id="gamma", name="Gamma 组件", version="1.0.0", size=len(GAMMA1), sha256=SHA_GAMMA1,
              urls=["packages/gamma-1.0.0.zip"], entry="gamma.py"),
        entry(id="demo", name="Demo 未发布", version="1.0.0"),  # coming_soon
        entry(id="too-new", name="未来组件", version="1.0.0", size=len(GAMMA1), sha256=SHA_GAMMA1,
              urls=["packages/gamma-1.0.0.zip"], min_app="9.0.0"),
        entry(id="conflict", name="冲突组件", version="1.0.0", size=len(GAMMA1), sha256=SHA_GAMMA1,
              urls=["packages/gamma-1.0.0.zip"], depends=[{"id": "alpha", "version": "<1.0.0"}]),
        entry(id="evilzip", name="恶意包", version="1.0.0", size=len(EVIL), sha256=SHA_EVIL,
              urls=["packages/evil.zip"]),
        entry(id="badsha", name="坏哈希", version="1.0.0", size=len(GAMMA1), sha256="0" * 64,
              urls=["packages/gamma-1.0.0.zip"]),
        entry(id="noentry", name="缺入口", version="1.0.0", size=len(NOENTRY), sha256=SHA_NOENTRY,
              urls=["packages/noentry.zip"], entry="missing.py"),
        entry(id="slow", name="慢速组件", version="1.0.0", size=len(SLOW), sha256=SHA_SLOW,
              urls=["packages/slow.zip"]),
    ]
    if extra:
        comps.extend(extra)
    return {"schema": 1, "generated_at": "2026-12-19T00:00:00Z", "components": comps}


class Srv:
    def __init__(self):
        self.routes = {}
        self.range_log = []
        self.hit_log = []
        self.fail_once = set()
        self.slow_delay = 0.02
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                outer.hit_log.append(path)
                if path in outer.fail_once:
                    outer.fail_once.discard(path)
                    self.send_response(503)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                item = outer.routes.get(path)
                if item is None:
                    self.send_response(404)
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
                if rng and rng.startswith("bytes="):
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
                            time.sleep(outer.slow_delay)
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


def signed(payload, key=TEST_PRIV_HEX, key_id="test-key"):
    return json.dumps(comp.sign_index(payload, key, key_id)).encode("utf-8")


def new_mgr(root, sources=None, app_version="1.5.0", timeout=5.0):
    return comp.ComponentManager(root=root, app_version=app_version, sources=sources,
                                 public_keys=TEST_KEYS, timeout=timeout)


def main():
    tmp = tempfile.mkdtemp(prefix="db_comp_test_")
    srv = Srv()
    try:
        # ============ 1. 版本工具 ============
        check("预发布版低于正式版", comp.compare_versions("1.5.0-preview", "1.5.0") < 0)
        check("1.5.0 高于 1.4.0", comp.compare_versions("1.5.0", "1.4.0") > 0)
        check("版本约束 >=", comp.version_satisfies("1.5.0-preview", ">=1.5.0")
              and comp.version_satisfies("1.5.0", ">=1.5.0") and not comp.version_satisfies("1.4.9", ">=1.5.0"))
        check("版本约束区间", comp.version_satisfies("1.2.0", ">=1.0.0,<2.0.0")
              and not comp.version_satisfies("2.0.0", ">=1.0.0,<2.0.0"))
        check("版本约束通配", comp.version_satisfies("9.9.9", "*"))

        # ============ 2. 签名 / 验签 ============
        p0 = payload_v1()
        doc0 = comp.sign_index(p0, TEST_PRIV_HEX, "test-key")
        ok, res = comp.verify_index(doc0, TEST_KEYS)
        check("官方签名索引验签通过", ok and len(res["components"]) == 10, res)
        tampered = json.loads(json.dumps(doc0))
        tampered["payload"]["components"][0]["sha256"] = "f" * 64
        ok2, res2 = comp.verify_index(tampered, TEST_KEYS)
        check("篡改索引内容后验签失败", ok2 is False, res2)
        badsig = json.loads(json.dumps(doc0))
        badsig["sig"] = "0" * 128
        check("篡改签名后验签失败", comp.verify_index(badsig, TEST_KEYS)[0] is False)
        check("未知 key_id 拒绝", comp.verify_index(doc0, {"other": TEST_PUB_HEX})[0] is False)
        check("内置公钥验签测试索引失败（非官方密钥）", comp.verify_index(doc0)[0] is False)
        check("alg 不支持拒绝", comp.verify_index({"alg": "none", "payload": p0, "sig": "0" * 128}, TEST_KEYS)[0] is False)

        # ============ 3. 安全解压 ============
        evil_zip = os.path.join(tmp, "evil.zip")
        open(evil_zip, "wb").write(EVIL)
        try:
            comp._safe_extract(evil_zip, os.path.join(tmp, "ex1"))
            check("路径穿越包被拦截", False, "未抛错")
        except comp.ComponentError:
            check("路径穿越包被拦截", True)
        ok_zip = os.path.join(tmp, "ok.zip")
        open(ok_zip, "wb").write(ALPHA1)
        ex_ok = os.path.join(tmp, "ex2")
        comp._safe_extract(ok_zip, ex_ok)
        check("正常包可解压且入口存在", os.path.isfile(os.path.join(ex_ok, "alpha.py")))

        # ============ 4. 本地 HTTP 服务 ============
        srv.routes.update({
            "/good/index.json": signed(payload_v1()),
            "/good/packages/alpha-1.0.0.zip": ALPHA1,
            "/good/packages/alpha-1.1.0.zip": ALPHA2,
            "/good/packages/beta-1.1.0.zip": BETA1,
            "/good/packages/gamma-1.0.0.zip": GAMMA1,
            "/good/packages/evil.zip": EVIL,
            "/good/packages/noentry.zip": NOENTRY,
            "/good/packages/slow.zip": ("slow", SLOW),
            "/bad/index.json": signed(payload_v1(), key_id="other-key"),
            "/unsigned/index.json": json.dumps({"schema": 1, "components": []}).encode(),
            "/404only/index.json": b"",
        })
        good_src = {"id": "good", "name": "本地测试源", "url": srv.base + "good/", "enabled": True}
        bad_src = {"id": "bad", "name": "坏源", "url": srv.base + "bad/", "enabled": True}
        unsigned_src = {"id": "unsigned", "name": "未签名源", "url": srv.base + "unsigned/", "enabled": True}

        # ============ 5. 下载源管理与索引刷新 ============
        m0 = new_mgr(os.path.join(tmp, "m0"), [dict(good_src)], timeout=3)
        st0 = m0.state()
        check("未拉取索引前使用官方蓝图占位", len([c for c in st0["components"] if c["kind"] == "official"]) >= 6
              and all(c["state"] == "coming_soon" for c in st0["components"]))
        payload, meta = m0.refresh_index()
        check("从本地源拉取签名索引成功", meta["source_id"] == "good" and len(payload["components"]) == 10, meta)
        try:
            m0.set_sources([{"id": "x", "name": "x", "url": "ftp://a/"}])
            check("非法下载源被拒绝", False, "未抛错")
        except comp.ComponentError:
            check("非法下载源被拒绝", True)
        try:
            m0.set_sources([{"id": "x", "name": "x", "url": "https://a/", "enabled": False}])
            check("全部禁用的下载源被拒绝", False, "未抛错")
        except comp.ComponentError:
            check("全部禁用的下载源被拒绝", True)
        srcs = m0.set_sources([{"id": "s1", "name": "源1", "url": "https://example.com/a", "enabled": True},
                               {"id": "s2", "name": "源2", "url": "https://example.com/b/", "enabled": False}])
        check("下载源保存时自动补斜杠", srcs[0]["url"] == "https://example.com/a/" and len(srcs) == 2)
        m0b = new_mgr(os.path.join(tmp, "m0"), None, timeout=3)
        check("下载源持久化到 sources.json", any(s["url"] == "https://example.com/a/" for s in m0b.sources()))
        rs = m0b.reset_sources()
        check("恢复默认下载源", any(s["id"] == "official" for s in rs) and len(rs) == len(comp.DEFAULT_SOURCES))

        # 坏源 + 好源 → 自动切换；未签名源被拒
        m1 = new_mgr(os.path.join(tmp, "m1"), [bad_src, unsigned_src, good_src], timeout=3)
        _p, meta1 = m1.refresh_index()
        check("坏签名/未签名源被跳过并切换到可用源", meta1["source_id"] == "good", meta1)
        m1bad = new_mgr(os.path.join(tmp, "m1bad"), [bad_src, unsigned_src], timeout=3)
        try:
            m1bad.refresh_index()
            check("全部源不可用时刷新索引报错", False, "未抛错")
        except comp.ComponentError as e:
            check("全部源不可用时刷新索引报错", "验签" in str(e) or "签名" in str(e) or "密钥" in str(e), e)

        # ============ 6. 安装 / 列表状态 ============
        root1 = os.path.join(tmp, "c1")
        mgr = new_mgr(root1, [dict(good_src)], timeout=3)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("签名/索引/下载源流程未抛异常", False, e)
        root1 = os.path.join(tmp, "c1")
        mgr = new_mgr(root1, [dict(good_src)], timeout=3)

    try:
        try:
            mgr.install("demo")
            check("未发布组件拒绝安装", False, "未抛错")
        except comp.ComponentError as e:
            check("未发布组件拒绝安装", "尚未发布" in str(e), e)
        res = mgr.install("alpha")
        vdir = os.path.join(root1, "packages", "alpha", "1.0.0")
        check("安装 alpha 成功并落地版本目录", res.get("ok") and os.path.isfile(os.path.join(vdir, "alpha.py")), res)
        check("active_path 指向已启用组件", mgr.active_path("alpha") == vdir, mgr.active_path("alpha"))
        check("installed_version 正确", mgr.installed_version("alpha") == "1.0.0")
        lst = {c["id"]: c for c in mgr.list_components()}
        check("列表状态：alpha=latest", lst["alpha"]["state"] == "latest" and lst["alpha"]["installed"], lst.get("alpha"))
        check("列表状态：gamma=available", lst["gamma"]["state"] == "available" and not lst["gamma"]["installed"])
        check("列表状态：demo=coming_soon", lst["demo"]["state"] == "coming_soon")
        check("安装后磁盘占用统计>0", mgr.disk_usage()["components"].get("alpha", 0) > 0)

        # 重复安装同版本 → unchanged
        res_dup = mgr.install("alpha")
        check("重复安装同版本直接返回 unchanged", res_dup.get("unchanged") is True)

        # 依赖缺失
        try:
            mgr2 = new_mgr(os.path.join(tmp, "c2"), [dict(good_src)], timeout=3)
            mgr2.install("beta")
            check("缺少依赖时拒绝安装", False, "未抛错")
        except comp.ComponentError as e:
            check("缺少依赖时拒绝安装", "缺少依赖组件" in str(e) and "alpha" in str(e), e)
        r2 = mgr2.install("alpha")
        r3 = mgr2.install("beta")
        check("先装依赖再装 beta 成功", r2.get("ok") and r3.get("ok"))

        # 依赖存在时禁止卸载/禁用被依赖者
        u_bad = mgr2.uninstall("alpha")
        check("被依赖的组件禁止卸载", u_bad.get("ok") is False and "依赖" in u_bad.get("error", ""), u_bad)
        d_bad = mgr2.set_enabled("alpha", False)
        check("被依赖的组件禁止禁用", d_bad.get("ok") is False and "依赖" in d_bad.get("error", ""), d_bad)
        check("卸载 beta 成功", mgr2.uninstall("beta").get("ok") is True)
        check("卸载依赖后 alpha 可卸载", mgr2.uninstall("alpha").get("ok") is True
              and not os.path.exists(os.path.join(tmp, "c2", "packages", "alpha")))
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("安装/依赖主流程未抛异常", False, e)

    # ============ 7. min_app / 依赖冲突 / 恶意包 / 坏哈希 / 缺入口 原子性 ============
    try:
        for cid, expect in (("too-new", "需要 DeepBuddy"), ("conflict", "版本不满足")):
            try:
                mgr.install(cid)
                check("拦截 %s" % cid, False, "未抛错")
            except comp.ComponentError as e:
                check("拦截 %s" % cid, expect in str(e), e)
        for cid, expect in (("evilzip", "非法路径"), ("badsha", "所有下载源都失败"), ("noentry", "缺少入口文件")):
            try:
                mgr.install(cid)
                check("拦截 %s" % cid, False, "未抛错")
            except comp.ComponentError as e:
                check("拦截 %s" % cid, expect in str(e), e)
            lst2 = {c["id"]: c for c in mgr.list_components()}
            check("%s 失败后未写入注册表" % cid, not lst2[cid]["installed"])
        staging_left = os.listdir(os.path.join(root1, "staging"))
        check("失败安装不残留 staging 目录", staging_left == [], staging_left)
        check("之前装好的 alpha 不受失败安装影响", mgr.installed_version("alpha") == "1.0.0")
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("异常/恶意包拦截流程未抛异常", False, e)

    # ============ 8. 断点续传 ============
    try:
        root_res = os.path.join(tmp, "c_resume")
        mgr_res = new_mgr(root_res, [dict(good_src)], timeout=3)
        mgr_res.refresh_index()
        part_path = os.path.join(root_res, "cache", SHA_ALPHA1 + ".zip.part")
        # 先放哈希表里的 SHA：续传内容按 alpha 包算
        with open(part_path, "wb") as f:
            f.write(ALPHA1[:len(ALPHA1) // 2])
        srv.range_log.clear()
        rres = mgr_res.install("alpha")
        used_range = [x for x in srv.range_log if x[0].endswith("alpha-1.0.0.zip")]
        check("断点续传发送 Range 请求并安装成功",
              rres.get("ok") and bool(used_range) and used_range[0][1] != "bytes=0-", used_range)
        check("续传后包 SHA 校验通过且 .part 被清理",
              not os.path.exists(part_path) and os.path.isfile(os.path.join(root_res, "cache", SHA_ALPHA1 + ".zip")))
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("断点续传流程未抛异常", False, e)

    # ============ 9. 多源回退（第一个源 503，第二个源可用） ============
    try:
        srv.fail_once.add("/good/packages/gamma-1.0.0.zip")
        r_g = mgr.install("gamma")
        check("下载源 503 时自动重试成功", r_g.get("ok") is True and mgr.installed_version("gamma") == "1.0.0", r_g)
        # 第一个源对包 404（不可用），第二个源可用 → 自动切到第二个源
        empty_src = {"id": "empty", "name": "空源", "url": srv.base + "empty/", "enabled": True}
        root_fb = os.path.join(tmp, "c_fb")
        mgr_fb = new_mgr(root_fb, [dict(empty_src), dict(good_src)], timeout=3)
        r_fb = mgr_fb.install("alpha")
        check("首个源 404 时自动切换下一个下载源", r_fb.get("ok") is True and mgr_fb.installed_version("alpha") == "1.0.0", r_fb)
    except Exception as e:
        check("下载源 503 时自动重试成功", False, e)

    # ============ 10. 更新 + 回滚 ============
    try:
        # 新索引：alpha 1.1.0
        p2 = payload_v1(alpha_ver="1.1.0")
        # 给 beta 也升个版本依赖 alpha>=1.1.0，测试升级后依赖仍满足
        for c in p2["components"]:
            if c["id"] == "beta":
                c["depends"] = [{"id": "alpha", "version": ">=1.1.0"}]
        srv.routes["/good/index.json"] = signed(p2)
        mgr.refresh_index()
        lst = {c["id"]: c for c in mgr.list_components()}
        check("索引更新后 alpha 状态为 update", lst["alpha"]["state"] == "update"
              and lst["alpha"]["version"] == "1.1.0" and lst["alpha"]["installed_version"] == "1.0.0", lst["alpha"])
        r_up = mgr.install("alpha")
        check("升级 alpha 到 1.1.0 成功", r_up.get("ok") and mgr.installed_version("alpha") == "1.1.0", r_up)
        st_rec = mgr._registry["installed"]["alpha"]
        check("升级后记录可回滚版本 1.0.0", (st_rec.get("rollback") or {}).get("version") == "1.0.0", st_rec.get("rollback"))
        check("升级后旧版本目录保留用于回滚", os.path.isdir(os.path.join(root1, "packages", "alpha", "1.0.0")))
        check("新版本目录生效且内容为新版", os.path.isfile(os.path.join(root1, "packages", "alpha", "1.1.0", "lib", "util.py")))
        rb = mgr.rollback("alpha")
        check("回滚到 1.0.0 成功", rb.get("ok") and mgr.installed_version("alpha") == "1.0.0", rb)
        content = open(os.path.join(mgr.active_path("alpha"), "alpha.py"), encoding="utf-8").read()
        check("回滚后实际运行内容为旧版", "1.0.0" in content, content)
        rb2 = mgr.rollback("alpha")
        check("可再次回滚回 1.1.0", rb2.get("ok") and mgr.installed_version("alpha") == "1.1.0", rb2)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("更新/回滚流程未抛异常", False, e)

    # ============ 11. 完整性校验与修复 ============
    try:
        vdir = mgr.active_path("alpha")
        integ0 = mgr.verify_integrity("alpha")
        check("刚装好的组件完整性通过", integ0.get("ok") is True, integ0)
        with open(os.path.join(vdir, "alpha.py"), "w", encoding="utf-8") as f:
            f.write("TAMPERED")
        os.remove(os.path.join(vdir, "lib", "util.py"))
        integ1 = mgr.verify_integrity("alpha")
        check("文件被改/缺失能被发现", integ1.get("ok") is False and "alpha.py" in integ1["modified"]
              and "lib/util.py" in integ1["missing"], integ1)
        rr = mgr.repair("alpha")
        check("修复成功恢复文件", rr.get("ok") and rr.get("repaired") is True, rr)
        check("修复后完整性通过", mgr.verify_integrity("alpha").get("ok") is True)
        check("已完整的组件修复直接返回无需修复", mgr.repair("alpha").get("repaired") is False)
        # 清缓存后再破坏 → 需要重新联网下载来修复
        cc = mgr.clean_cache()
        check("清理缓存释放空间", cc.get("ok") and cc.get("freed", 0) > 0 and os.listdir(os.path.join(root1, "cache")) == [],
              cc)
        os.remove(os.path.join(mgr.active_path("alpha"), "alpha.py"))
        srv.range_log.clear()
        rr2 = mgr.repair("alpha")
        check("清缓存后修复重新下载成功", rr2.get("ok") and mgr.verify_integrity("alpha").get("ok"), rr2)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("修复流程未抛异常", False, e)

    # ============ 12. 禁用/启用/卸载/门禁 ============
    try:
        root3 = os.path.join(tmp, "c3")
        mgr3 = new_mgr(root3, [dict(good_src)], timeout=3)
        mgr3.install("gamma")
        check("禁用组件成功", mgr3.set_enabled("gamma", False).get("ok") is True)
        check("禁用后 active_path 为 None", mgr3.active_path("gamma") is None)
        check("禁用后 installed_version 为空", mgr3.installed_version("gamma") == "")
        st = {c["id"]: c for c in mgr3.list_components()}
        check("列表里显示已安装但禁用", st["gamma"]["installed"] and st["gamma"]["enabled"] is False)
        check("再次启用成功", mgr3.set_enabled("gamma", True).get("ok") is True and mgr3.active_path("gamma"))
        g1 = mgr3.gate("gamma")
        check("已安装组件门禁放行", g1.get("ok") and g1.get("installed") is True and g1.get("bundled") is False, g1)
        g2 = mgr3.gate("demo")
        check("未发布组件门禁给出明确错误", g2.get("ok") is False and "组件库" in g2.get("error", ""), g2)
        g3 = mgr3.gate("slow")
        check("未安装但有包的门禁返回 need_install 信息", g3.get("need_install") is True
              and g3.get("size") == len(SLOW) and g3.get("name") == "慢速组件", g3)
        old_legacy = dict(comp.LEGACY_MODULES)
        comp.LEGACY_MODULES["voice-input"] = ["json"]  # 一定存在的模块，模拟旧版内置依赖
        g4 = mgr3.gate("voice-input")
        check("旧版内置模块回退放行（bundled）", g4.get("ok") is True and g4.get("bundled") is True, g4)
        comp.LEGACY_MODULES.clear()
        comp.LEGACY_MODULES.update(old_legacy)
        check("卸载组件成功", mgr3.uninstall("gamma").get("ok") is True
              and not os.path.exists(os.path.join(root3, "packages", "gamma")))
        check("卸载后 active_path 为 None", mgr3.active_path("gamma") is None)
        check("卸载未安装组件返回错误", mgr3.uninstall("gamma").get("ok") is False)
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("禁用/卸载/门禁流程未抛异常", False, e)

    # ============ 13. 后台任务进度 / 取消 ============
    try:
        root4 = os.path.join(tmp, "c4")
        mgr4 = new_mgr(root4, [dict(good_src)], timeout=3)
        mgr4.refresh_index()
        srv.slow_delay = 0.05
        r_start = mgr4.start_install("slow")
        check("后台安装任务启动", r_start.get("ok") is True)
        r_dup = mgr4.start_install("slow")
        check("同一组件正在安装时拒绝重复启动", r_dup.get("ok") is False and "正在" in r_dup.get("error", ""), r_dup)
        deadline = time.time() + 20
        snap = {}
        while time.time() < deadline:
            snap = mgr4.progress("slow")
            if snap.get("state") in ("done", "error", "cancelled"):
                break
            time.sleep(0.1)
        check("后台安装完成", snap.get("state") == "done" and mgr4.installed_version("slow") == "1.0.0", snap)
        # 取消场景（清掉缓存，确保重新走慢速下载）
        mgr4.uninstall("slow")
        mgr4.clean_cache()
        srv.slow_delay = 0.08
        mgr4.start_install("slow")
        time.sleep(0.35)
        c = mgr4.cancel_install("slow")
        deadline = time.time() + 15
        snap2 = {}
        while time.time() < deadline:
            snap2 = mgr4.progress("slow")
            if snap2.get("state") in ("cancelled", "error", "done"):
                break
            time.sleep(0.1)
        check("取消下载后状态为 cancelled", c.get("ok") is True and snap2.get("state") == "cancelled", snap2)
        check("取消后未安装且无 .part 残留",
              mgr4.installed_version("slow") == "" and not any(n.endswith(".part") for n in os.listdir(os.path.join(root4, "cache"))))
    except Exception as e:
        import traceback
        traceback.print_exc()
        check("后台任务流程未抛异常", False, e)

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