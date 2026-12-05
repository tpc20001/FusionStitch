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


def _mem_low(pid: int) -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x0200, False, pid)            # PROCESS_SET_INFORMATION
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


def _tick() -> None:
    import psutil
    me = psutil.Process()
    alive = set()
    for ch in me.children(recursive=True):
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
            _S["n"] += 1
        except Exception:
            pass
    _S["done"] &= alive


def start() -> None:
    if _S["started"]:
        return
    _S["started"] = True
    core.ui_thread_priority()                            # （呼叫的是畫面執行緒）

    def loop():
        while True:
            try:
                if core.cfg("ui_first") is not False:
                    _tick()
            except Exception:
                pass
            time.sleep(3)
    threading.Thread(target=loop, daemon=True, name="prio").start()
