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
ck("公版客戶端一字不差（REV 3）", sha == "3c8619d5866b269a0c17b2a9c6cefdaf1611eaa0bb12ce9189a40da6245fbc9d", sha[:12])
SRC = {f: open(os.path.join(ROOT, "app", f), encoding="utf-8").read() for f in ("app.py", "webpc_page.py", "webpc.py")}
for f, words in {"app.py": ("hsbridge.act", "max_use", "hs_prio", "hs_share", "pace_slider", "pace_mode", "max_only"),
                 "webpc_page.py": ("/api/hs", "/api/pace", 'id="lvb"', "lvOpen", "max_use"), "webpc.py": ("hsbridge.act",)}.items():
    left = [w for w in words if w in SRC[f]]
    ck(f"{f} 沒有可以調 Lv／上限／優先的地方", not left, str(left or ""))

C = {"enabled": True, "go": True, "unload": False, "share": 100, "hold": False, "why": "", "up": True, "log": []}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        rep = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not C["up"]:
            self.send_response(503); self.end_headers(); return
        C["log"].append(rep)
        a = {k: C[k] for k in ("go", "unload", "share", "hold", "why")}
        b = json.dumps({"ok": True, "enabled": C["enabled"], "cpu_share": 100, "next_s": 2,
                        "actions": {"stitch": {**a, "tier": 2, "rank": 1}}}).encode()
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
dispatch.HOLD_RELEASE_S = 3
C.update(go=False, hold=True, why="在效能調度按了「先停」")
ck("停太久（10 分鐘）：放回排隊", until(lambda: j.status == "queued"))
C.update(go=True, hold=False, why="")
ck("停太久之後放行：自己繼續", until(lambda: j.status == "running"))
C.update(share=30)
ck("份量跟著中央變", until(lambda: (pace._cache.update(t=0) or abs(pace.state()["level"] - 0.3) < 0.01)))
d0 = dispatch._S["d"]                             # 熱更新：新的模組建新的，舊的要停
dispatch._S["d"] = None
d1 = dispatch.D()
ck("熱更新：只剩一個在回報、沒有空窗", d1 is not d0 and d0._stop and dispatch.central())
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
print("DISPATCHCHECK", "OK" if not bad else f"{len(bad)} 個問題：" + "、".join(bad), flush=True)
os._exit(1 if bad else 0)
