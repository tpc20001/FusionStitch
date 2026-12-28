"""CI：🚦 效能調度（公版 v3、每個功能單獨控制）——用假的中央實際跑一次佇列。有一項不對就不發."""
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="dc_")
os.environ.setdefault("FUSIONSTITCH_PACKAGE", tempfile.mkdtemp(prefix="dcp_"))
sys.path.insert(0, os.path.join(ROOT, "app"))
bad = []


def ck(name, ok, extra=""):
    print("DISPATCHCHECK", "ok " if ok else "BAD", name, extra, flush=True)
    if not ok:
        bad.append(name)


def until(fn, sec=12.0):
    t = time.time()
    while time.time() - t < sec:
        if fn():
            return True
        time.sleep(0.05)
    return False


sha = hashlib.sha256(open(os.path.join(ROOT, "app", "sched_client.py"), "rb").read()).hexdigest()
ck("公版客戶端一字不差（REV 4）", sha == "b3e7a26fd962edf1de031c31f7b7b182152e6a5a6a87ad81f6bfe599bba4eccf", sha[:12])
SRC = {f: open(os.path.join(ROOT, "app", f), encoding="utf-8").read() for f in ("app.py", "webpc_page.py", "webpc.py")}
for f, words in {"app.py": ("hsbridge.act", "max_use", "hs_prio", "hs_share", "pace_slider", "pace_mode", "max_only"),
                 "webpc_page.py": ("/api/hs", "/api/pace", 'id="lvb"', "lvOpen", "max_use"), "webpc.py": ("hsbridge.act",)}.items():
    left = [w for w in words if w in SRC[f]]
    ck(f"{f} 沒有可以調 Lv／上限／優先的地方", not left, str(left or ""))

