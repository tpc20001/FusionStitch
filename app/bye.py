"""🌙 共用規則 8：Windows 要關機、重開、登出時，自己乖乖收工.

起因：Windows 正在關的時候還去開 PowerShell、cmd、nvidia-smi 這類小程式，會開不起來，跳「應用程式錯誤 0xc0000142」.

* 聽通知：自己開一個看不見的小視窗、放在自己的執行緒，收 WM_QUERYENDSESSION／WM_ENDSESSION（畫面正在忙也收得到）；
  Qt 的 commitDataRequest 也接著；另外每次要開程式前再問一次 Windows「是不是正在關」（漏收通知也擋得到）.
* 唯一的門：整套開外部程式都會經過 subprocess.Popen → 在那裡擋，不用一個一個計時器去停；熱更新前的舊迴圈也擋得到.
* 收到「要關了」：不開新程式、轉檔停在做好的那一段、佇列存檔。「確定關」：等轉檔收尾（最多 3 秒）、結束還開著的子程式、自己結束.
* 有人取消關機：自己接著做，不用重開。不擋 Windows 關機（一律回「可以」）.
* 最後一道保險：SetErrorMode。剛好在通知前一瞬間開的子程式就算開不起來，也只是結束，不跳視窗（子程式會繼承這個設定）.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time

import core

WM_DESTROY, WM_QUERY, WM_END = 0x0002, 0x0011, 0x0016
SM_SHUTTINGDOWN = 0x2000
CANCEL_S = 90.0                    # 說要關、卻這麼久沒下文，Windows 也說沒有在關 → 當作取消了
MSG = "🌙 電腦要關機：停在這裡，開機後從中斷處繼續"


class ShuttingDown(OSError):
    """Windows 正在關機：不開新的程式."""


def _st() -> dict:
    """狀態記在 sys：熱更新換模組也是同一份（新舊模組看到的一樣）."""
    return sys.__dict__.setdefault("_fs_bye", {"t": 0.0, "end": False, "snap": {}, "stopped": 0, "ev": threading.Event(),
                                               "lock": threading.RLock(), "hwnd": 0})


def _os_down() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        return bool(ctypes.WinDLL("user32").GetSystemMetrics(SM_SHUTTINGDOWN))
    except Exception:
        return False


def going() -> bool:
    """Windows 正在關機／重開／登出."""
    return bool(_st()["t"])


# ---------------------------------------------------------------- 門：開外部程式都要過這裡
def _gate() -> bool:
    if going():
        return True
    if _os_down():
        begin("Windows 正在關")
        return True
    return False


def _install_gate():
    P = subprocess.Popen
    sys._fs_bye_gate = _gate                                      # 熱更新：門只裝一次，問的是最新的模組
    if getattr(P.__init__, "_fs_bye", False):
        return
    orig = P.__init__

    def __init__(self, *a, **k):
        try:
            shut = sys._fs_bye_gate()
        except Exception:
            shut = False
        if shut:
            _st()["stopped"] += 1
            raise ShuttingDown("Windows 正在關機，不開新的程式")
        orig(self, *a, **k)
    __init__._fs_bye = True
    P.__init__ = __init__


def _quiet_errors():
    if sys.platform != "win32":
        return
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.SetErrorMode(k.GetErrorMode() | 0x0001)                # SEM_FAILCRITICALERRORS
    except Exception:
        pass


# ---------------------------------------------------------------- 收工／取消
def _queue():
    try:
        from PySide6.QtWidgets import QApplication
        return getattr(QApplication.instance(), "_fs_queue", None)
    except Exception:
        return None


def begin(why: str = ""):
    """要關了：馬上不准再開新程式；存檔和停轉檔放背景做（通知要馬上回，不能讓 Windows 等）."""
    s = _st()
    with s["lock"]:
        if s["t"]:
            return
        s["t"] = time.time()
        s["stopped"] = 0
        s["ev"] = threading.Event()
        q = _queue()
        s["snap"] = {j.id: j.status for j in list(getattr(q, "jobs", []) or [])}
    threading.Thread(target=_wrap_up, args=(why, s["t"], s["ev"]), daemon=True, name="bye").start()


def _wrap_up(why, tok, ev):
    try:
        core.log(f"🌙 {why or '要關機'}：不再開新的程式，轉檔停在做好的地方")
        q = _queue()
        if q is not None:
            for j in list(q.jobs):
                if j.status == "running" and not j.cancel and not j.pause:
                    j.dispatch_paused = j.bye_stop = True         # 不算失敗、不算使用者暫停
                    j.pause = True
            q._save_now()
        try:
            from PySide6.QtWidgets import QApplication
            p = getattr(QApplication.instance(), "_fs_perf", None)
            sm = getattr(p, "_gpu_proc", None)
            if sm is not None:
                sm.kill()
        except Exception:
            pass
        _flush()
    except Exception as e:
        core.log(f"bye: {type(e).__name__} {e}")
    finally:
        ev.set()
    while _st()["t"] == tok and not _st()["end"]:                 # 取消了卻沒收到通知：自己恢復
        time.sleep(1)
        if time.time() - tok > CANCEL_S and not _os_down():
            undo("等不到關機")


def undo(why: str = "取消了"):
    """有人取消關機：接著做."""
    s = _st()
    with s["lock"]:
        if not s["t"] or s["end"]:
            return
        s["t"], s["snap"] = 0.0, {}
    core.log(f"🌙 關機{why}：接著做（中間擋下 {s['stopped']} 次開程式）")
    q = _queue()
    if q is not None:
        for j in list(q.jobs):
            if j.status == "queued" and j.message == MSG:         # 還在停的路上的：停好會自己放回排隊
                j.message = "等待中（會從中斷處繼續）"
        with q.cv:
            q.cv.notify_all()


def _flush():
    for fn in (core.settings_flush, core.log_flush):
        try:
            fn()
        except Exception:
            pass
    try:
        import projects
        projects.flush()
    except Exception:
        pass


def finish(wait_s: float = 3.0):
    """確定關了：等轉檔停好、存檔，把還開著的子程式結束."""
    begin("確定關機")
    s = _st()
    s["end"] = True
    t0 = time.time()
    s["ev"].wait(wait_s)
    q = _queue()
    while time.time() - t0 < wait_s and any(j.status == "running" for j in list(getattr(q, "jobs", []) or [])):
        time.sleep(0.05)
    try:
        ps = core.children(0)
        for p in ps:
            try:
                p.kill()
            except Exception:
                pass
        n = len(ps)
    except Exception:
        n = 0
    core.log(f"🌙 收工：{time.time() - t0:.1f} 秒，結束 {n} 個子程式，擋下 {s['stopped']} 次開程式")
    if q is not None:
        try:
            q._save_now()
        except Exception:
            pass
    _flush()


def _exit():
    try:
        import faulthandler
        faulthandler.disable()                                    # 正常關機，不要記成當掉
    except Exception:
        pass
    os._exit(0)


def saved(job_id, d: dict) -> dict:
    """佇列存檔時問：關機當下在轉的（子程式被 Windows 收掉而出錯的）存成排隊，不存成失敗."""
    s = _st()
    was = s["snap"].get(job_id) if s["t"] else None
    if (was == "running" and d.get("status") != "done") or (was == "queued" and d.get("status") in ("running", "error")):
        d = {**d, "status": "queued", "message": MSG, "pause_by": "", "pause_t": 0, "fail_t": 0}
    return d


# ---------------------------------------------------------------- 看不見的小視窗
def on_msg(msg: int, wp: int) -> int | None:
    """回值＝回給 Windows 的答案；None＝不管."""
    if msg == WM_QUERY:
        begin("Windows 說要關機或登出")
        return 1                                                  # 不擋關機
    if msg == WM_END:
        if wp:
            finish()
            sys.__dict__.get("_fs_bye_exit", _exit)()
        else:
            undo()
        return 0
    return None


def _window():
    import ctypes
    from ctypes import wintypes as W
    u = ctypes.WinDLL("user32", use_last_error=True)
    k = ctypes.WinDLL("kernel32")
    LRESULT = ctypes.c_ssize_t
    PROC = ctypes.WINFUNCTYPE(LRESULT, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

    class WC(ctypes.Structure):
        _fields_ = [("style", W.UINT), ("proc", PROC), ("a", ctypes.c_int), ("b", ctypes.c_int), ("inst", W.HINSTANCE),
                    ("icon", W.HANDLE), ("cur", W.HANDLE), ("bg", W.HANDLE), ("menu", W.LPCWSTR), ("name", W.LPCWSTR)]
    u.DefWindowProcW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    u.DefWindowProcW.restype = LRESULT
    u.CreateWindowExW.argtypes = [W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD] + [ctypes.c_int] * 4 + [W.HWND, W.HANDLE, W.HINSTANCE, ctypes.c_void_p]
    u.CreateWindowExW.restype = W.HWND
    u.GetMessageW.argtypes = [ctypes.POINTER(W.MSG), W.HWND, W.UINT, W.UINT]
    u.DispatchMessageW.argtypes = [ctypes.POINTER(W.MSG)]
    u.DispatchMessageW.restype = LRESULT
    k.GetModuleHandleW.argtypes = [W.LPCWSTR]
    k.GetModuleHandleW.restype = W.HMODULE

    def proc(h, m, w, l):
        if m in (WM_QUERY, WM_END):
            try:
                r = sys._fs_bye_msg(m, w)                         # 每次都問最新的模組（熱更新後不用重建視窗）
                if r is not None:
                    return r
            except Exception:
                return 1 if m == WM_QUERY else 0
        return u.DefWindowProcW(h, m, w, l)
    cb = PROC(proc)
    inst = k.GetModuleHandleW(None)
    wc = WC(0, cb, 0, 0, inst, None, None, None, None, "FusionStitchBye")
    if not u.RegisterClassW(ctypes.byref(wc)) and ctypes.get_last_error() != 1410:
        raise ctypes.WinError(ctypes.get_last_error())
    h = u.CreateWindowExW(0x80, "FusionStitchBye", "FusionStitch", 0x80000000, 0, 0, 0, 0, None, None, inst, None)   # 一般的頂層視窗（訊息專用視窗收不到廣播）
    if not h:
        raise ctypes.WinError(ctypes.get_last_error())
    _st()["hwnd"] = int(h)
    core.log("🌙 關機通知：聽著（Windows 要關機時會自己收工）")
    m = W.MSG()
    while u.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
        u.DispatchMessageW(ctypes.byref(m))
    _st()["hwnd"] = 0


def start():
    """畫面執行緒叫（開程式、熱更新都會叫到）."""
    _quiet_errors()
    _install_gate()
    sys._fs_bye_msg = on_msg
    try:
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and not getattr(app, "_fs_bye_qt", False):
            app.commitDataRequest.connect(lambda *_: sys._fs_bye_msg(WM_QUERY, 0))
            app._fs_bye_qt = True
    except Exception as e:
        core.log(f"bye qt: {type(e).__name__}")
    if sys.platform == "win32" and not any(t.name == "bye-window" for t in threading.enumerate()):
        def run():
            try:
                _window()
            except Exception as e:
                core.log(f"🌙 關機通知：小視窗開不起來（{type(e).__name__} {e}），改用 Qt 的通知")
        threading.Thread(target=run, daemon=True, name="bye-window").start()
