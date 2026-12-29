"""接 TikLive 真的調度程式跑一次（不進 CI；改 dispatch.py、boss.py 以後自己跑，約 5 分鐘）.
先 git clone https://github.com/tpc20001/TikLive，再跑：python tools/realsched.py <TikLive 資料夾>
會印：中央收下來的樣子、先停、放行、強制繼續有沒有照做。有裝 playwright 就另外存一張調度卡片的圖和手機佇列頁的圖."""
import os,sys,time,tempfile,json,types,threading,http.server,importlib.util
if len(sys.argv)<2: sys.exit(__doc__)
TL=os.path.abspath(sys.argv[1])
os.environ.update(QT_QPA_PLATFORM="offscreen",LOCALAPPDATA=tempfile.mkdtemp(),FUSIONSTITCH_PACKAGE=tempfile.mkdtemp())
sys.path.insert(0,os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),"app"))
from PySide6.QtWidgets import QApplication
qa=QApplication([])
import app as A, core, jobs, history, media, boss, webpc, batches
core.set_cfg("out_folder",os.path.join(tempfile.gettempdir(),"fs_out"))
now=time.time()
media.timeline_nowait=lambda f: types.SimpleNamespace(duration=4320.0,fps=30.0)
history.source_bytes=lambda c: int(25.3e9)
history._cache=[{"time":now-3600*i,"duration":2300,"wall":1000+90*i,"speed":1,"fps":60,"frames":9000,"ow":5376,"step":1,"prep2":60,"fin":80,"throttled":False} for i in range(5,0,-1)]
jobs.JobQueue.ensure_worker=lambda self,*a,**k:None
win=A.MainWindow(); qa._fs_window=win; win.resize(1500,820); win.show()
q=A.job_queue()
for i in range(1,8):
    j=jobs.Job(i,{"kind":"video","num":f"{6100+i}","front":[f"/x/GPFR{6100+i}.MP4"],"fps":30},{"output":f"/tmp/out/20261220_{i}.mp4","width":5376}); q.jobs.append(j)
r=q.jobs[0]; r.status="running"; r.progress=.42; r.fps=69; r.t_prep0=now-900; r.est=types.SimpleNamespace(t0=now-800,finish=now+1100,eta=lambda:1100.0); r.message="GPU 解碼＋GPU 拼接＋H.265"; r.engine_desc="GPU 解碼＋GPU 拼接"; r.detail="42%"
q.jobs[6].status="error"; q.jobs[6].message="素材解碼失敗"
PACKAGE_ROOT = tempfile.mkdtemp(prefix="fw_")
APP_VERSION = "1.6.25"
def _side_module(n): raise RuntimeError("no " + n)
def _nvml_rows(): return []
class Win:
    def _hlp_role(self): return False
    def pc_role(self): return "main"
    def _hlp_nm(self): return "3060"
sp=importlib.util.spec_from_file_location("tl_sched",os.path.join(TL,"app","sched.py")); T=importlib.util.module_from_spec(sp); sp.loader.exec_module(T)
sp=importlib.util.spec_from_file_location("tl_page",os.path.join(TL,"app","sched_page.py")); PG=importlib.util.module_from_spec(sp); sp.loader.exec_module(PG)
w=Win(); T.cfg(w)["enabled"]=True
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s,*a):0
    def _j(s,o,ct="application/json"):
        b=o if isinstance(o,bytes) else json.dumps(o).encode(); s.send_response(200); s.send_header("Content-Type",ct); s.end_headers(); s.wfile.write(b)
    def do_GET(s): s._j(PG.PAGE.encode(),"text/html; charset=utf-8") if s.path.split("?")[0] in("/","/view") else s._j(dict(T.state(w,True),ok=True) if "state" in s.path else {"ok":True})
    def do_POST(s):
        d=json.loads(s.rfile.read(int(s.headers["Content-Length"]))); r=T.ingest(w,d); s._j(r); H.last=(d,r)
srv=http.server.ThreadingHTTPServer(("127.0.0.1",0),H); threading.Thread(target=srv.serve_forever,daemon=True).start(); U=f"http://127.0.0.1:{srv.server_port}"
import dispatch
for k,v in {"sched_urls":[U],"sched_key":"a"*40,"sched_machine":"3060"}.items(): core.settings()[k]=v
orig=qa._fs_perf; perf=types.SimpleNamespace(VER=orig.VER,hist=orig.hist,gpu_name='',job_info={},shutdown=lambda:None,snapshot=lambda:orig.snapshot(),data={"t":time.time()+9e5,"cpu":61,"ram_pct":48,"disks":{"C:":{"busy":12},"D:":{"busy":37}}},gpu={"gpu":72,"mem_used":4100,"mem_total":12288}); qa._fs_perf=perf
r.beat_t=time.time()
def pump(s,f=None):
    t=time.time()
    while time.time()-t<s:
        qa.processEvents(); time.sleep(.02); r.beat_t=time.time()
        if f and f(): return True
