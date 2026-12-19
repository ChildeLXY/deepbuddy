import sys, os, tempfile, threading, time, unittest, json
from pathlib import Path
from unittest.mock import patch
import swarm as s
stdout,stderr=sys.stdout,sys.stderr
import deepbuddy as db
sys.stdout,sys.stderr=stdout,stderr

def ok(*a,**kw):
    return {"content":"完成"}

def role(n,deps=(),**kw):
    return dict(name=n,focus=n,depends_on=list(deps),**kw)

def run(roles,chat=ok,**kw):
    return s.run("测试",roles,"",chat,"MAIN",merge=False,**kw)[0]

class Graph(unittest.TestCase):
    def test_ready(self):
        ready=threading.Event()
        def chat(m,*a,**k):
            if "角色：B\n" in m[1]["content"]:
                return {"content":"并行" if ready.wait(2) else "阻塞"}
            if "角色：C\n" in m[1]["content"]:
                ready.set()
            return ok()
        items=run([role("A"),role("B"),role("C",["A"])],chat)
        self.assertEqual(items[1]["text"],"并行")

    def test_failure(self):
        def chat(m,*a,**k):
            if "角色：A\n" in m[1]["content"]: raise ValueError("失败")
            return ok()
        items=run([role("A"),role("B",["A"]),role("C",["B"]),role("D")],chat)
        self.assertEqual([i["status"] for i in items],["failed","blocked","blocked","success"])

    def test_bad_graph(self):
        items=run([role("A",["B"]),role("B",["A"]),role("C",["X"])])
        self.assertEqual([i["status"] for i in items],["blocked"]*3)

    def test_cap(self):
        order=[]
        items=run([role(str(i),priority=8 if i==7 else 1) for i in range(16)],max_workers=1,
                  event_fn=lambda e: order.append(e["id"]) if e["kind"]=="swarm_agent_start" else None)
        self.assertEqual(len(items),16)
        self.assertEqual(order[0],"a8")
        with self.assertRaises(ValueError):run([role(str(i)) for i in range(17)])

    def test_handoff(self):
        def chat(msgs,*a,**kw):
            p=msgs[1]["content"]
            return {"content":"事实739" if "角色：A\n" in p else str("事实739" in p)}
        items=run([role("A"),role("B"),role("C",["A"])],chat,max_workers=1)
        self.assertEqual([x["text"] for x in items][1:],["True","True"])

    def test_tiers(self):
        items=run([role("A"),role("架构审查"),role("B",tier="main")],worker_model="FAST")
        self.assertEqual([x["model"] for x in items],["FAST","MAIN","MAIN"])

    def test_repair(self):
        audits=[]
        def chat(m,*a,**kw):
            if "质量审计 Agent" in m[0]["content"]:
                audits.append(1)
                return {"content":"结论：不通过\n返工：a1\n证据不完整" if len(audits)==1 else "结论：通过"}
            return ok()
        items=run([role("A"),role("B",["A"]),role("C")],chat,verify=True)
        self.assertEqual([i["attempt"] for i in items],[2,2,1])
        self.assertTrue(items[0]["audit_ok"])
        self.assertEqual(len(audits),2)

    def test_repair_bound(self):
        items=run([role("A")],lambda *a,**k:{"content":"结论：不通过\n返工：a1"},verify=True)
        self.assertEqual(items[0]["attempt"],3)
        self.assertFalse(items[0]["audit_ok"])

    def test_stop(self):
        ctl=s.Control()
        def event(e):
            if e["kind"]=="swarm_agent_start" and e["id"]=="a1":ctl.command("a1","stop")
        items=run([role("A"),role("B")],control=ctl,event_fn=event)
        self.assertEqual([i["status"] for i in items],["cancelled","success"])
        self.assertFalse(ctl.command("a1","retry"))

    def test_manual(self):
        ctl=s.Control()
        def event(e):
            if e["kind"]=="swarm_agent_done" and e["attempt"]==1:ctl.command("a1","retry")
        calls=iter(["","成功"])
        items=run([role("A")],lambda *a,**k:{"content":next(calls)},control=ctl,event_fn=event)
        self.assertEqual(items[0]["attempt"],2)
        self.assertTrue(items[0]["ok"])

    def test_cancel(self):
        stop=threading.Event()
        def chat(*a,**k):
            stop.set()
            return ok()
        items=run([role("A"),role("B")],chat,cancel=stop,max_workers=1)
        self.assertFalse(any(x["ok"] for x in items))

    def test_timeout(self):
        items=run([role("A")],lambda *a,**k: time.sleep(.03) or ok(),timeout=.01)
        self.assertEqual(items[0]["status"],"timeout")