C = {"cpu": 100, "enabled": True, "go": True, "unload": False, "share": 100, "hold": False, "why": "", "up": True, "log": []}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        rep = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not C["up"]:
            self.send_response(503); self.end_headers(); return
        C["log"].append(rep)
        a = {**{k: C[k] for k in ("go", "unload", "share", "hold", "why")}, **({"now": 1} if C.get("now") else {})}
        b = json.dumps({"ok": True, "enabled": C["enabled"], "cpu_share": C["cpu"], "next_s": 2, 
                        "actions": {"stitch": {**a, "tier": 2, "rank": 1, "force": C.get("force", 0), **({"mode": C["mode"]} if C.get("mode") else {})}, "xfer": C.get("xfer", {})}}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(b)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

from PySide6.QtWidgets import QApplication      # noqa: E402
qa = QApplication([])
import core                                      # noqa: E402
core.set_cfg = lambda k, v: core.settings().__setitem__(k, v)      # 不寫檔
for k_, v_ in {"sched_urls": [f"http://127.0.0.1:{srv.server_port}"], "sched_key": "a" * 40, "sched_machine": "3060",
               "ui_guard": False, "parallel_jobs": 1, "schedule": {}, "auto_retry": 2, "stuck_minutes": 0.1,
               "pace_mode": "manual", "pace_pct": 20}.items():
    core.settings()[k_] = v_
import dispatch                                  # noqa: E402
import hsbridge                                  # noqa: E402
import jobs                                      # noqa: E402
import pace                                      # noqa: E402

import subprocess                                # noqa: E402
import cpucap                                    # noqa: E402
import psutil                                    # noqa: E402
NC = os.cpu_count() or 1
F = {}                                            # 每一支做到第幾格（當作硬碟上做好的段）


def fake_run(job):
    jobs._gpu_acquire(job)
    tok = job._attempt
    while F.get(job.id, 0) < 100000:
        if job._attempt is not tok or job.cancel:
            raise jobs.Cancelled()
        if job.pause:
            raise jobs.Paused()
        time.sleep(0.01)
        F[job.id] = F.get(job.id, 0) + 1
        pace.pace(job)


jobs.run_video = fake_run
jobs._keep_awake = lambda on: None
last = lambda: C["log"][-1]["actions"][0]["state"] if C["log"] else ""

dispatch.D()
ck("連上中央", until(dispatch.central))
ck("回報 ui 是 3", until(lambda: C["log"] and C["log"][-1]["ui"] == 3))
ck("照中央跑時回報 obey", until(lambda: C["log"][-1]["obey"] is True))
pace._cache["t"] = 0
ck("中央在管：自己原本的降速 20% 不算", pace.state()["level"] > 0.99, str(pace.state()["level"]))
hsbridge.no_new = lambda: True                    # 舊的握手說「先不要開新的」
C.update(go=False, hold=True, why="在效能調度按了「先停」")
until(dispatch.hold)

q = jobs.JobQueue.__new__(jobs.JobQueue)
q.jobs, q.listeners, q.after_queue_cb = [], [], None
q.lock = threading.RLock()
q.cv = threading.Condition(q.lock)
q.save = lambda *a, **k: None
q.ensure_worker = lambda *a, **k: None
q.importing = lambda: False
qa._fs_queue = q
j = jobs.Job(1, {"kind": "video", "num": "1", "front": []}, {"output": os.path.join(tempfile.gettempdir(), "dc_out.mp4")})
q.jobs.append(j)
threading.Thread(target=q._worker, daemon=True).start()
ck("先停的時候排隊的報 wait", until(lambda: last() == "wait"))
time.sleep(2)
ck("先停：不會開始", j.status == "queued" and not F.get(1))
C.update(go=True, hold=False, why="")
ck("放行：自己開始（舊的握手沒有插手）", until(lambda: F.get(1, 0) > 20))
ck("在轉的時候報 run", until(lambda: last() == "run"))
C.update(go=False, hold=True, why="在效能調度按了「先停」")
until(dispatch.hold)
time.sleep(1)
n0 = F[1]
time.sleep(9)                                     # 比「卡住」的 6 秒久
ck("先停：停在原地", F[1] == n0 and j.status == "running", f"{n0}→{F[1]} {j.status}")
ck("停著不算卡住、失敗次數沒增加", j.retries == 0)
ck("停著的時候照實報 wait", last() == "wait")
ck("畫面寫得出原因", "先停" in j.detail and "先停" in pace.label(), j.detail)
C.update(go=True, hold=False, why="")
ck("放行：從停的地方接著做", until(lambda: F[1] > n0 + 20))
C.update(go=False, unload=True, why="先讓別的功能做")
ck("中央要整張卡：讓出顯示卡、放回排隊", until(lambda: j.status == "queued"), j.message)
ck("顯示卡的位子有還", not jobs._gpu_gate()["holders"])
n1 = F[1]
time.sleep(4)
ck("還沒放行就不會自己開始", F[1] == n1 and j.status == "queued" and j.retries == 0)
C.update(go=True, unload=False, why="")
ck("放行：自己從中斷處繼續", until(lambda: F[1] > n1 + 20))
keep_run = jobs.run_video                          # 中央說「馬上停」（now＝1）：還在準備的（不會停在格子上）也要停


def prep(job):
    while not job.pause:
        time.sleep(0.05)
    raise jobs.Paused()


q.pause(1)
until(lambda: j.status == "paused")
jobs.run_video = prep
C.update(go=True, unload=False)
with q.cv:
    j.status, j.pause = "queued", False
    q.cv.notify_all()
until(lambda: j.status == "running")
C.update(go=False, unload=True, why="先讓別的功能做")
until(dispatch.hold)
time.sleep(4)
ck("一般的先讓：準備中的不打斷", j.status == "running")
C["now"] = 1
ck("馬上停：準備中的也停、放回排隊、不算失敗", until(lambda: j.status == "queued", 8) and j.retries == 0, j.status)
C["now"] = 0
jobs.run_video = keep_run
C.update(go=True, unload=False, why="")
ck("馬上停之後放行：自己接著做", until(lambda: j.status == "running" and F[1] > n1 + 40))
dispatch.HOLD_RELEASE_S = 3
C.update(go=False, hold=True, why="在效能調度按了「先停」")
ck("停太久（10 分鐘）：放回排隊", until(lambda: j.status == "queued"))
C.update(go=True, hold=False, why="")
ck("停太久之後放行：自己繼續", until(lambda: j.status == "running"))
C.update(share=30)
dispatch._S["rel_t"] = 0.0                       # （剛放行會慢慢加：這裡只看份量）
ck("份量跟著中央變（顯示卡）", until(lambda: (pace._cache.update(t=0) or abs(pace.state()["level"] - 0.3) < 0.01)))
d0 = dispatch._S["d"]                             # 熱更新：新的模組建新的，舊的要停
dispatch._S["d"] = None
d1 = dispatch.D()
ck("熱更新：只剩一個在回報、沒有空窗", d1 is not d0 and d0._stop and dispatch.central())
import importlib.util                             # noqa: E402
sp_ = importlib.util.spec_from_file_location("dispatch", dispatch.__file__)      # 熱更新：同一個檔載入成「新的模組」
new_ = importlib.util.module_from_spec(sp_)
sp_.loader.exec_module(new_)
old_ = dispatch
sys.modules["dispatch"] = dispatch = new_
d2 = dispatch.D()
for _ in range(20):                               # 舊視窗的 🚦 還在每隔一下問
    old_.btn()
    time.sleep(0.1)
ck("熱更新：舊模組改用新的，不會又建一個舊的出來", old_.D() is d2 and dispatch.D() is d2 and not d2._stop and d1._stop
   and sum(t.name == "Dispatch" and not t._target.__self__._stop for t in threading.enumerate() if getattr(t, "_target", None)) == 1)
# ---- CPU：整套真的擋住、照實回報、不留殘留
core.settings()["stuck_minutes"] = 30              # （假的轉檔沒有進度數字：上面測完「不算卡住」就放寬）
cpucap.MINE = ("ffmpeg", "ffprobe", "python")      # 測試用 python 假裝 FFmpeg
burn = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(NC)]
cpucap.start()
time.sleep(3.2)
C.update(cpu=50, share=100)
until(lambda: dispatch.cpu_share() == 50)
ck("CPU 份量變小：收到後 1 秒內就擋好", until(lambda: (cpucap._S["cores"] or NC) == cpucap.cores_for(50, NC), 1.0))
ck("CPU：照分到的核心數擋", until(lambda: (cpucap.tick(), time.sleep(0.3), (cpucap._S["cores"] or NC) == cpucap.cores_for(50, NC) and dispatch.cpu_share() == 50)[-1], 20), str(cpucap._S["cores"]))
for _ in range(4):
    time.sleep(1.5)
    cpucap.tick()
