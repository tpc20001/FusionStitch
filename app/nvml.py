"""🎮 直接問顯示卡驅動（nvml.dll，nvidia-smi 自己用的就是它）：不用一直開著 nvidia-smi.

欄位名字跟 nvidia-smi 一樣（perf.GPU_FIELDS／GPU_EXTRA），讀不到的那一格是 None。沒有這個檔、打不開 → None，由 perf 改用 nvidia-smi.
兩張卡以上：選名字跟這台代號一樣的（3060 那台就看 3060），沒有就選記憶體最大的.
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading

_L = threading.RLock()
_S: dict = {"lib": None}


class _Mem(ctypes.Structure):
    _fields_ = [("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _Mem2(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint), ("total", ctypes.c_ulonglong), ("reserved", ctypes.c_ulonglong),
                ("free", ctypes.c_ulonglong), ("used", ctypes.c_ulonglong)]


class _Util(ctypes.Structure):
    _fields_ = [("gpu", ctypes.c_uint), ("memory", ctypes.c_uint)]


def _paths():
    p = os.environ.get("FS_NVML")
    if p:
        return [p]
    if sys.platform != "win32":
        return ["libnvidia-ml.so.1"]
    return [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"),
            os.path.join(os.environ.get("ProgramW6432", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvml.dll")]


def _open():
    with _L:
        if _S["lib"] is not None:
            return _S["lib"]
        for p in _paths():
            try:
                lib = ctypes.CDLL(p)
                if lib.nvmlInit_v2() == 0:
                    _S["lib"] = lib
                    return lib
            except (OSError, AttributeError):
                continue
        return None


def close():
    with _L:
        lib, _S["lib"] = _S["lib"], None
        if lib is not None:
            try:
                lib.nvmlShutdown()
            except Exception:
                pass


def _get(lib, fn, h, *pre, t=ctypes.c_uint, extra=None):
    """叫一個「把答案寫進指標」的函式；失敗或沒有這個函式回 None."""
    f = getattr(lib, fn, None)
    if f is None:
        return None
    v = t()
    a = [ctypes.byref(v)] + ([ctypes.byref(extra)] if extra is not None else [])
    return v if f(h, *pre, *a) == 0 else None


def _val(v, k=1.0):
    return None if v is None else float(v.value) / k


def _cards(lib) -> list:
    n = ctypes.c_uint()
    if lib.nvmlDeviceGetCount_v2(ctypes.byref(n)) != 0:
        return []
    out = []
    for i in range(n.value):
        h = ctypes.c_void_p()
        if lib.nvmlDeviceGetHandleByIndex_v2(ctypes.c_uint(i), ctypes.byref(h)) != 0:
            continue
        b = ctypes.create_string_buffer(96)
        lib.nvmlDeviceGetName(h, b, ctypes.c_uint(96))
        m = _get(lib, "nvmlDeviceGetMemoryInfo", h, t=_Mem)
        ub = ctypes.create_string_buffer(96)
        f = getattr(lib, "nvmlDeviceGetUUID", None)
        if f is not None:
            f(h, ub, ctypes.c_uint(96))
        out.append({"h": h, "uuid": ub.value.decode("ascii", "ignore"), "name": b.value.decode("utf-8", "ignore"), "total": m.total if m else 0})
    return out


def names() -> list:
    with _L:
        lib = _open()
        return [c["name"] for c in _cards(lib)] if lib else []


def pick(cards: list, machine: str = ""):
    """看哪一張."""
    same = [c for c in cards if machine and machine in c["name"]]
    return max(same or cards, key=lambda c: c["total"]) if cards else None


def read(machine: str = "") -> dict | None:
    """現在的數字；問不到回 None（驅動剛更新、顯示卡重設的時候，下一次會重新打開）."""
    with _L:
        lib = _open()
        if lib is None:
            return None
        c = pick(_cards(lib), machine)
        u = _get(lib, "nvmlDeviceGetUtilizationRates", c["h"], t=_Util) if c else None
        if u is None:
            close()
            return None
        h, us = c["h"], ctypes.c_uint()
        m2 = _Mem2()
        m2.version = ctypes.sizeof(_Mem2) | (2 << 24)
        f2 = getattr(lib, "nvmlDeviceGetMemoryInfo_v2", None)
        mem = m2 if f2 is not None and f2(h, ctypes.byref(m2)) == 0 else _get(lib, "nvmlDeviceGetMemoryInfo", h, t=_Mem)
        ps = _get(lib, "nvmlDeviceGetPerformanceState", h, t=ctypes.c_int)
        tr = _get(lib, "nvmlDeviceGetCurrentClocksThrottleReasons", h, t=ctypes.c_ulonglong)
        zero = ctypes.c_int(0)
        return {"name": c["name"], "gpu": float(u.gpu),
                "enc": _val(_get(lib, "nvmlDeviceGetEncoderUtilization", h, extra=us)),
                "dec": _val(_get(lib, "nvmlDeviceGetDecoderUtilization", h, extra=us)),
                "temp": _val(_get(lib, "nvmlDeviceGetTemperature", h, zero)),
                "power": _val(_get(lib, "nvmlDeviceGetPowerUsage", h), 1000),
                "power_limit": _val(_get(lib, "nvmlDeviceGetPowerManagementLimit", h), 1000),
                "mem_used": mem.used / 1048576 if mem else None, "mem_total": mem.total / 1048576 if mem else None,
                "fan": _val(_get(lib, "nvmlDeviceGetFanSpeed", h)),
                "clock": _val(_get(lib, "nvmlDeviceGetClockInfo", h, zero)),
                "clock_max": _val(_get(lib, "nvmlDeviceGetMaxClockInfo", h, zero)),
                "pstate": f"P{ps.value}" if ps is not None and 0 <= ps.value < 16 else "", "tr": tr.value if tr is not None else None}


def pin(machine: str = "") -> str:
    """兩張卡以上：讓之後開的 FFmpeg（解碼、壓縮）固定用跟這台同名的那張，不會跑到另一張去. 回用哪一張（不用動回空字串）."""
    if os.environ.get("CUDA_VISIBLE_DEVICES"):
        return ""
    with _L:
        lib = _open()
        cs = _cards(lib) if lib else []
    same = [c for c in cs if machine and machine in c["name"]]
    if len(cs) < 2 or len(same) != 1 or not same[0]["uuid"].startswith("GPU-"):
        return ""
    os.environ["CUDA_VISIBLE_DEVICES"] = same[0]["uuid"]
    return same[0]["name"]


def which_machine() -> str:
    """這台是哪一台（跟公版客戶端 which_machine 一樣的規則），不用開 nvidia-smi；看不出來回空字串."""
    import re
    import sched_client as SC
    for n in re.findall(r"(?:RTX|GTX)\s*(\d{4})", "\n".join(names()), re.I):
        if n in SC.COLORS:
            return n
    import socket
    return SC.MACHINES.get(socket.gethostname().upper(), "")
