"""DeepBuddy 组件仓库维护工具（component_tool.py）。

用法（在 D:\\DeepBuddy 下）：
    python component_tool.py keygen   --out _keys/component_signing_ed25519.key
    python component_tool.py pack     --src <组件目录> --id voice-input --name 离线语音识别 \
                                      --version 1.1.0 --entry voice_input.py \
                                      --summary "本地 Whisper 离线转写" --out dist_components/packages/voice-input-1.1.0.zip \
                                      --entry-json dist_components/entries/voice-input.json
    python component_tool.py build-index --entries dist_components/entries --key _keys/component_signing_ed25519.key \
                                      --out dist_components/index.json
    python component_tool.py verify-index --index dist_components/index.json

私钥永远不要进仓库/发给别人；仓库里只有 components.py 内置的公钥。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import components as comp  # noqa: E402


def _read_key(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read().strip()


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(262144)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def cmd_keygen(args):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    if os.path.exists(args.out) and not args.force:
        print("已存在，未覆盖：%s（加 --force 覆盖）" % args.out)
    else:
        k = Ed25519PrivateKey.generate()
        raw = k.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
        with open(args.out, "w", encoding="ascii") as f:
            f.write(raw.hex())
        print("私钥已写入：%s（切勿提交到仓库）" % args.out)
    raw = bytes.fromhex(_read_key(args.out))
    k = Ed25519PrivateKey.from_private_bytes(raw)
    pub = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    print("key_id=%s" % args.key_id)
    print("pubkey_hex=%s" % pub.hex())
    return 0


def _collect_files(src):
    out = []
    src = os.path.abspath(src)
    for base, dirs, names in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in ("__pycache__", ".git", ".idea", ".vscode"))
        for fn in sorted(names):
            if fn.endswith((".pyc", ".pyo", ".DS_Store")):
                continue
            full = os.path.join(base, fn)
            rel = os.path.relpath(full, src).replace("\\", "/")
            out.append((rel, full))
    out.sort(key=lambda x: x[0])
    return out


def cmd_pack(args):
    files = _collect_files(args.src)
    if not files:
        print("源目录是空的：%s" % args.src)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel, full in files:
            zi = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = 0o644 << 16
            with open(full, "rb") as f, zf.open(zi, "w") as dst:
                while True:
                    b = f.read(1024 * 1024)
                    if not b:
                        break
                    dst.write(b)
    sha = _sha256_file(args.out)
    size = os.path.getsize(args.out)
    url_name = args.url_name or os.path.basename(args.out)
    entry = {
        "id": args.id,
        "name": args.name,
        "version": args.version,
        "summary": args.summary or "",
        "kind": "official",
        "category": args.category or "general",
        "size": size,
        "sha256": sha,
        "urls": [url_name],
        "entry": args.entry or "",
        "min_app": args.min_app or "1.5.0",
        "depends": [],
        "permissions": [p.strip() for p in (args.permissions or "").split(",") if p.strip()],
        "notes": args.notes or "",
    }
    for d in (args.depends or "").split(","):
        d = d.strip()
        if not d:
            continue
        if ":" in d:
            did, spec = d.split(":", 1)
        else:
            did, spec = d, "*"
        entry["depends"].append({"id": did.strip().lower(), "version": spec.strip() or "*"})
    text = json.dumps(entry, ensure_ascii=False, indent=2)
    if args.entry_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.entry_json)), exist_ok=True)
        with open(args.entry_json, "w", encoding="utf-8") as f:
            f.write(text)
    print(text)
    return 0


def cmd_build_index(args):
    entries = []
    if os.path.isdir(args.entries):
        for fn in sorted(os.listdir(args.entries)):
            if not fn.endswith(".json"):
                continue
            with open(os.path.join(args.entries, fn), "r", encoding="utf-8") as f:
                e = comp._norm_entry(json.load(f))
            if not e or not e.get("version"):
                print("跳过无效条目：%s" % fn)
                continue
            entries.append(e)
    elif os.path.isfile(args.entries):
        # 也允许直接传一个 JSON 数组文件
        with open(args.entries, "r", encoding="utf-8") as f:
            arr = json.load(f)
        for raw in arr if isinstance(arr, list) else []:
            e = comp._norm_entry(raw)
            if e and e.get("version"):
                entries.append(e)
    entries.sort(key=lambda x: x["id"])
    payload = {"schema": comp.SCHEMA_VERSION,
               "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "components": entries}
    key = _read_key(args.key)
    signed = comp.sign_index(payload, key, args.key_id)
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(signed, f, ensure_ascii=False, indent=2)
    if args.payload_out:
        with open(args.payload_out, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    ok, res = comp.verify_index(signed, {args.key_id: comp.OFFICIAL_PUBLIC_KEYS.get(args.key_id, "")})
    print("已写入签名索引：%s（%d 个组件，验签：%s）" % (args.out, len(entries), "通过" if ok else res))
    return 0 if ok else 1


def cmd_verify_index(args):
    with open(args.index, "r", encoding="utf-8") as f:
        doc = json.load(f)
    keys = None
    if args.pubkey:
        keys = {doc.get("key_id") or "official-1": args.pubkey}
    ok, res = comp.verify_index(doc, keys)
    if ok:
        print("验签通过：%d 个组件，generated_at=%s" % (len(res["components"]), res.get("generated_at")))
        return 0
    print("验签失败：%s" % res)
    return 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="DeepBuddy 组件仓库维护工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("keygen")
    p.add_argument("--out", required=True)
    p.add_argument("--key-id", default=comp.OFFICIAL_KEY_ID)
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_keygen)

    p = sub.add_parser("pack")
    p.add_argument("--src", required=True)
    p.add_argument("--id", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--url-name", default="")
    p.add_argument("--entry", default="")
    p.add_argument("--summary", default="")
    p.add_argument("--category", default="general")
    p.add_argument("--permissions", default="")
    p.add_argument("--min-app", default="1.5.0")
    p.add_argument("--depends", default="")
    p.add_argument("--notes", default="")
    p.add_argument("--entry-json", default="")
    p.set_defaults(fn=cmd_pack)

    p = sub.add_parser("build-index")
    p.add_argument("--entries", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--key-id", default=comp.OFFICIAL_KEY_ID)
    p.add_argument("--out", required=True)
    p.add_argument("--payload-out", default="")
    p.set_defaults(fn=cmd_build_index)

    p = sub.add_parser("verify-index")
    p.add_argument("--index", required=True)
    p.add_argument("--pubkey", default="")
    p.set_defaults(fn=cmd_verify_index)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())