lim = cpucap.cores_for(50, NC) / NC * 100
ck("CPU：子程式全力跑也沒超過（每個核心都想吃滿）", cpucap.use() is not None and lim * 0.6 < cpucap.use() <= lim + 6, f"{NC} 核心，用 {cpucap.use()}%／上限 {lim:.0f}%")
ck("CPU：回報 use.cpu", until(lambda: abs((C["log"][-1].get("use") or {}).get("cpu", -99) - cpucap.use()) < 1))
pace._cache["t"] = 0
ck("CPU：擋住了就不用再歇第二次", dispatch.level() > 0.99 or lim > 50, str(dispatch.level()))
C["cpu"] = 100
ck("CPU：放寬後全部核心都還回來", until(lambda: (cpucap.tick(), time.sleep(0.3), len(psutil.Process().cpu_affinity()) == NC and len(psutil.Process(burn[0].pid).cpu_affinity()) == NC)[-1], 20))
for b_ in burn:
    b_.kill()
if os.name == "nt":
    code = ("import sys,subprocess,os;sys.path.insert(0,%r);import cpucap;"
            "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);print(cpucap.tie(p.pid),p.pid,flush=True);os._exit(3)") % os.path.join(ROOT, "app")
    o_ = subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, timeout=30).stdout.split()[-2:]
    ck("主程式當掉：FFmpeg 跟著結束", o_[0] == "True" and until(lambda: not psutil.pid_exists(int(o_[1])), 8), " ".join(o_))
