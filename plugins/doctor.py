# -*- coding: utf-8 -*-
"""插件自检：健康度 + 可选的真实对话测试。"""

import json
import os
import sys
import urllib.request

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

GATEWAY = "http://127.0.0.1:11436"


def get(path, timeout=5):
    with urllib.request.urlopen(GATEWAY + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def chat(model, text="只回复两个字：成功"):
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": text}],
                       "options": {"num_predict": 64}, "stream": False}).encode("utf-8")
    req = urllib.request.Request(GATEWAY + "/api/chat", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    out = {"health": get("/health")}
    models = [m["name"] for m in get("/api/tags").get("models") or []]
    out["models"] = len(models)
    out["sample"] = models[:10]
    if "--test" in sys.argv:
        tests = {}
        for prefix in ("wb", "db"):
            candidate = next((m for m in models if m.startswith(prefix + "/")), None)
            if not candidate:
                tests[prefix] = "无模型"
                continue
            try:
                r = chat(candidate)
                msg = r.get("message") or {}
                tests[prefix] = {"model": candidate,
                                 "content": (msg.get("content") or "")[:80],
                                 "error": r.get("error") or ""}
            except Exception as e:
                tests[prefix] = "ERR %s" % e
        out["tests"] = tests
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