dispatch.D(); pump(1); dispatch.configure(); pump(5); boss._W["q"].clear(); boss._W["q"].append((time.time()-100,boss._W["acc"])); r.progress+=100*2.3/4320; pump(8)
d,rep=H.last
print("回報大小",len(json.dumps(d,ensure_ascii=False).encode()),"bytes；上限 65536")
print("中央回答 stitch",rep["actions"]["stitch"])
A=[a for a in T.state(w,True)["machines"]["3060"]["apps"] if a["app"]=="FusionStitch"][0]
for x in A["actions"]: print(json.dumps({k:x.get(k) for k in("id","state","prog","cur","wk","eta","sp","ab","still","blk")},ensure_ascii=False))
print("sys",T.state(w,True)["machines"]["3060"]["sys"])

def shots():
    """調度 App 的卡片＋我們手機的佇列頁，存成圖."""
    from playwright.sync_api import sync_playwright
    import webpc, webpc_page
    qs=json.dumps(webpc.queue_state(),ensure_ascii=False,default=str); done=[]; O=tempfile.gettempdir()
    class P(http.server.BaseHTTPRequestHandler):
        def log_message(s,*a):0
        def do_GET(s):
            p=s.path.split("?")[0]; b,t=(webpc_page.PAGE,"text/html; charset=utf-8") if p=="/" else (qs if p=="/api/queue" else "{}","application/json")
            s.send_response(200); s.send_header("Content-Type",t); s.end_headers(); s.wfile.write(b.encode())
    v=http.server.ThreadingHTTPServer(("127.0.0.1",0),P); threading.Thread(target=v.serve_forever,daemon=True).start()
    def go():
        try:
            with sync_playwright() as p:
                b=p.chromium.launch(); g=b.new_page(viewport={"width":430,"height":900},device_scale_factor=2); er=[]
                g.goto(U+"/"); g.wait_for_timeout(2500); g.screenshot(path=os.path.join(O,"fs_sched.png"),full_page=True)
                g=b.new_page(viewport={"width":390,"height":760},device_scale_factor=2); g.on("pageerror",lambda e:er.append(str(e)))
                g.goto(f"http://127.0.0.1:{v.server_port}/#queue"); g.wait_for_timeout(2500); g.screenshot(path=os.path.join(O,"fs_phone.png"))
                print("手機頁：寬",g.evaluate("document.documentElement.scrollWidth"),"（超過 390 就是爆出去）錯誤",er[:3]); b.close()
        except Exception as e: print("截圖沒做成",type(e).__name__,str(e)[:200])
        done.append(1)
    threading.Thread(target=go,daemon=True).start(); pump(60,lambda:bool(done)); print("圖在",O,"的 fs_sched.png、fs_phone.png")
try: shots()
except ImportError: print("沒有 playwright：不截圖")
fn=[n for n in dir(T) if callable(getattr(T,n)) and "holds" in (__import__("inspect").getsource(getattr(T,n)) if __import__("inspect").isfunction(getattr(T,n)) else "") and "rels" in __import__("inspect").getsource(getattr(T,n)) and "tiers" in __import__("inspect").getsource(getattr(T,n))]
print("設定函式",fn); SET=getattr(T,fn[0])
K="FusionStitch/stitch@3060"; f=lambda: H.last[1]["actions"]["stitch"]
core.settings()["schedule"]={"on":True,"start":time.strftime("%H:%M",time.localtime(time.time()+7200)),"end":time.strftime("%H:%M",time.localtime(time.time()+10800))}
print("先停",SET(w,{"holds":{K:True}}).get("ok")); pump(8,lambda:dispatch.hold()); print("  停住了",dispatch.hold(),dispatch.why())
SET(w,{"holds":{K:"go"}}); t0=time.time(); seen=[]
while time.time()-t0<78:
    pump(1); seen.append((round(time.time()-t0),bool(dispatch.forced()),dispatch.force_on(),jobs.in_schedule()))
on=[x for x in seen if x[1]]
print("放行：force 帶了約",on[0][0],"到",on[-1][0],"秒｜被當成強制過嗎",any(x[2] for x in seen),"｜轉檔時段有被跳過嗎",any(x[3] for x in seen))
SET(w,{"holds":{K:False}}); t0=time.time(); pump(90,lambda:dispatch.force_on()); print("強制繼續：",round(time.time()-t0),"秒後認出來",dispatch.force_on(),"｜不管轉檔時段",jobs.in_schedule())
SET(w,{"holds":{K:"go"}}); pump(75,lambda:not dispatch.forced()); print("再按放行：回到照時段",not jobs.in_schedule())
os._exit(0)