C.update(enabled=False, go=False)
hsbridge.no_new = lambda: False
ck("總開關關著：照原本的方式跑（降速 20%）", until(lambda: dispatch.mode() == "view") and not dispatch.hold()
   and (pace._cache.update(t=0) or pace.state()["level"] <= 0.21))
C.update(enabled=True, share=100, hold=True)
until(dispatch.hold)
time.sleep(1)
n2 = F[1]
C["up"] = False
ck("中央不見 20 秒：工作照跑、不卡住", until(lambda: F[1] > n2 + 5, 35), dispatch.mode())
C.update(up=True, go=True, hold=False)
ck("中央回來：自動接回去", until(dispatch.central, 40))
C.update(go=False, hold=True)
until(dispatch.hold)
q.pause(1)
ck("停著時使用者按暫停：是暫停", until(lambda: j.status == "paused"))
C.update(go=True, hold=False)
time.sleep(3)
ck("放行也不會動使用者暫停的", j.status == "paused")
# ================= 停和繼續（共用規則 5）、搬檔要慢（規則 3）
import gentle                                    # noqa: E402
import staging                                   # noqa: E402
act = lambda i=0: C["log"][-1]["actions"][i]
C["force"] = 1000
ck("繼續：解開使用者以前按的暫停、自己開始", until(lambda: j.status == "running", 12), j.status)
ck("繼續：剛放行慢慢加上去", dispatch.ramp() < 1.0)
q.pause(1)
until(lambda: j.status == "paused")
time.sleep(4)
ck("同一次繼續不會重複解開（之後自己按的暫停有效）", j.status == "paused")
ck("暫停：回報還有幾件、被誰停的", until(lambda: act().get("q") == 1 and "暫停" in act().get("block", "")), str(act()))
hsbridge.no_new = lambda: True                    # 別的軟體（握手）叫停，而且總開關關著
C.update(enabled=False, force=2000)
until(lambda: dispatch.mode() == "view")
ck("總開關關著、握手叫停：按繼續照樣開始", until(lambda: j.status == "running", 12), j.status)
hsbridge.no_new = lambda: False
C.update(hold=True)
until(dispatch.hold)
time.sleep(0.6)
n3 = F[1]
time.sleep(2)
ck("總開關關著也能先停", F[1] == n3 and dispatch.hold() and not dispatch.central())
C.update(hold=False, enabled=True)
ck("放行：接著做", until(lambda: F[1] > n3 + 5))
q.cancel(1)
until(lambda: j.status == "cancelled")
js3 = [jobs.Job(i, {"kind": "video", "num": str(i), "front": []}, {"output": os.path.join(tempfile.gettempdir(), f"dc_{i}.mp4")}) for i in (11, 12, 13)]
q.jobs[:] = js3
with q.cv:
    q.cv.notify_all()
ck("驗收 58：排 3 支，第 1 支開始", until(lambda: F.get(11, 0) > 20, 15))
C.update(hold=True)
until(dispatch.hold)
time.sleep(0.6)
n4 = F[11]
ck("驗收 58：先停 → 停住、還有 3 件、報在等", until(lambda: act()["q"] == 3 and act()["state"] == "wait") and F[11] == n4, str(act()))
C.update(hold=False, force=3000)
t_ = time.time()
ck("驗收 58：繼續 → 10 秒內接著轉、不用重來", until(lambda: F[11] > n4 + 3, 10) and js3[0].retries == 0, f"{time.time() - t_:.1f} 秒")
js3[2].status = "paused"
js3[2].pause_by = "disk"
C["force"] = 4000
time.sleep(5)
ck("硬碟滿的保護：按繼續也不會解開", js3[2].status == "paused")
for x in js3:
    q.cancel(x.id)
