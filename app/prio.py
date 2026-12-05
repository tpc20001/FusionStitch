"""🖱 主程式優先：轉檔用的 FFmpeg 不跟你搶硬碟和記憶體.

* CPU：FFmpeg 開的時候就是「低於一般」（ffm.NO_WINDOW），轉檔執行緒也調低一級，畫面執行緒調高一級。
* 硬碟：每 3 秒把還沒調過的 FFmpeg 子程式的 I/O 優先權調成「低」——你開檔案、存檔、看影片時硬碟先給你；
  沒人搶的時候低優先的 I/O 一樣全速。
* 記憶體：FFmpeg 的記憶體優先權調低，記憶體吃緊時 Windows 先把它的分頁換出去，不是你在用的程式。
安全：只動這個程式自己開的 FFmpeg／FFprobe；任何一步失敗就算了（不影響轉檔）。設定 ui_first=False 全關。
"""
from __future__ import annotations

import sys
import threading
import time

import core

_S = {"started": False, "done": set(), "n": 0}
_K: dict = {}


def _k32():
    """自己的一份 kernel32（參數型別都寫清楚：64 位元的 handle 不會被截成 32 位元；也不改到別人共用的 ctypes.windll）."""
    if "k" not in _K:
        import ctypes
        from ctypes import wintypes as W
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
        k.OpenProcess.restype = W.HANDLE
        k.CloseHandle.argtypes = [W.HANDLE]
        k.CloseHandle.restype = W.BOOL
        k.GetCurrentProcess.argtypes = []
        k.GetCurrentProcess.restype = W.HANDLE
        k.SetProcessInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]
        k.SetProcessInformation.restype = W.BOOL
        _K["k"] = k
    return _K["k"]


def _mem_low(pid: int) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k = _k32()
        h = k.OpenProcess(0x0200, False, int(pid))       # PROCESS_SET_INFORMATION
        if not h:
            return
        try:
            class MPI(ctypes.Structure):
                _fields_ = [("MemoryPriority", wintypes.ULONG)]
            info = MPI(2)                                # MEMORY_PRIORITY_LOW
            k.SetProcessInformation(h, 0, ctypes.byref(info), ctypes.sizeof(info))   # ProcessMemoryPriority
        finally:
            k.CloseHandle(h)
    except Exception:
        pass


def _gpu_low(pid: int | None = None) -> bool:
    """顯示卡排程優先權「低於一般」（D3DKMTSetProcessSchedulingPriorityClass）：
    你在看影片、用別的程式時，Windows 先排它們用顯示卡（桌面不卡）；沒人搶時一樣全速."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        k = _k32()
        g = ctypes.WinDLL("gdi32")
        fn = g.D3DKMTSetProcessSchedulingPriorityClass
        fn.argtypes = [ctypes.c_void_p, ctypes.c_int]
        fn.restype = ctypes.c_long
        h = k.GetCurrentProcess() if pid is None else k.OpenProcess(0x0200 | 0x0400, False, int(pid))
        if not h:
            return False
        try:
            return fn(h, 1) == 0                         # D3DKMT_SCHEDULINGPRIORITYCLASS_BELOW_NORMAL
        finally:
            if pid is not None:
                k.CloseHandle(h)
    except Exception:
        return False


_ECO: dict = {}          # pid → 現在是不是省電模式


def _eco(pid: int, on: bool) -> bool:
    """Windows 11「效率模式」（EcoQoS）：這個程式排到省電核心（i9 筆電的 E 核）、不搶你在用的 P 核.
    你在用電腦才開；沒人用就關（全速）."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class PTS(ctypes.Structure):
            _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]
        k = _k32()
        h = k.OpenProcess(0x0200, False, int(pid))       # PROCESS_SET_INFORMATION
        if not h:
            return False
        try:
            st = PTS(1, 1, 1 if on else 0)               # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
            return bool(k.SetProcessInformation(h, 4, ctypes.byref(st), ctypes.sizeof(st)))
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


def _user_active() -> bool:
    try:
        import pace
        st = pace._cache.get("state") or {}
        if st:
            return bool(st.get("active"))
        idle = pace.idle_seconds()
        return idle is not None and idle < 120
    except Exception:
        return False


def _tick() -> None:
    import psutil
    me = psutil.Process()
    alive = set()
    for ch in core.children():
        alive.add(ch.pid)
        if ch.pid in _S["done"]:
            continue
        _S["done"].add(ch.pid)
        try:
            if not ch.name().lower().startswith(("ffmpeg", "ffprobe")):
                continue
            if sys.platform == "win32":
                ch.ionice(psutil.IOPRIO_LOW)
            _mem_low(ch.pid)
            if core.cfg("gpu_low") is not False:
                _gpu_low(ch.pid)
            _S["n"] += 1
        except Exception:
            pass
    _S["done"] &= alive
    if core.cfg("eco_when_active") is not False:      # 你在用電腦：FFmpeg 排到省電核心；沒在用：全速
        want = _user_active()
        for ch in core.children():
            try:
                if ch.pid in alive and _ECO.get(ch.pid) != want and ch.name().lower().startswith("ffmpeg"):
                    if _eco(ch.pid, want) or not want:
                        _ECO[ch.pid] = want
            except Exception:
                pass
    for pid in [p for p in _ECO if p not in alive]:
        _ECO.pop(pid, None)


def start() -> None:
    if _S["started"]:
        return
    _S["started"] = True
    core.ui_thread_priority()                            # （呼叫的是畫面執行緒）
    if core.cfg("ui_first") is not False and core.cfg("gpu_low") is not False:
        ok = _gpu_low()                                  # 這個程式（拼接用的顯示卡）也排在你在用的程式後面
        core.log(f"prio: 顯示卡排程優先權 低於一般 {'✓' if ok else '（這台不支援，略過）'}")

    def loop():
        while True:
            try:
                if core.cfg("ui_first") is not False:
                    _tick()
            except Exception:
                pass
            time.sleep(3)
    threading.Thread(target=loop, daemon=True, name="prio").start()