class Files(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        old=db.WORK_DIR
        self.addCleanup(setattr,db,"WORK_DIR",old)
        db.WORK_DIR=tmp.name
        self.owners={}
    def tx(self,r="a1"):
        x=db._WorkerFiles(None,r,set(),threading.Event(),self.owners,db._swarm_tool)
        self.addCleanup(x.close)
        return x
    def write(self,t,text="abc"):
        msg=t.call("write_file",{"path":"a.txt","content":text})
        self.assertIn("已写入",msg)
    def test_staging(self):
        t=self.tx()
        self.write(t)
        self.assertFalse((self.root/"a.txt").exists())
        self.assertIn("abc",t.call("read_file",{"path":"a.txt"}))
        t.commit()
        self.assertEqual((self.root/"a.txt").read_text(),"abc")
    def test_patch_conflict(self):
        t=self.tx()
        self.write(t)
        u=self.tx("a2")
        msg=u.call("apply_patch",{"patch":"*** Begin Patch\n*** Add File: a.txt\n+xyz\n*** End Patch"})
        self.assertIn("Success",msg)
        t.commit()
        with self.assertRaises(RuntimeError):u.commit()
        self.assertEqual((self.root/"a.txt").read_text(),"abc")
    def test_external(self):
        t=self.tx()
        self.write(t)
        (self.root/"a.txt").write_text("external")
        with self.assertRaises(RuntimeError):t.commit()
        self.assertEqual((self.root/"a.txt").read_text(),"external")
    def test_rollback(self):
        t=self.tx()
        self.write(t)
        t.call("write_file",{"path":"b.txt","content":"b"})
        replace=os.replace
        def fail(a,b):
            if b.endswith("b.txt"):raise OSError("mock")
            replace(a,b)
        with patch.object(os,"replace",fail),self.assertRaises(OSError):t.commit()
        self.assertFalse((self.root/"a.txt").exists())
    def test_stopped(self):
        t=self.tx()
        self.write(t)
        t.signal.set()
        with self.assertRaises(RuntimeError):t.commit()
        self.assertFalse((self.root/"a.txt").exists())
    def test_claim(self):
        t=self.tx()
        self.write(t)
        i=dict(ok=True,mode="work",text="已生成 a.txt 和 b.txt")
        t.complete(i)
        self.assertFalse(i["ok"])
    def test_integration(self):
        def chat(m,model,token,timeout,tools=None):
            if "质量审计 Agent" in m[0]["content"]:return {"content":"结论：通过"}
            db._record_usage(dict(prompt_tokens=80,completion_tokens=20,prompt_tokens_details={"cached_tokens":40}))
            if not any(x["role"]=="tool" for x in m):
                return {"tool_calls":[dict(id="f",type="function",function=dict(name="write_file",arguments=json.dumps(dict(path="a.txt",content="hello"))))]}
            return {"content":"已生成 a.txt"}
        items=run([role("A")],chat,transaction=lambda *a:self.tx(),tool_fn=db._swarm_tool,schema=[{}],verify=True)
        self.assertTrue(items[0]["ok"],items)
        self.assertEqual(items[0]["usage"]["input"],160)
        self.assertEqual(items[0]["usage"]["cached"],80)
        self.assertEqual((self.root/"a.txt").read_text(),"hello")
if __name__=="__main__":unittest.main(verbosity=2)