# ---- 「放行（照常）」和「強制繼續」：放行照你設的轉檔時段，強制繼續不管
lt_ = lambda h: time.strftime("%H:%M", time.localtime(time.time() + h * 3600))
core.settings()["schedule"] = {"on": True, "start": lt_(2), "end": lt_(3)}
dispatch.FORCE_LONG_S = 5.0
j31 = jobs.Job(31, {"kind": "video", "num": "31", "front": []}, {"output": os.path.join(tempfile.gettempdir(), "dc_31.mp4")})
j31.status, j31.pause_by = "paused", "user"
q.jobs[:] = [j31]
C["force"] = 5000
ck("放行：解開這邊以前按的暫停", until(lambda: j31.status == "queued"))
time.sleep(1)
C["force"] = 0                                    # 放行的 force 只帶一下子
time.sleep(5)
ck("放行（照常）：不在轉檔時段就不開始，寫得出原因", not F.get(31) and until(lambda: "時段" in act().get("block", "") and "，" not in act().get("block", "")), str(act().get("block")))
C.update(force=5500, mode="normal")
time.sleep(8)
ck("中央有講是放行：照中央講的，不會猜成強制", not dispatch.force_on() and not F.get(31))
C.update(force=6000, mode="")
ck("強制繼續：不在時段也開始轉", until(lambda: F.get(31, 0) > 5, 30))
core.settings()["schedule"] = {}
C["force"] = 0
q.cancel(31)
# ---- 搬檔
td = tempfile.mkdtemp(prefix="dcg_")
f0 = os.path.join(td, "a.bin")
blob = os.urandom(1 << 20)
with open(f0, "wb") as fh:
    for _ in range(40):
        fh.write(blob)
import disks                                     # noqa: E402
disks.kind = lambda p: ""                         # 假裝看不出是哪種硬碟（雲端每一台不一樣）
C["share"] = 100
t_ = time.time()
gentle.copy_file(f0, f0 + ".b")
sp = 40 * 1.048576 / (time.time() - t_)
ck("搬檔有速度上限（看不出是什麼硬碟：20 MB/s）", sp <= 23, f"{sp:.0f} MB/s")
from pathlib import Path                         # noqa: E402
seen_ = []
C["xfer"] = {"go": False, "hold": True, "why": "在效能調度按了「先停」"}
until(lambda: dispatch.hold("xfer"))
th = threading.Thread(target=lambda: staging._copy(f0, Path(f0 + ".c"), lambda d, t: seen_.append(d), prio=2, resume=True), daemon=True)
th.start()
time.sleep(2)
ck("搬檔先停：不搬，轉檔不受影響", not seen_ and not dispatch.hold(), str(staging._state.get("note")))
ck("搬檔自己一格、報在等", until(lambda: act(1)["id"] == "xfer" and act(1)["state"] == "wait" and act(1)["q"] >= 1), str(act(1)))
C["xfer"] = {"go": True, "hold": False, "limit": 10}
ck("搬檔放行：自己搬完、內容一樣", until(lambda: not th.is_alive(), 20) and open(f0, "rb").read() == open(f0 + ".c", "rb").read())
tp = Path(f0 + ".d.copying")                     # 程式關掉過：前 24 MB 已經確定寫好
tp.write_bytes(open(f0, "rb").read()[:24 << 20] + b"x" * 999)
Path(str(tp) + ".pos").write_text(json.dumps({"size": 40 << 20, "mtime": os.stat(f0).st_mtime_ns, "pos": 24 << 20}))
seen_.clear()
staging._copy(f0, Path(f0 + ".d"), lambda d, t: seen_.append(d), resume=True)
ck("搬到一半關掉：從原地接著搬、內容一樣", seen_[0] > 24 << 20 and open(f0, "rb").read() == open(f0 + ".d", "rb").read())


class P:                                          # 假的硬碟忙碌度
    data = {"t": 0, "cpu": 10, "disks": {}}


