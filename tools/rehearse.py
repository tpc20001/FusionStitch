"""演練熱更新（不發佈、不進 CI；發新版前自己跑）：開著舊版、轉檔中、被停著 → 換成現在的程式，看有沒有接好.
用法：python tools/rehearse.py <舊版的 commit，例如 git rev-parse HEAD~1>
要看到：每行都是 True、「換版後回報的版本」只有新版、Dispatch 線 1、重試 0."""
import os,sys,time,tempfile,threading,json,http.server,shutil,faulthandler,subprocess
faulthandler.enable()
R=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); W=tempfile.mkdtemp(prefix="hr_")
if len(sys.argv)<2: sys.exit(__doc__)
REF=sys.argv[1]
old=W+"/r"; os.makedirs(old); subprocess.run(["tar","x","-C",old],input=subprocess.run(["git","archive",REF,"app"],cwd=R,capture_output=True,check=True).stdout,check=True)
os.environ.update(QT_QPA_PLATFORM="offscreen",LOCALAPPDATA=W+"/l",FUSIONSTITCH_PACKAGE=W+"/p")
sys.path.insert(0,old+"/app")
C={"go":True,"log":[]}
class H(http.server.BaseHTTPRequestHandler):
    def log_message(s,*a):0
    def do_POST(s):
        rep=json.loads(s.rfile.read(int(s.headers["Content-Length"])));C["log"].append((time.time(),rep["ver"],rep["ui"],rep["actions"][0]["state"]))
        b=json.dumps({"ok":True,"enabled":True,"cpu_share":100,"next_s":2,"actions":{"stitch":{"go":C["go"],"share":100,"hold":not C["go"],"why":"先停測試"}}}).encode()
        s.send_response(200);s.end_headers();s.wfile.write(b)
srv=http.server.ThreadingHTTPServer(("127.0.0.1",0),H);threading.Thread(target=srv.serve_forever,daemon=True).start()
from PySide6.QtWidgets import QApplication
qa=QApplication([])
import core
for k,v in {"sched_urls":[f"http://127.0.0.1:{srv.server_port}"],"sched_key":"a"*40,"sched_machine":"3060","auto_restart_min":0}.items(): core.set_cfg(k,v)
import app as A, jobs
N=[0]
def fake(job):
    while N[0]<10**6:
        if job.cancel: raise jobs.Cancelled()
        if job.pause: raise jobs.Paused()
        time.sleep(.01); N[0]+=1
        import pace; pace.pace(job)          # 跟真的一樣：每一格重新拿最新的模組
        job.detail="x"
jobs.run_video=fake
win=A.MainWindow(); qa._fs_window=win; win.show()
def pump(s,f=None):
    t=time.time()
    while time.time()-t<s:
        qa.processEvents(); time.sleep(.01)
        if f and f(): return True
    return bool(f and f())
q=A.job_queue(); j=jobs.Job(1,{"kind":"video","num":"1","front":[]},{"output":W+"/o.mp4"}); q.jobs.append(j)
with q.cv: q.cv.notify_all()
print("舊版在轉",pump(25,lambda:N[0]>50 and any(x[3]=="run" for x in C["log"])),C["log"][-1][1:])
C["go"]=False; pump(6); a=N[0]; pump(1.5); print("舊版停住",N[0]==a)
for f in os.listdir(R+"/app"):
    if os.path.isfile(R+"/app/"+f): shutil.copy2(R+"/app/"+f,old+"/app/"+f)
t0=time.time(); win.hot_reload(); pump(8)
new=qa._fs_window
print("換上新視窗",new is not win, sys.modules["core"].APP_VERSION,"｜換版途中有沒有偷跑：",N[0]-a,"格")
L=[x for x in C["log"] if x[0]>t0+4]; print("換版後回報的版本",{x[1:] for x in L}, "Dispatch 線",sum(t.name=="Dispatch" for t in threading.enumerate()))
C["go"]=True; ok=pump(40,lambda:N[0]>a+50); print("放行後接著轉",ok,f"換版後 {time.time()-t0:.0f} 秒",j.status,"重試",j.retries)
C["go"]=False; pump(5); b=N[0]; pump(2); print("新版再按先停：停住",N[0]==b,"/ 回報",C["log"][-1][1:])
C["go"]=True; t1=time.time(); ok=pump(15,lambda:N[0]>b+20); print("新版再放行",ok,f"{time.time()-t1:.1f} 秒",flush=True)
import subprocess as sp,perf
print('取樣換新',qa._fs_perf.VER==perf.PerfSampler.VER)
print('通知有接', 'bye' in sys.modules, getattr(sp.Popen.__init__,'_fs_bye',False))
import jobs as J2; J2.run_video=fake
import bye; b=N[0]; bye.on_msg(0x11,0); pump(3); c=N[0]; pump(2)
print('熱更新後 關機：停住',N[0]==c,j.status,j.message)
bye.on_msg(0x16,0); print('取消：接著轉',pump(20,lambda:N[0]>c+20),j.status,'重試',j.retries,flush=True); os._exit(0)
