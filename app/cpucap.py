"""🚦 效能調度的 CPU 份量：整套（主程式＋自己開的 FFmpeg）加起來真的不超過，並照實回報用了多少.

* 擋法：主程式和 FFmpeg 一起只用「分到的那幾個 CPU 核心」（處理器親和性）。只降優先權擋不住（沒人搶時一樣吃滿）；
  用核心數擋，畫面執行緒的優先權比轉檔高，還是先跑，主程式不會跟著卡。只會慢一點，畫質完全一樣。
* 回報：每 3 秒量一次主程式＋FFmpeg 實際用掉整台電腦的幾 %（use.cpu）。
* 收尾：FFmpeg 綁在工作物件上（KILL_ON_JOB_CLOSE）：主程式關掉、當掉、被工作管理員結束，FFmpeg 都一起結束，不會留在背景吃 CPU。
  打開時也會清掉以前留下來的（只清 FusionStitch 資料夾裡、而且開它的程式已經不在的）。
* 不是照中央的時候：不擋（全部核心都能用），跟以前一樣。
"""
from __future__ import annotations

import os
import sys
import threading
import time

import core

MINE = ("ffmpeg", "ffprobe")
_K: dict = {}
WAKE = threading.Event()                  # 效能調度改了份量：馬上再算一次
_S = {"use": None, "cores": None, "prev": None, "asked": None}


def _k32():
    if "k" not in _K:
        import ctypes
        from ctypes import wintypes as W
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, W.LPCWSTR]
        k.CreateJobObjectW.restype = W.HANDLE
        k.SetInformationJobObject.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
        k.SetInformationJobObject.restype = W.BOOL
        k.AssignProcessToJobObject.argtypes = [W.HANDLE, W.HANDLE]
        k.AssignProcessToJobObject.restype = W.BOOL
        k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        k.OpenProcess.restype = W.HANDLE
        k.CloseHandle.argtypes = [W.HANDLE]
        k.CloseHandle.restype = W.BOOL

        class BASIC(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("flags", W.DWORD), ("mn", ctypes.c_size_t),
                        ("mx", ctypes.c_size_t), ("n", W.DWORD), ("aff", ctypes.c_size_t), ("pri", W.DWORD), ("sch", W.DWORD)]

        class EXT(ctypes.Structure):
            _fields_ = [("basic", BASIC), ("io", ctypes.c_uint64 * 6), ("pm", ctypes.c_size_t), ("jm", ctypes.c_size_t),
                        ("ppm", ctypes.c_size_t), ("pjm", ctypes.c_size_t)]
        _K["EXT"], _K["k"] = EXT, k
    return _K["k"]


def _job():
    """整個程式一個工作物件（記在 sys：熱更新換模組也不會關到它，關了會把 FFmpeg 收掉）."""
    h = getattr(sys, "_fs_ffjob", None)
    if h is None:
        import ctypes
        k = _k32()
        h = k.CreateJobObjectW(None, None) or 0
        if h:
            e = _K["EXT"]()
            e.basic.flags = 0x2000                               # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not k.SetInformationJobObject(h, 9, ctypes.byref(e), ctypes.sizeof(e)):
                k.CloseHandle(h)
                h = 0
        sys._fs_ffjob = h
    return h


def tie(pid: int) -> bool:
    """這個 FFmpeg 跟主程式同生共死."""
    if sys.platform != "win32":
        return False
    try:
        k, j = _k32(), _job()
        h = k.OpenProcess(0x0101, False, int(pid)) if j else None     # SET_QUOTA｜TERMINATE
        if not h:
            return False
        try:
            return bool(k.AssignProcessToJobObject(j, h))
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


def cores_for(share: float, n: int) -> int:
    """分到 share % → 用幾個核心（往下取，不超過；最少 2 個，主程式畫面才不會卡）."""
    return n if share >= 100 else max(min(2, n), min(n, int(n * share / 100 + 1e-6)))


def active() -> float | None:
    """現在擋在整台的幾 %（沒在擋回 None）."""
    c = _S["cores"]
    return c / (os.cpu_count() or 1) * 100 if c else None


def use() -> float | None:
    return _S["use"]