L_ = gentle._letters([f0]) or ["C"]
gentle._letters = lambda paths: L_
P.data.update(t=time.time() + 999, disks={L_[0]: {"busy": 100}})
qa._fs_perf = P
seen_.clear()
th = threading.Thread(target=lambda: staging._copy(f0, Path(f0 + ".e"), lambda d, t: seen_.append(d)), daemon=True)
th.start()
time.sleep(6)
n5 = len(seen_)
with gentle.Gov((f0,), "stitch", 0) as g_:
    threading.Thread(target=g_.block, daemon=True).start()
    time.sleep(1.5)
    ck("轉檔等硬碟：不算卡住", gentle.beating("stitch"))
    g_.cancel = lambda: True
time.sleep(2)
ck("硬碟忙：停在原地", len(seen_) == n5 and th.is_alive() and "硬碟忙" in str(staging._state.get("note")), str(staging._state.get("note")))
P.data["disks"] = {L_[0]: {"busy": 5}}
ck("硬碟閒了：自己接著搬完", until(lambda: not th.is_alive(), 20) and os.path.getsize(f0 + ".e") == 40 << 20)
t_ = time.time()
r_ = gentle.run([sys.executable, "-c", "import sys\nw=open(sys.argv[1],'wb')\nimport time\nfor i in range(100): w.write(b'0'*(1<<20)); w.flush(); time.sleep(.01)\nprint('done')", f0 + ".f"], (f0,), act="fix")
ck("自己開的程式讀寫大檔也限速、做得完", r_.returncode == 0 and b"done" in r_.stdout and time.time() - t_ > 3, f"{time.time() - t_:.1f} 秒")
del qa._fs_perf
gentle.move(f0 + ".f", f0 + ".g")
ck("搬檔：同一顆硬碟直接改名", os.path.exists(f0 + ".g") and not os.path.exists(f0 + ".f"))
# ================= 老闆的總覽（共用規則 6）
import re                                        # noqa: E402
import types                                     # noqa: E402

import batches                                   # noqa: E402
import boss                                      # noqa: E402
import history                                   # noqa: E402
import media                                     # noqa: E402
media.timeline_nowait = lambda files: types.SimpleNamespace(duration=600.0, fps=30.0)
now_ = time.time()
history._cache = [{"time": now_ - 90000 - i, "duration": 900, "wall": 300, "speed": 1} for i in range(3)] + [      # 超過 24 小時：只拿來算「沒被壓」
    {"time": now_ - 600, "duration": 1200, "wall": 600, "speed": 1, "output": "a", "throttled": True},
    {"time": now_ - 300, "duration": 600, "wall": 600, "speed": 1, "output": "b", "throttled": True}]              # 跟上一支重疊 300 秒
history._ver[0] += 1
bj = [jobs.Job(i, {"kind": k, "num": str(i), "front": [f0]}, {"output": os.path.join(td, f"b{i}.mp4")}) for i, k in ((21, "video"), (22, "video"), (23, "photo"), (24, "video"), (25, "video"))]
bj[0].status, bj[0].progress = "running", 0.10
bj[0].t_prep0, bj[0].beat_t = now_ - 50, now_ - 7
bj[0].est = types.SimpleNamespace(t0=now_ - 40, finish=now_ + 60, eta=lambda: 60.0)
bj[3].status, bj[3].message = "error", "素材解碼失敗"
bj[4].status, bj[4].clip = "queued", {"kind": "video", "num": "25", "front": [f0 + ".nothere"]}
batches.summary = lambda: {"drives": [{"drive": "X:", "need": 100e9, "total": 1e12, "free": 40e9 + batches.MARGIN, "after": batches.MARGIN - 60e9}],
                           "batches": [{"drive": {"drive": "X:"}, "spare_free": 0, "jobs": [21, 22, 23, 24, 25], "job_size": {21: 30e9, 22: 20e9, 23: 30e9, 25: 20e9}}]}
