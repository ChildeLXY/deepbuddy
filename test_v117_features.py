# -*- coding: utf-8 -*-
"""v1.17/v1.2.0 增量回归：云端/本地上下文实时探测 + 思考强度档位。"""
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import types

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.modules.setdefault("webview", types.ModuleType("webview"))
_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr

passed, failed = [], []


def check(cond, label, extra=""):
    (passed if cond else failed).append(label)
    print(("PASS " if cond else "FAIL ") + label + (
        " " + str(extra) if extra and not cond else ""))


class FakeServer(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.endswith("/models"):
            body = json.dumps({"data": [
                {"id": "gpt-astra", "context_length": 256000, "max_output_tokens": 32000},
                {"id": "deepseek-v4.1-flash", "max_context_length": 1000000},
                {"id": "plain-model"},
            ]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(n)
        body = json.dumps({"model_info": {
            "qwen3.context_length": 262144,
            "general.architecture": "qwen3",
        }}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    tmp = tempfile.mkdtemp(prefix="db_feat_")
    db.WORK_DIR = tmp
    db.CONFIG_PATH = os.path.join(tmp, "config.json")
    db.SESSIONS_DIR = tmp
    with open(db.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({}, f)

    srv = socketserver.TCPServer(("127.0.0.1", 0), FakeServer)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    api = db.Api()
    p = api.api_provider_save({
        "name": "FakeAPI", "base_url": "http://127.0.0.1:%d" % port,
        "api_key": "k", "models": "gpt-astra,plain-model", "reasoning": "",
    })
    pid = p["id"]
    mid = "gpt-astra" + db.API_SUFFIX + pid

    r = db._probe_model_context(mid, force=True)
    check(r["detected"] and r["detected_window"] == 256000,
          "API /models 实时识别 context_length", r)
    check("云端 API /models" in r["source"], "API 来源标注", r["source"])
    check(256000 in r["options"], "检测到的上限进入可选项", r["options"])
    check(r["window"] == 65536 and not r["manual"],
          "未保存时默认窗口不被偷偷改动", r)

    mid2 = "plain-model" + db.API_SUFFIX + pid
    r2 = db._probe_model_context(mid2, force=True)
    check((not r2["detected"]) and r2["window"] == 65536,
          "端点没给上限时回退默认", r2)

    old_ollama = db.OLLAMA
    db.OLLAMA = "http://127.0.0.1:%d" % port
    r3 = db._probe_model_context("qwen3:8b", force=True)
    check(r3["detected"] and r3["detected_window"] == 262144
          and "Ollama" in r3["source"], "Ollama /api/show 识别原生上下文", r3)
    db.OLLAMA = old_ollama

    old_cloud = db._cloud_models
    db._cloud_models = lambda: [{"id": "glm-5", "ctx": 200000, "vision": False, "thinking": True}]
    r4 = db._probe_model_context("glm-5#cloud", force=True)
    check(r4["detected"] and r4["detected_window"] == 200000,
          "云端清单元数据识别", r4)
    db._cloud_models = old_cloud

    old_status = db._llama_status
    db._llama_status = lambda: {"running": True, "owned": True,
                                "model": r"D:\models\demo.gguf", "n_ctx": 49152}
    r5 = db._probe_model_context(r"D:\models\demo.gguf#cpp", force=True)
    check(r5["detected"] and r5["detected_window"] == 49152
          and "llama.cpp" in r5["source"], "llama.cpp 运行中 n_ctx 探测", r5)
    db._llama_status = old_status

    ci = api.context_info(mid, True)
    check(ci.get("probe", {}).get("detected_window") == 256000,
          "context_info detect=True 带 probe", ci.get("probe"))
    ci2 = api.context_info(mid)
    check(ci2.get("window") == 65536 and "probe" in ci2,
          "context_info 默认读缓存不改窗口", ci2)
    sv = api.set_model_ctx(mid, 131072)
    check(sv.get("ok") and db._ctx_for_model(mid) == 131072, "保存上下文生效", sv)
    rp = db._probe_model_context(mid, force=True)
    check(rp["window"] == 131072 and rp["manual"], "保存后 probe 显示手动态", rp)

    rp0 = api.reasoning_pref()
    check(rp0["ok"] and rp0["auto"] and rp0["effective"] == "max", "思考默认自动", rp0)
    for lv in ("disabled", "low", "high", "max"):
        rs = api.set_reasoning_pref(lv)
        check(rs.get("ok") and db._reasoning_get() == lv, "保存思考档位 " + lv, rs)
    rr = api.set_reasoning_pref("")
    check(rr.get("ok") and db._reasoning_get() == "", "恢复自动思考", rr)
    check(api.set_reasoning_pref("ultra").get("ok") is False, "非法思考档位被拒")

    pl = db._api_payload([{"role": "user", "content": "hi"}],
                         "deepseek-flash" + db.API_SUFFIX + pid, pid, reasoning="low")
    check(pl.get("reasoning_effort") == "low", "DeepSeek 显式 low", pl)
    pl = db._api_payload([{"role": "user", "content": "hi"}],
                         "deepseek-flash" + db.API_SUFFIX + pid, pid, reasoning="disabled")
    check(pl.get("thinking") == {"type": "disabled"} and "reasoning_effort" not in pl,
          "DeepSeek 显式关闭", pl)
    pl = db._api_payload([{"role": "user", "content": "hi"}],
                         "gpt-astra" + db.API_SUFFIX + pid, pid, reasoning="low")
    check(pl.get("reasoning_effort") == "low", "通用云端 API 显式 low", pl)
    pl = db._api_payload([{"role": "user", "content": "hi"}],
                         "gpt-astra" + db.API_SUFFIX + pid, pid, reasoning="max")
    check(pl.get("reasoning_effort") == "high", "通用云端 API 极限映射 high", pl)
    pl = db._api_payload([{"role": "user", "content": "hi"}],
                         "gpt-astra" + db.API_SUFFIX + pid, pid, reasoning=None)
    check("reasoning_effort" not in pl, "通用云端 API 未设置时不乱传", pl)

    capt = {}
    real_ollama = db.ollama_chat
    db.ollama_chat = lambda messages, **kw: (capt.update(kw) or {
        "content": "ok", "thinking": "", "tool_calls": []})
    db.chat([{"role": "user", "content": "x"}], model="qwen3:8b", reasoning="max")
    check(capt.get("think") is True, "Ollama 思考极限→think True", capt)
    db.chat([{"role": "user", "content": "x"}], model="qwen3:8b", reasoning="disabled")
    check(capt.get("think") is False, "Ollama 思考关闭→think False", capt)
    db.ollama_chat = real_ollama

    capt2 = {}
    real_cpp = db._cpp_chat
    db._cpp_chat = lambda messages, model, **kw: (capt2.update(kw) or {
        "content": "ok", "thinking": "", "tool_calls": []})
    db.chat([{"role": "user", "content": "x"}], model="demo.gguf#cpp", reasoning="max")
    check(capt2.get("think") is True, "llama.cpp 思考极限→think True", capt2)
    db._cpp_chat = real_cpp

    db._save_cfg({"reasoning_effort": "low"})
    capt3 = {}
    real_chat = db.chat
    db.chat = lambda messages, **kw: (capt3.update(kw) or {
        "content": "ok", "thinking": "", "tool_calls": []})
    lr = db._LoopRouter("gpt-astra" + db.API_SUFFIX + pid, None)
    lr.chat(messages=[{"role": "user", "content": "x"}], tools=None)
    check(capt3.get("reasoning") == "low", "Agent 主循环传递思考档位", capt3)
    db.chat = real_chat

    # 前端静态检查
    html = open(os.path.join(BASE, "ui.html"), encoding="utf-8").read()
    for needle in ("upd-fx", "uf-orb", "uf-sheen", "thinkStarFlow", "thinkGradFlow", "thinkInf",
                   "think-pill", "think-pop", "thinkRange", "reasoning_pref",
                   "wbCtxProbe", "wbCtxDetect", "cpOpts", "redetectCtx",
                   "chatBg", "bgPop", "BG_PRESETS", "chat_bg", "bg_aurora.jpg"):
        check(needle in html, "界面包含 " + needle)
    check("context_info(sel.value, !!force)" in html, "模型选择浮层实时探测调用")

    srv.shutdown()
    print("====", len(passed), "passed,", len(failed), "failed ====")
    if failed:
        print("FAILED:", failed)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())