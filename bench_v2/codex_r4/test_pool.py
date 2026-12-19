from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from test_delivery150 import db, unittest, patch
import httpx,threading
class Pool(unittest.TestCase):
    def test_transport(self):
        url="https://ark.test.volces.com/v1/chat/completions"
        calls=[]
        def handler(req):
            calls.append(req)
            return httpx.Response(200,stream=httpx.ByteStream(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'))
        with patch.object(db,"_ark_pool",httpx.MockTransport(handler)):
            self.assertIs(db._ark_stream("https://elsewhere.invalid",None),db._LOCAL)
            for i in range(2):
                out=db._stream_chat(url,{},db._ark_stream(url,None),30,None,"openai",headers={"Authorization":str(i)})
                self.assertEqual(out[0],"ok")
            self.assertEqual([x.headers["authorization"] for x in calls],["0","1"])
            cancel=threading.Event();cancel.set()
            with self.assertRaises(db.TaskCancelled):
                db._stream_chat(url,{},db._ark_stream(url,cancel),30,cancel,"openai")
            self.assertEqual(len(calls),2)
if __name__=="__main__":unittest.main()