until(lambda: not boss._B["busy"])
boss._B["t"] = 0.0
boss.stitch(bj, False)
until(lambda: not boss._B["busy"] and boss._I.get(21, {}).get("s"))
boss.stitch(bj, False)
boss._W["q"][0] = (time.time() - 100, boss._W["q"][0][1])       # 當作 100 秒前量過
bj[0].progress = 0.60                             # 600 秒的影片走了一半＝300 秒 ÷ 100 秒 ＝ 3 倍速
B_ = boss.stitch(bj, False)
sp_ = B_["speed"]
ck("總覽：現在、平均、沒被壓時幾倍速", abs(sp_["now"] - 3.0) < 0.15 and sp_["avg"] == 2.0 and sp_["n"] == 2 and sp_["h"] == 0.5 and sp_["full"] == 3.0, str(sp_))
wk_ = {w["what"]: w for w in B_["work"]}
ck("總覽：手上這支、還在等的（影片和照片分開）、失敗的也看得到", B_["cur"] == {"what": "360影片", "gb": 0.04, "h": 0.17}
   and wk_["360影片"]["n"] == 2 and wk_["360照片"]["n"] == 1 and "h" not in wk_["360照片"] and wk_["失敗 要你看"]["n"] == 1, str((B_["cur"], B_["work"])))
ck("總覽：要使用者動手的事（最要緊的先報）", boss._B["warn"] == ["成品硬碟只夠再放 1 支、請清出空間", "1 支的素材讀不到、硬碟可能沒接上", "1 支轉失敗（素材壞掉）"]
   and B_["ask"] == boss._B["warn"][0], str(boss._B["warn"]))
ck("總覽：近一天失敗幾件", B_["bad"] == 1)
ck("總覽：有在動就不報卡住", "still" not in B_)
bj[0].beat_t = time.time() - 9.5 * 60
sB = boss.stitch(bj, False)
ck("總覽：9 分鐘沒動靜就報（不用等半小時）", sB["still"] == 9 and sB["speed"]["now"] == 0 and "still" not in boss.stitch(bj, True), str(sB.get("still")))
bj[0].beat_t = time.time()
hB = boss.stitch(bj, True)
ck("總覽：被停著也報還有多少、不報現在速度", "now" not in hB["speed"] and hB["work"] and "left_s" not in hB)
bj[0].t_fin0 = time.time()
ck("總覽：合併的時候寫合併中", boss.stitch(bj, False)["cur"]["what"] == "360影片 合併中")
ck("總覽：搬檔最近一天的平均速度", boss._day_mb("xfer").get("avg", 0) > 1 and boss._day_mb("xfer")["n"] >= 3, str(boss._day_mb("xfer")))
ck("總覽：三個功能都有白話說明", until(lambda: all(a.get("about") for a in C["log"][-1]["actions"])))
keep_ = lambda t, n: re.sub(r"[^\w\u3000-\u9fff %./+×\-()（）·、:：]", "", t)[:n].strip() == t      # 中央真的收下來的樣子（TikLive sched.py 的 _txt）
ck("總覽：中央收下來一個字都不會少", all(keep_(t, 60) for t in boss.ABOUT.values()) and all(keep_(t, 40) for t in boss._B["warn"] + [B_["ask"]]), "")
txt_ = json.dumps(C["log"][-1]["actions"], ensure_ascii=False) + json.dumps(B_, ensure_ascii=False)
ck("總覽：沒有檔名、路徑", ".mp4" not in txt_ and "a.bin" not in txt_ and ".nothere" not in txt_ and os.path.basename(td) not in txt_)
V_ = boss.view(bj)
ck("自己的畫面也是同一份數字", V_["warn"] == boss._B["warn"] and any("倍速" in x for x in V_["parts"]) and any(x.startswith("還有 4 支") for x in V_["parts"]), str(V_["parts"]))
import shutil                                    # noqa: E402
shutil.rmtree(td, ignore_errors=True)
SRCM = {f: open(os.path.join(ROOT, "app", f), encoding="utf-8").read() for f in os.listdir(os.path.join(ROOT, "app")) if f.endswith(".py")}
left = [f for f, t in SRCM.items() if any(w in t for w in ("shutil.move(", "shutil.copyfile(")) and f != "exeicon.py"]
ck("沒有沒限速的搬檔", not left, str(left or ""))
print("DISPATCHCHECK", "OK" if not bad else f"{len(bad)} 個問題：" + "、".join(bad), flush=True)
os._exit(1 if bad else 0)
