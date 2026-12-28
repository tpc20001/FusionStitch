"""CI：🌙 共用規則 8（Windows 要關機時自己收工）。Windows 上真的送 WM_QUERYENDSESSION／WM_ENDSESSION。有一項不對就不發."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
APP = os.path.join(ROOT, "app")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="bc_")
os.environ["FUSIONSTITCH_PACKAGE"] = tempfile.mkdtemp(prefix="bcp_")
sys.path.insert(0, APP)
WIN = os.name == "nt"
bad = []


def ck(name, ok, extra=""):
    print("BYECHECK", "ok " if ok else "BAD", name, extra, flush=True)
    if not ok:
        bad.append(name)


def until(fn, sec=10.0):
    t = time.time()
    while time.time() - t < sec:
        qa.processEvents()
        if fn():
            return True
        time.sleep(0.02)
    return False


# ---------------------------------------------------------------- 顯示卡：假的 nvml（欄位、單位、挑哪張卡）
C_SRC = r"""
#include <string.h>
#ifdef _WIN32
#define X __declspec(dllexport)
#else
#define X
#endif
typedef unsigned long long U;
X int nvmlInit_v2(void){return 0;} X int nvmlShutdown(void){return 0;}
X int nvmlDeviceGetCount_v2(unsigned*n){*n=2;return 0;}
X int nvmlDeviceGetHandleByIndex_v2(unsigned i,void**h){*h=(void*)(0x7ff000000000ULL+i);return 0;}
#define I(h) ((int)((U)(h)&15))
X int nvmlDeviceGetName(void*h,char*b,unsigned n){strncpy(b,I(h)?"NVIDIA GeForce GTX 1080 Ti":"NVIDIA GeForce RTX 3060",n);return 0;}
X int nvmlDeviceGetUUID(void*h,char*b,unsigned n){strncpy(b,I(h)?"GPU-bbbb":"GPU-aaaa",n);return 0;}
X int nvmlDeviceGetMemoryInfo(void*h,U*m){m[0]=(U)(I(h)?11:12)<<30;m[1]=m[0]-m[2];m[2]=3ULL<<30;return 0;}
typedef struct{unsigned v;U t,r,f,u;}M2;
X int nvmlDeviceGetMemoryInfo_v2(void*h,M2*m){if(m->v!=(sizeof(M2)|(2u<<24)))return 25;m->t=(U)(I(h)?11:12)<<30;m->u=2ULL<<30;return 0;}
X int nvmlDeviceGetUtilizationRates(void*h,unsigned*u){u[0]=I(h)?7:55;u[1]=9;return 0;}
X int nvmlDeviceGetEncoderUtilization(void*h,unsigned*u,unsigned*p){*u=33;*p=1;return 0;}
X int nvmlDeviceGetDecoderUtilization(void*h,unsigned*u,unsigned*p){*u=44;*p=1;return 0;}
X int nvmlDeviceGetTemperature(void*h,int s,unsigned*t){*t=s?0:61;return 0;}
X int nvmlDeviceGetPowerUsage(void*h,unsigned*p){*p=123456;return 0;}
X int nvmlDeviceGetPowerManagementLimit(void*h,unsigned*p){*p=170000;return 0;}
X int nvmlDeviceGetFanSpeed(void*h,unsigned*p){return 3;}
X int nvmlDeviceGetClockInfo(void*h,int t,unsigned*c){*c=t?0:1777;return 0;}
X int nvmlDeviceGetMaxClockInfo(void*h,int t,unsigned*c){*c=t?0:2100;return 0;}
X int nvmlDeviceGetPerformanceState(void*h,int*p){*p=2;return 0;}
X int nvmlDeviceGetCurrentClocksThrottleReasons(void*h,U*r){*r=4;return 0;}
"""
gcc = shutil.which("gcc")
td = tempfile.mkdtemp(prefix="bcg_")
if gcc:
    src, lib = os.path.join(td, "n.c"), os.path.join(td, "n.dll" if WIN else "n.so")
    open(src, "w").write(C_SRC)
    subprocess.run([gcc, "-shared", "-o", lib, src] + ([] if WIN else ["-fPIC"]), check=True)
    os.environ["FS_NVML"] = lib

from PySide6.QtWidgets import QApplication      # noqa: E402
qa = QApplication([])
import bye                                       # noqa: E402
import core                                      # noqa: E402
import disks                                     # noqa: E402
import jobs                                      # noqa: E402
import nvml                                      # noqa: E402
import perf                                      # noqa: E402
bye.CANCEL_S = 3.0
EXITED = threading.Event()
sys._fs_bye_exit = EXITED.set                    # 測試：不要真的結束自己
if gcc:
    g = nvml.read("3060")
    ck("顯示卡：兩張卡時看 3060，數字和單位對", bool(g) and g["name"].endswith("3060") and g["gpu"] == 55 and g["enc"] == 33 and g["dec"] == 44
       and g["temp"] == 61 and abs(g["power"] - 123.456) < 1e-6 and g["power_limit"] == 170 and g["mem_used"] == 2048 and g["mem_total"] == 12288
       and g["fan"] is None and g["clock"] == 1777 and g["clock_max"] == 2100 and g["pstate"] == "P2", str(g))
    ck("顯示卡：認得出是 3060", nvml.which_machine() == "3060")
    PO, seen = subprocess.Popen.__init__, []
    subprocess.Popen.__init__ = lambda self, a, *x, **k: (seen.append(str(a)), PO(self, a, *x, **k))[1]
    s = perf.PerfSampler()
    ck("顯示卡：有數字、寫得出降頻原因、沒有開 nvidia-smi", until(lambda: s.gpu.get("gpu") == 55 and s.gpu["throttle"] == "功耗上限") and not seen, str(seen))
    ck("兩張卡：FFmpeg 固定用 3060 那張", until(lambda: os.environ.get("CUDA_VISIBLE_DEVICES") == "GPU-aaaa"), str(os.environ.get("CUDA_VISIBLE_DEVICES")))
    s.shutdown()
    subprocess.Popen.__init__ = PO

# ---------------------------------------------------------------- 硬碟種類
b9 = lambda v: bytes(8) + bytes([v])
ck("硬碟：會轉的是 HDD、會 TRIM 或 NVMe 的是 SSD、USB 盒亂報的當不知道",
   [disks.kind_from(b9(1), b"", 7), disks.kind_from(b9(0), b9(1), 11), disks.kind_from(b9(0), b"", 17), disks.kind_from(b9(0), b9(0), 7), disks.kind_from(b"", b"", 7)]
   == ["HDD", "SSD", "SSD", "", ""])
if WIN:
    mine = disks._load_now()
    r = subprocess.run(["powershell", "-NoProfile", "-Command",
                        "$p=Get-Partition|? DriveLetter|select DriveLetter,DiskNumber;$d=Get-PhysicalDisk|select DeviceId,MediaType,FriendlyName;@{p=@($p);d=@($d)}|ConvertTo-Json -Compress -Depth 4"],
                       capture_output=True, text=True, timeout=90)
    j_ = json.loads(r.stdout or "{}")
    ps = {str(p["DriveLetter"]): str(p["DiskNumber"]) for p in j_.get("p") or []}
    print("BYECHECK 硬碟 直接問：", mine, "｜PowerShell：", j_, flush=True)
    ck("硬碟：第幾顆跟 PowerShell 說的一樣", bool(mine) and "C" in mine and all(ps.get(L) == v["disk"] for L, v in mine.items() if L in ps))

# ---------------------------------------------------------------- 佇列：關機 → 停好存好；取消 → 接著做
core.settings().update(auto_retry=2, parallel_jobs=1, schedule={}, auto_resume=True)
core.set_cfg = lambda k, v, **_: core.settings().__setitem__(k, v)
jobs._keep_awake = lambda on: None
N, KID = {}, {}
CRASH = {"on": False}


def fake(job):
    jobs._gpu_acquire(job)
    while True:
        if CRASH["on"] and bye.going():
            raise RuntimeError("解碼失敗：ffmpeg 被 Windows 收掉")      # 關機時子程式先死
        if job.cancel:
            raise jobs.Cancelled()
        if job.pause:
            raise jobs.Paused()
        N[job.id] = N.get(job.id, 0) + 1
        time.sleep(0.01)


jobs.run_video = fake
bye.start()
q = jobs.JobQueue()
qa._fs_queue = q
q.jobs[:] = [jobs.Job(i, {"kind": "video", "num": str(i), "front": []}, {"output": os.path.join(td, f"o{i}.mp4")}) for i in (1, 2)]
with q.cv:
    q.cv.notify_all()
ck("平常：開程式照開", subprocess.run([sys.executable, "-c", "print(7)"], capture_output=True, text=True).stdout.strip() == "7")
ck("平常：第 1 支在轉", until(lambda: N.get(1, 0) > 10))

if WIN:
    import ctypes
    from ctypes import wintypes as W
    ck("Windows：聽關機通知的小視窗開好了", until(lambda: bye._st()["hwnd"]))
    ck("Windows：開不起來的子程式不會跳視窗（設定有開）", ctypes.WinDLL("kernel32").GetErrorMode() & 1 == 1)
    HW = bye._st()["hwnd"]

    def send(msg, wp, wait=0.2):
        """從別的程式送（跟 Windows 送的一樣是跨程式的 SendMessage）."""
        c = ("import ctypes,sys;u=ctypes.WinDLL('user32');u.SendMessageW.argtypes=[ctypes.c_void_p,ctypes.c_uint,ctypes.c_size_t,ctypes.c_ssize_t];"
             "u.SendMessageW.restype=ctypes.c_ssize_t;import time;time.sleep(float(sys.argv[4]));print(u.SendMessageW(int(sys.argv[1]),int(sys.argv[2]),int(sys.argv[3]),0))")
        return subprocess.Popen([sys.executable, "-c", c, str(HW), str(msg), str(wp), str(wait)], stdout=subprocess.PIPE, text=True)
    enum = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    tops = []
    ctypes.WinDLL("user32").EnumWindows(enum(lambda h, l: tops.append(int(h or 0)) or True), 0)
    ck("Windows：是一般的頂層視窗（才收得到廣播）", HW in tops)
    bye.CANCEL_S = 60.0
    undo_ = send(bye.WM_END, 0, 12)               # 關機中不能再開程式：先開好，12 秒後送「取消了」
    t_ = time.time()
    p_ = send(bye.WM_QUERY, 0)
    rc = p_.communicate(timeout=30)[0].strip()
    ck("Windows 問可不可以關：馬上回可以", rc == "1", f"{rc!r} {time.time() - t_:.1f} 秒")
else:
    ck("問可不可以關：馬上回可以", bye.on_msg(bye.WM_QUERY, 0) == 1)
ck("收到就知道要關了", bye.going())


def try_open():
    try:
        subprocess.run([sys.executable, "-c", "pass"])
        return "開了"
    except bye.ShuttingDown:
        return "擋下"


ck("關機中：不准再開任何程式", try_open() == "擋下")
try:
    import sched_client
    sched_client.which_machine()
    ck("關機中：公版客戶端問顯示卡也被擋、不會出錯", True)
except Exception as e:
    ck("關機中：公版客戶端問顯示卡也被擋、不會出錯", False, repr(e))
ck("轉到一半的：放回排隊、寫得出原因、不算失敗", until(lambda: q.jobs[0].status == "queued") and "關機" in q.jobs[0].message and q.jobs[0].retries == 0, q.jobs[0].message)
time.sleep(1.5)
ck("關機中：不會又開始轉", all(j.status == "queued" for j in q.jobs))
import dispatch                                  # noqa: E402
ck("關機中：搬檔也停", dispatch.hold("xfer") and "關機" in dispatch.why("xfer"))
n1 = N[1]
if WIN:
    ck("Windows 說取消了：收得到", until(lambda: not bye.going(), 25))
    undo_.wait(10)
else:
    bye.on_msg(bye.WM_END, 0)
ck("有人取消關機：自己接著轉", not bye.going() and until(lambda: N[1] > n1 + 10) and try_open() == "開了")
bye.CANCEL_S = 3.0
bye.begin("測試：沒有下文")
ck("沒收到取消的通知：等一下自己恢復", until(lambda: not bye.going(), 8) and until(lambda: q.jobs[0].status == "running"))

# 真的關：子程式先被收掉（轉檔出錯）也不能存成失敗
CRASH["on"] = True
kid = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"])
if WIN:
    e_ = send(bye.WM_END, 1)
    q0 = bye.on_msg(bye.WM_QUERY, 0)
    ck("Windows 說確定關：收工、自己結束", until(EXITED.is_set, 15))
else:
    bye.on_msg(bye.WM_QUERY, 0)
    t_ = time.time()
    bye.on_msg(bye.WM_END, 1)
    ck("確定關：5 秒內收工", EXITED.is_set() and time.time() - t_ < 5, f"{time.time() - t_:.1f} 秒")
ck("確定關：自己開的子程式都結束了", kid.wait(5) is not None)
sv = {j["id"]: j for j in json.loads(core.QUEUE_FILE.read_text(encoding="utf-8"))["jobs"]}
ck("存好的佇列：兩支都是排隊、沒有失敗", sv[1]["status"] == "queued" and sv[2]["status"] == "queued" and not sv[1]["fail_t"] and "關機" in sv[1]["message"], str({k: (v["status"], v["message"]) for k, v in sv.items()}))
ck("沒有因為關機打開安全模式", not core.cfg("safe_mode") and not core.cfg("fail_streak"))
q2 = jobs.JobQueue()
ck("開機後：從佇列讀回來、會自己接著轉", [j.status for j in q2.jobs] == ["queued", "queued"] and q2.jobs[0].hold)
lg = (core.LOG_DIR / "app_log.txt").read_text(encoding="utf-8")
ck("LOG 看得到收工花多久", "🌙 收工" in lg, [x for x in lg.splitlines() if "🌙" in x][-1])

if WIN and gcc:                                   # 只印結果：重現 0xc0000142（DLL 起不來），看有沒有設定差在哪
    try:
        open(os.path.join(td, "b.c"), "w").write("#include <windows.h>\nBOOL WINAPI DllMain(HINSTANCE a,DWORD r,LPVOID b){return r!=DLL_PROCESS_ATTACH;}\n__declspec(dllexport) int f(void){return 1;}")
        open(os.path.join(td, "m.c"), "w").write("__declspec(dllimport) int f(void);int main(){return f();}")
        sys._fs_bye_gate = lambda: False
        subprocess.run([gcc, "-shared", "-o", "b.dll", "b.c", "-Wl,--out-implib,libb.a"], cwd=td, check=True)
        subprocess.run([gcc, "-o", "m.exe", "m.c", "-L.", "-lb"], cwd=td, check=True)
        for nm, md in (("有設定", 1), ("沒設定", 0)):
            ctypes.WinDLL("kernel32").SetErrorMode(md)
            p_ = subprocess.Popen([os.path.join(td, "m.exe")], cwd=td)
            try:
                print(f"BYECHECK 參考 0xc0000142 {nm}：馬上結束，代碼 0x{p_.wait(8) & 0xFFFFFFFF:08X}", flush=True)
            except subprocess.TimeoutExpired:
                print(f"BYECHECK 參考 0xc0000142 {nm}：卡著等人按（就是那個視窗）", flush=True)
                p_.kill()
    except Exception as e:
        print("BYECHECK 參考 沒測成", repr(e), flush=True)
print("BYECHECK", "OK" if not bad else f"{len(bad)} 個問題：" + "、".join(bad), flush=True)
os._exit(1 if bad else 0)