def _share():
    try:
        import dispatch
        return dispatch.cpu_share()
    except Exception:
        return None


def _is_mine(p) -> bool:
    try:
        return p.name().lower().startswith(MINE)
    except Exception:
        return False


def tick() -> None:
    import psutil
    n = os.cpu_count() or 1
    me = psutil.Process()
    kids = core.children()
    ff_ = [p for p in kids if _is_mine(p)]
    tied = _S.setdefault("tied", set())
    for p in ff_:
        if p.pid not in tied:
            tied.add(p.pid)
            tie(p.pid)
    tied &= {p.pid for p in ff_}
    # ---- 實際用了多少
    now, cur = time.time(), {}
    for p in [me] + ff_:
        try:
            t = p.cpu_times()
            cur[p.pid] = t.user + t.system
        except Exception:
            pass
    if _S["prev"] is not None and now - _S["prev"][0] > 0.5:
        t0, old = _S["prev"]
        # 這 3 秒才開的子程式：從 0 算起（它用掉的都是這段時間的）
        d = sum(max(0.0, v - old.get(pid, 0.0 if pid != me.pid else v)) for pid, v in cur.items())
        u = min(100.0, d / (now - t0) / n * 100)
        _S["use"] = round(u if _S["use"] is None else _S["use"] * 0.4 + u * 0.6, 1)
    _S["prev"] = (now, cur)
    # ---- 擋住
    s = _share()
    k = cores_for(s, n) if s is not None else n
    want = list(range(n - k, n))                                  # 用後面的核心（混合式 CPU 的省電核心在後面）
    everything = list(range(n))
    ok = True
    for p in [me] + ff_:
        try:
            if sorted(p.cpu_affinity()) != want:
                p.cpu_affinity(want)
        except Exception:
            ok = ok and p is not me
    if k < n:
        for p in kids:                                            # 從這邊打開的播放器、檔案總管：不要跟著被擋
            if p not in ff_:
                try:
                    if sorted(p.cpu_affinity()) == want:
                        p.cpu_affinity(everything)
                except Exception:
                    pass
    _S["cores"] = k if (ok and k < n) else None
    if _S["asked"] != (k, ok):
        _S["asked"] = (k, ok)
        core.log(f"cpucap: {'全部核心都能用' if k >= n else f'效能調度分到 CPU {s:.0f}% → 主程式和 FFmpeg 一起只用 {k}/{n} 個核心'}{'' if ok else '（這台設不了，改用歇一下的方式）'}")


def sweep() -> int:
    """以前當掉留下來的 FFmpeg：FusionStitch 資料夾裡的、而且開它的程式已經不在了 → 結束它."""
    import psutil
    import ffm
    root = os.path.normcase(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    exe = os.path.normcase(os.path.abspath(ffm.FFMPEG))
    if not exe.startswith(root + os.sep):                         # FFmpeg 是大家共用的那一份：分不出是誰的，不動
        return 0
    n = 0
    for p in psutil.process_iter(["name", "ppid", "create_time"]):
        try:
            if not (p.info["name"] or "").lower().startswith(MINE):
                continue
            if not os.path.normcase(p.exe()).startswith(os.path.dirname(exe) + os.sep):
                continue
            try:
                if psutil.Process(p.info["ppid"]).create_time() <= p.info["create_time"]:
                    continue                                      # 開它的程式還在
            except psutil.NoSuchProcess:
                pass
            p.kill()
            n += 1
        except Exception:
            pass
    if n:
        core.log(f"cpucap: 清掉以前留下來的 FFmpeg {n} 個")
    return n


def start() -> None:
    gen = sys._fs_cpucap_gen = object()                           # 熱更新：舊的那條線自己結束

    def loop():
        try:
            if not getattr(sys, "_fs_swept", False):
                sys._fs_swept = True
                sweep()
        except Exception as e:
            core.log(f"cpucap: {type(e).__name__}")
        while getattr(sys, "_fs_cpucap_gen", None) is gen:
            try:
                tick()
            except Exception:
                pass
            WAKE.wait(3)
            if WAKE.is_set():
                WAKE.clear()
                time.sleep(0.05)
    threading.Thread(target=loop, daemon=True, name="cpucap").start()
