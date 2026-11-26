# -*- coding: utf-8 -*-
"""
模型与上下文测试（UI 弹窗的后端）
=================================
直接运行：python test_model_ctx.py

覆盖：
1. 每个模型的上下文窗口：默认值、config.json 覆盖、ctx_budget 真的跟着变；
2. Ollama 请求带的是这个模型的 num_ctx（不是写死 8192）；
3. 模型面板列出本地 GGUF（排除 mmproj）、llama.cpp 状态、每个模型的上下文；
4. 启动/停止 llama-server 的命令拼装与状态流转（用假进程，不真加载 16GB 模型）；
5. 参数校验：不存在的文件 / 非 gguf / 上下文越界都不启动。
"""
import json
import os
import sys
import tempfile
import types

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
sys.modules["webview"] = types.ModuleType("webview")
_saved_stdout, _saved_stderr = sys.stdout, sys.stderr
import deepbuddy as db  # noqa: E402
sys.stdout, sys.stderr = _saved_stdout, _saved_stderr
import ctx_budget  # noqa: E402

_passed = 0
_failed = 0
FAIL = []


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        FAIL.append(label)
        print("  [FAIL]", label)


def main():
    tmp = tempfile.mkdtemp(prefix="db_ctx_")
    db.WORK_DIR = tmp
    db.CONFIG_PATH = os.path.join(tmp, "config.json")
    db.SESSIONS_DIR = tmp
    with open(db.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({}, f)
    model_dir = os.path.join(tmp, "models")
    os.makedirs(model_dir)
    gguf = os.path.join(model_dir, "demo-model.gguf")
    with open(gguf, "wb") as f:
        f.write(b"GGUF" + b"\0" * 64)
    with open(os.path.join(model_dir, "mmproj.gguf"), "wb") as f:
        f.write(b"GGUF" + b"\0" * 8)
    with open(db.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({"model_dirs": [model_dir]}, f, ensure_ascii=False)

    print("A. 默认窗口 + 配置覆盖 + ctx_budget")
    check(db._ctx_for_model("qwen2.5:7b") == 8192, "Ollama 默认 8192")
    check(db._ctx_for_model("D:\\x\\a.gguf#cpp") == 32768, "llama.cpp 默认 32768")
    check(db._ctx_for_model("glm-4#cloud") == 131072, "云端默认 131072")
    db._save_cfg({"model_contexts": {"qwen2.5:7b": 20480,
                                     "D:\\x\\a.gguf#cpp": 49152}})
    check(db._ctx_for_model("qwen2.5:7b") == 20480, "config 覆盖 Ollama 窗口")
    check(db._ctx_for_model("D:\\x\\a.gguf#cpp") == 49152, "config 覆盖 cpp 窗口")
    db._apply_model_ctx("qwen2.5:7b")
    check(ctx_budget.window_of("qwen2.5:7b") == 20480, "ctx_budget 窗口跟着变")
    check(ctx_budget.ctx_budget("qwen2.5:7b") == int(20480 * 0.78),
          "裁剪预算按新窗口算")

    print("B. Ollama 请求带的是模型自己的 num_ctx")
    captured = {}
    real = db.ollama_chat
    db.ollama_chat = lambda messages, **kw: (captured.update(kw) or
                                             {"content": "ok", "thinking": "",
                                              "tool_calls": []})
    try:
        db.chat([{"role": "user", "content": "hi"}], model="qwen2.5:7b")
        check(captured.get("num_ctx") == 20480, "chat() 用 config 里的 20480")
        db.chat([{"role": "user", "content": "hi"}], model="qwen2.5:7b",
                num_ctx=4096)
        check(captured.get("num_ctx") == 4096, "显式传 num_ctx 仍然优先")
    finally:
        db.ollama_chat = real

    print("C. 模型面板")
    real_status = db._llama_status
    real_ollama = db.ollama_models
    real_cloud = db.cloud_models
    db._llama_status = lambda: {"running": False, "endpoint": db.LLAMA_CPP,
                                "model": "", "n_ctx": 0, "owned": False,
                                "exe": "x", "log": "y"}
    db.ollama_models = lambda: ["qwen2.5:7b"]
    db.cloud_models = lambda: []
    try:
        api = db.Api()
        p = api.model_panel()
        names = [g["name"] for g in p["ggufs"]]
        check(names == ["demo-model.gguf"], "GGUF 列表排除 mmproj")
        check([x["name"] for x in p["mmprojs"]] == ["mmproj.gguf"],
              "面板单独列出视觉投影 mmproj")
        check(p["ggufs"][0]["ctx"] == 32768, "GGUF 行带默认上下文")
        check(p["ggufs"][0]["active"] is False, "未运行时没有 active")
        check(any(m["id"] == "qwen2.5:7b" and m["ctx"] == 20480 for m in p["models"]),
              "面板里能看到每个模型的上下文")
        check(p["presets"] == db.CTX_PRESETS, "上下文预设齐全")
        check(p["ctx_limits"] == {"min": 512, "native": 262144,
                                  "max": 1010000}, "面板给出 256k 原生 / 1M 实验边界")
        check("hardware" in p and "ctx_estimate" in p,
              "面板带显卡矩阵与 KV 估算")
        check(p["exe_candidates"] or p["exe"], "面板给出 llama-server 路径候选")
        ci = api.context_info("qwen2.5:7b")
        check(ci.get("ok") is True and ci.get("window") == 20480,
              "上下文圈基线读的是该模型窗口")
        check(ci.get("budget") == int(20480 * 0.78), "基线预算按窗口算")
    finally:
        db._llama_status = real_status
        db.ollama_models = real_ollama
        db.cloud_models = real_cloud

    print("D. 保存上下文（运行中的 cpp 模型提示重启）")
    db._llama_status = lambda: {"running": True, "owned": True,
                                "model": gguf, "n_ctx": 32768}
    try:
        r = api.set_model_ctx(gguf + "#cpp", 16384)
        check(r.get("ok") is True and r.get("need_restart") is True,
              "改正在跑的 cpp 模型会提示重启")
        check(db._ctx_for_model(gguf + "#cpp") == 16384, "保存后读回来是新值")
        r = api.set_model_ctx("qwen2.5:7b", 4096)
        check(r.get("ok") is True and r.get("need_restart") is False,
              "Ollama 模型不需要重启")
        check(api.set_model_ctx("m", 100).get("ok") is False, "上下文太小被拒")
        check(api.set_model_ctx("", 8192).get("ok") is False, "缺模型名被拒")
        r = api.set_model_ctx(gguf + "#cpp", 262144)
        check(r.get("ok") is True and r.get("n_ctx") == 262144,
              "256k 原生上限可以保存")
        r = api.set_model_ctx(gguf + "#cpp", 1010000)
        check(r.get("ok") is True and r.get("n_ctx") == 1010000,
              "1M 实验值可以保存")
        check("KV" in str(r.get("warning") or ""), "1M 保存时带显存/KV 警告")
    finally:
        db._llama_status = real_status

    print("E. 启动/停止 llama-server（假进程，不真加载模型）")
    real_popen = db.subprocess.Popen
    real_status2 = db._llama_status
    started = {}

    class FakeProc(object):
        pid = 4321
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = 0

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.returncode = -9

    fake = FakeProc()

    def fake_popen(cmd, **kw):
        started["cmd"] = list(cmd)
        started["kw"] = kw
        return fake

    seq = {"n": 0}

    def fake_status():
        seq["n"] += 1
        if seq["n"] <= 1:
            return {"running": False, "owned": False, "model": "", "n_ctx": 0}
        return {"running": True, "owned": True, "model": gguf, "n_ctx": 24576}

    db.subprocess.Popen = fake_popen
    db._llama_status = fake_status
    try:
        proj = os.path.join(model_dir, "mmproj.gguf")
        r = db.start_llama(gguf, n_ctx=24576, exe=sys.executable, mmproj=proj)
        check(r.get("ok") is True, "启动返回 ok")
        cmd = started.get("cmd") or []
        check("-m" in cmd and gguf in cmd, "命令里有 -m 和模型路径")
        check("--mmproj" in cmd and proj in cmd, "视觉投影通过 --mmproj 传入")
        check("-c" in cmd and "24576" in cmd, "命令里带上要设置的上下文")
        check("--jinja" in cmd, "默认带 --jinja（原生工具调用需要）")
        check("8080" in cmd, "端口固定 8080，和 chat 路由一致")
        cfg = db._load_cfg()
        check((cfg.get("llama_cpp") or {}).get("last_ctx") == 24576,
              "上次用的上下文写进 config")
        check((cfg.get("model_contexts") or {}).get(gguf + "#cpp") == 24576,
              "启动时把上下文登记到该模型")
        db._llama_status = lambda: {"running": False, "owned": False,
                                    "model": "", "n_ctx": 0}
        r = db.stop_llama()
        check(r.get("ok") is True, "停止返回 ok")
        check(db._LLAMA_PROC is None, "停止后不留下进程句柄")
    finally:
        db.subprocess.Popen = real_popen
        db._llama_status = real_status2

    print("F. 参数校验")
    check(db.start_llama(os.path.join(tmp, "nope.gguf")).get("ok") is False,
          "不存在的模型不启动")
    check(db.start_llama(db.CONFIG_PATH).get("ok") is False, "非 gguf 不启动")
    check(db.start_llama(gguf, mmproj=os.path.join(tmp, "no-mmproj.gguf")).get("ok") is False,
          "视觉投影不存在时不启动")
    check(db.start_llama(gguf, n_ctx=100).get("ok") is False, "上下文太小不启动")
    check(db.start_llama(gguf, n_ctx=1010001).get("ok") is False, "上下文太大不启动")
    check(db._ctx_estimate(65536, ["--cache-type-k", "q8_0"])["kv_mb"] == 672,
          "q8 64k KV 估算基准")
    db._llama_status = lambda: {"running": True, "owned": False, "model": "x",
                                "n_ctx": 8192}
    try:
        r = db.start_llama(gguf, n_ctx=8192)
        check(r.get("ok") is False and "8080" in str(r.get("error")),
              "端口被外部进程占用时明确拒绝")
    finally:
        db._llama_status = real_status2

    print("\nG. 1M 实验边界与显卡矩阵")
    qwen = os.path.join(model_dir, "Qwen3.6-35B-A3B-demo.gguf")
    with open(qwen, "wb") as f:
        f.write(b"GGUF" + b"\0" * 64)
    real_hw = db._gpu_inventory
    real_status3 = db._llama_status
    real_popen2 = db.subprocess.Popen
    started2 = {}

    class FakeProc2(object):
        pid = 7654
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    state = {"up": False}

    def fake_status2():
        if not state["up"]:
            return {"running": False, "owned": False, "model": "", "n_ctx": 0}
        return {"running": True, "owned": True, "model": qwen, "n_ctx": 1010000}

    def fake_popen2(cmd, **kw):
        started2["cmd"] = list(cmd)
        state["up"] = True
        return FakeProc2()

    try:
        db._llama_status = fake_status2
        db._gpu_inventory = lambda: {
            "available": True, "count": 1,
            "gpus": [{"index": 0, "name": "8G", "total_mb": 8188,
                      "free_mb": 3000}],
            "total_mb": 8188, "free_mb": 3000, "names": ["8G"]}
        r = db.start_llama(qwen, n_ctx=1010000, exe=sys.executable,
                           mmproj=proj)
        check(r.get("ok") is False and "显存" in str(r.get("error")),
              "8GB 显卡上 1M 被显存检查拒绝")

        db._gpu_inventory = lambda: {
            "available": True, "count": 2,
            "gpus": [{"index": 0, "name": "A", "total_mb": 24576, "free_mb": 15000},
                     {"index": 1, "name": "B", "total_mb": 24576, "free_mb": 15000}],
            "total_mb": 49152, "free_mb": 30000, "names": ["A", "B"]}
        db.subprocess.Popen = fake_popen2
        state["up"] = False
        r = db.start_llama(qwen, n_ctx=1010000, exe=sys.executable,
                           mmproj=proj)
        check(r.get("ok") is True, "双卡 30GB 空闲时 1M 可以启动")
        cmd = started2.get("cmd") or []
        check("-c" in cmd and "1010000" in cmd, "1M 上下文写进 -c")
        check("--rope-scaling" in cmd and "yarn" in cmd, "自动补 YaRN")
        check("--rope-scale" in cmd and "4" in cmd, "YaRN 倍数 4x")
        check("--yarn-orig-ctx" in cmd and "262144" in cmd,
              "YaRN 原始窗口 262144")
        check("KV" in str(r.get("warning") or ""), "1M 启动带 KV/显存提示")
        db._LLAMA_PROC = None
    finally:
        db._gpu_inventory = real_hw
        db._llama_status = real_status3
        db.subprocess.Popen = real_popen2

    print("\n================================")
    print("模型与上下文测试：通过 %d，失败 %d" % (_passed, _failed))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
    print("================================")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
