# -*- coding: utf-8 -*-
"""
model_providers 单元测试
========================
直接运行：python test_model_providers.py
用 mock transport 验证两种协议、重试/限流、故障转移、计量，不发真实网络。
"""

import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

from model_providers import (ModelProvider, ProviderRouter, UsageMeter,
                             ProviderError, RateLimitError)

_passed = 0
_failed = 0


def check(cond, label):
    global _passed, _failed
    if cond:
        _passed += 1
    else:
        _failed += 1
        print("  [FAIL]", label)


def make_transport(behavior):
    """behavior：结果 dict 或异常，按调用顺序返回。"""
    calls = []

    def transport(url, payload, headers, timeout=300):
        calls.append({"url": url, "payload": payload, "headers": headers})
        b = behavior[min(len(calls) - 1, len(behavior) - 1)]
        if isinstance(b, Exception):
            raise b
        return b

    return transport, calls


KW = dict(messages=[{"role": "user", "content": "hi"}], model="m1",
          max_tokens=100, temperature=0.2, json_mode=False)


# ============================================================ Provider
def test_provider_ollama():
    p = ModelProvider("local", "http://localhost:11434", "ollama")
    t, calls = make_transport([{"message": {"content": "回答", "thinking": "想"}}])
    r = p.chat(transport=t, **KW)
    check(calls[0]["url"].endswith("/api/chat"), "ollama 端点")
    check("options" in calls[0]["payload"], "ollama payload 结构")
    check(r["content"] == "回答" and r["thinking"] == "想", "ollama 解析")


def test_provider_openai():
    p = ModelProvider("cloud", "https://x.cn", "openai", api_key="sk-123")
    t, calls = make_transport([{"choices": [{"message": {
        "content": "云答", "reasoning_content": "推理"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 20}}])
    r = p.chat(transport=t, **KW)
    check(calls[0]["url"].endswith("/v1/chat/completions"), "openai 端点")
    check(calls[0]["headers"]["Authorization"] == "Bearer sk-123", "openai 鉴权头")
    check(r["content"] == "云答" and r["thinking"] == "推理", "openai 解析")
    check(r["usage"]["completion_tokens"] == 20, "usage 透传")


# ============================================================ 重试 / 限流
def test_retry_on_rate_limit():
    meter = UsageMeter()
    router = ProviderRouter(meter, max_retries=3, base_delay=0.01)
    router.add(ModelProvider("p", "http://localhost:11434", "ollama"))
    t, calls = make_transport([
        RateLimitError("429"), RateLimitError("429"),
        {"message": {"content": "成功"}}])
    r = router.chat(transport=t, **KW)
    check(r["content"] == "成功", "限流后重试成功")
    check(len(calls) == 3, "实际发起 3 次请求")
    check(meter.snapshot()["retries"] == 2, "计量记录 2 次重试")


def test_failover():
    router = ProviderRouter(base_delay=0.01)
    router.add(ModelProvider("bad", "http://a:1", "ollama"))
    router.add(ModelProvider("good", "http://b:2", "ollama"))
    t, calls = make_transport([
        ProviderError("500"),
        {"message": {"content": "备用成功"}}])
    r = router.chat(transport=t, **KW)
    check(r["content"] == "备用成功", "首个 provider 失败后故障转移")
    check(calls[0]["url"].startswith("http://a:1") and
          calls[1]["url"].startswith("http://b:2"), "按顺序尝试不同 provider")


def test_all_fail_and_empty():
    router = ProviderRouter(base_delay=0.01)
    router.add(ModelProvider("p", "http://a:1", "ollama"))
    t, _ = make_transport([ProviderError("400")])
    try:
        router.chat(transport=t, **KW)
        check(False, "全部失败应报错")
    except ProviderError:
        check(True, "全部失败报错")

    empty = ProviderRouter()
    try:
        empty.chat(transport=t, **KW)
        check(False, "空 router 应报错")
    except ProviderError:
        check(True, "无 provider 报错")


def test_meter():
    m = UsageMeter()
    m.record({"prompt_tokens": 5, "completion_tokens": 7})
    m.record(error=True)
    s = m.snapshot()
    check(s["calls"] == 2 and s["errors"] == 1, "计量调用/错误")
    check(s["prompt_tokens"] == 5 and s["completion_tokens"] == 7, "计量 token")


if __name__ == "__main__":
    test_provider_ollama()
    test_provider_openai()
    test_retry_on_rate_limit()
    test_failover()
    test_all_fail_and_empty()
    test_meter()
    print("\n================================")
    print("Provider 测试：通过 %d，失败 %d" % (_passed, _failed))
    print("================================")
    sys.exit(1 if _failed else 0)
