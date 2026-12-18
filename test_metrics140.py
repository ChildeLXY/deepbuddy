import unittest,io,json
from unittest.mock import patch
import deepbuddy as d

class Metrics(unittest.TestCase):
 def setUp(self):
    d._TL.tid=None
    d._TL.usage_tid=None
    d._reset_usage_stats()
 def record(self,u):
    with patch.object(d.time,'perf_counter',return_value=12):
        d._record_usage(d._response_usage(u),10)
    return d._usage_stats()
 def test_ollama(self):
    row=self.record(dict(eval_count=60,eval_duration=1000000000,prompt_eval_count=100,prompt_cache_count=80))
    self.assertEqual((row['request_tps'],row['decode_tps'],row['cache_hit_pct']),(30,60,80))
 def test_missing(self):
    self.assertFalse(self.record(dict(usage=dict(prompt_tokens=200)))['cache_known'])
    r=self.record(dict(usage=dict(prompt_tokens=100,cached_tokens=80)))
    self.assertEqual((r['cache_hit_pct'],r['cache_observed'],r['prompt_tokens']),(80,100,300))
    self.assertTrue(self.record(dict(usage=dict(prompt_tokens=100,cached_tokens=0)))['cache_known'])
    self.assertEqual(d._usage_stats()['cache_hit_pct'],40)
 def test_llama(self):
    r=self.record(dict(timings=dict(prompt_n=40,cache_n=60,predicted_n=30,predicted_ms=500)))
    self.assertEqual((r['prompt_tokens'],r['cache_hit_pct'],r['decode_tps']),(100,60,60))
 def test_duplicate(self):
    r=self.record(dict(usage=dict(prompt_tokens=50,completion_tokens=8),timings=dict(prompt_n=30,cache_n=20,predicted_n=8,predicted_ms=400)))
    self.assertEqual((r['prompt_tokens'],r['completion_tokens'],r['decode_tps'],r['cache_hit_pct']),(50,8,20,40))
 def test_bad(self):
    for bad in (None,True,-1,1234,"N/A"):
        self.assertFalse(self.record(dict(usage=dict(prompt_tokens=23,cached_tokens=bad)))['cache_known'])
 def test_metadata(self):
    for obj,n in [({'context_length':'128K'},131072),({'config':{'max_position_embeddings':'524,288'}},524288),({'modelinfo':{'general.context_length':65536}},65536),({'max_tokens':32768},0)]:
        self.assertEqual(d._ctx_number_from_obj(obj),n)
 def test_actual(self):
    t='mock-metrics'
    d.TASKS[t]=dict(model='x#cloud',done=False)
    d._TL.tid=t
    try:
        with patch.object(d.rt_runtime,'update_usage',return_value=None):
            self.record(dict(usage=dict(prompt_tokens=91,completion_tokens=7)))
            d._TL.usage_tid=t
            self.record(dict(usage=dict(prompt_tokens=105)))
            self.assertEqual(d.Api().context_info('x#cloud',False,t)['actual_prompt'],91)
            self.assertEqual(d.Api().context_info('y#cloud',False,t)['actual_prompt'],0)
    finally:
        del d.TASKS[t]
        d._TL.tid=d._TL.usage_tid=None
 def test_stream(self):
    class Opener:
        def open(self,*a,**kw):
            return io.BytesIO(b'data: {"choices":[{"delta":{"content":"A"}}],"usage":{"prompt_tokens":50,"cached_tokens":25}}\n'+
            b'data: {"usage":{"completion_tokens":10}}\ndata: {"usage":{"completion_tokens":10}}\ndata: [DONE]\n')
    d._stream_chat('http://localhost/',{},Opener(),3,None,'openai')
    s=d._usage_stats()
    self.assertEqual((s['cache_hit_pct'],s['calls'],s['completion_tokens']),(50,1,10))
if __name__=='__main__':unittest.main()

