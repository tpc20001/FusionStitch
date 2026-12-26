"""效能（降速）: let conversions run slower so the computer stays smooth for other things.

Modes (settings "pace_mode"):
  full    100%: as fast as possible (default)
  manual  always at pace_pct %
  smart   智慧降速: at pace_pct % while someone is using this computer (keyboard / mouse in the
          last pace_idle_min minutes), back to 100% when nobody is

How: every converting thread works, then rests in proportion (at 60% it rests 0.67 s for every
second of work), so the GPU, CPU and disks all get about that share; the relay copy is limited to a
matching speed; and the program runs at "below normal" priority so the apps you use come first.
Conversion never stops. Jobs that ran slower are not used to learn the normal speed.
"""
from __future__ import annotations

import os
import threading
import time

import core

_tl = threading.local()
_cache = {"t": 0.0, "level": 1.0, "active": False, "prio": None}


def idle_seconds() -> float | None:
    """Seconds since the last keyboard / mouse input on this computer (Windows), else None."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        class LII(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
        li = LII()
        li.cbSize = ctypes.sizeof(LII)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
            return None
        return max(0.0, (ctypes.windll.kernel32.GetTickCount() - li.dwTime) / 1000.0)
    except Exception:
        return None


def state() -> dict:
    """{"mode", "pct", "level" 0.1..1, "active" (someone using the PC), "idle_min"}"""
    now = time.time()
    if now - _cache["t"] < 1.0:
        return dict(_cache["state"])
    mode = str(core.cfg("pace_mode") or "full")
    pct = max(10, min(100, int(core.cfg("pace_pct") or 60)))
    idle_min = float(core.cfg("pace_idle_min") or 3)
    idle = idle_seconds()
    active = idle is not None and idle < idle_min * 60
    if mode == "manual":
        level = pct / 100
    elif mode == "smart":
        level = pct / 100 if active else 1.0
    else:
        level = 1.0
    hs_lv, hs_txt = 1.0, ""
    try:                                   # 🤝 握手（SortCut 也在跑重工作時照分配放慢）
        import hsbridge
        hs_lv = hsbridge.level()
        hs_txt = hsbridge.label()
    except Exception:
        pass
    own = level
    d_lv = dispatch_ = None
    try:                                   # 🚦 效能調度（公版 v3）：照中央的時候用中央分的份量；連不到／沒設定才用握手（保底）
        import dispatch
        dispatch_ = dispatch
        d_lv = dispatch.level()
    except Exception:
        pass
    d_why = ""
    if d_lv is not None:                   # 中央在管：只聽中央的，這邊原本的降速和握手都不算
        own, level = 1.0, 1.0
        hs_lv = d_lv
        d_why = dispatch.why()
        hs_txt = d_why + "（先停著）" if d_why else f"🚦 效能調度：照中央分的份量 {d_lv * 100:.0f}%"
    elif dispatch_ is not None:            # 沒在照中央：使用者按過「繼續」就不聽握手；剛放行的 1 分鐘慢慢加
        if dispatch_.forced():
            hs_lv, hs_txt = 1.0, ""
        r_ = dispatch_.ramp()
        d_why = dispatch_.why()
        if d_why:
            hs_txt = d_why + "（先停著）"
        elif r_ < hs_lv:
            hs_lv, hs_txt = r_, "🚦 剛放行，慢慢加上去"
    level = min(level, hs_lv)
    ui_lv, ui_txt = _ui_guard(now)
    st = {"mode": mode, "pct": pct, "level": min(level, ui_lv), "active": active, "idle_min": idle_min,
          "idle": idle, "own": own, "hs": hs_txt if hs_lv < own - 0.001 or d_why else "", "central": d_lv is not None, "ui": ui_txt, "ui_lv": ui_lv}
    if ui_lv < level - 0.001 and not d_why:
        st["hs"] = ui_txt
    _cache.update(t=now, state=st)
    _priority(False)                       # 整個程式（含畫面）永遠維持一般優先；只有轉檔執行緒和 FFmpeg 調低
    return dict(st)


# 🖱 主程式優先：畫面執行緒延遲變大（轉檔把 CPU／Python 吃滿）→ 轉檔自動讓一下，畫面順了再慢慢放回
UI_SLOW_MS = 250          # 畫面晚 0.25 秒就算不順
UI_STUCK_MS = 1000        # 晚 1 秒以上：讓多一點
_ui = {"lv": 1.0, "t": 0.0, "logged": 0.0}


def _interactive(now: float) -> None:
    """你正在操作 FusionStitch（它在最前面、3 秒內動過鍵盤滑鼠）：Python 換手間隔縮短成 1 ms，
    畫面執行緒更快拿到 Python（按鈕、捲動比較跟手）；不在操作就換回原本的（自動調校的值）."""
    try:
        import sys
        import app_handshake as HS
        idle = idle_seconds()
        on = idle is not None and idle < 3 and HS.foreground_pid() == os.getpid()
        if on and not _ui.get("inter"):
            _ui["inter"], _ui["si"] = True, sys.getswitchinterval()
            sys.setswitchinterval(0.001)
        elif not on and _ui.get("inter"):
            _ui["inter"] = False
            if abs(sys.getswitchinterval() - 0.001) < 1e-6:
                sys.setswitchinterval(_ui.get("si") or 0.002)
    except Exception:
        pass


def _ui_guard(now: float):
    if core.cfg("ui_guard") is False:
        return 1.0, ""
    _interactive(now)
    try:
        import freezewatch
        lag = freezewatch.ui_lag(3.0)
    except Exception:
        return 1.0, ""
    lv, last = _ui["lv"], _ui["t"] or now
    _ui["t"] = now
    if lag >= UI_STUCK_MS:                                         # 卡 1 秒以上：先讓到 35%，還卡就再往下（最低 15%）
        lv = min(lv, 0.35) if lv > 0.35 else max(0.15, lv * 0.75)
    elif lag >= UI_SLOW_MS:
        lv = min(lv, max(0.35, lv - 0.15))
    else:
        lv = min(1.0, lv + 0.05 * max(0.0, now - last))          # 順了：每秒放回 5%
    _ui["lv"] = lv
    if lv < 0.999 and now - _ui["logged"] > 60:
        _ui["logged"] = now
        core.log(f"🖱 主程式畫面延遲 {lag:.0f} ms → 轉檔先讓到 {lv * 100:.0f}%（畫面順了會慢慢放回）", "job_log.txt")
    return lv, (f"🖱 主程式優先：畫面延遲 {lag:.0f} ms → 轉檔讓到 {lv * 100:.0f}%" if lv < 0.999 else "")


def level() -> float:
    return state()["level"]


def _priority(low: bool):
    """Below-normal process priority while slowed down (new ffmpeg processes inherit it)."""
    """（以前放慢時把整個程式降優先，連畫面都一起慢；現在一律維持一般，只把轉檔執行緒和 FFmpeg 調低）"""
    if _cache["prio"] == low or os.name != "nt":
        _cache["prio"] = low
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.SetPriorityClass(k.GetCurrentProcess(), 0x4000 if low else 0x20)   # BELOW_NORMAL / NORMAL
        _cache["prio"] = low
        core.log(f"pace: priority {'below normal' if low else 'normal'}")
    except Exception:
        _cache["prio"] = low


def pace(job=None):
    """Call once per unit of work (a frame) from a working thread: rests in proportion to the work
    done since the last call when slowed down."""
    now = time.time()
    last = getattr(_tl, "last", None)
    _tl.last = now
    if core.cfg("ui_guard") is not False:          # 🖱 主程式「現在」正等著（0.3 秒沒心跳）：馬上讓一下，不等下一秒的判斷
        try:
            import freezewatch
            st_ = getattr(freezewatch, "_LAST_ST", None)
            stall_ = now - st_.get("beat", now) if st_ is not None else 0.0
            if stall_ > 0.2:                           # （V2.88.1：0.3 → 0.2 秒就讓，主程式更跟手）
                time.sleep(min(0.2, stall_ / 3))       # 等越久讓越久（最多 0.2 秒），幾條轉檔一起停，主程式一定拿得到
        except Exception:
            pass
    try:                                           # 🚦 中央叫這個動作先停（或卸載）：停在這一格等，中央不在了馬上放行
        import dispatch
        held = dispatch.wait_while_held(job)
        if held > 0:                               # 停著的時間不是在做事：不算進休息、速度和剩餘時間
            _tl.last = last = time.time()
            now = last
            _shift_clocks(job, held)
    except Exception:
        pass
    lv = level()
    if lv >= 0.999 or last is None:
        return
    if job is not None:
        job.throttled = True
    work = min(5.0, now - last)
    rest = min(3.0, work * (1.0 / lv - 1.0))
    if rest > 0.002:
        time.sleep(rest)
        _tl.last = time.time()


_hold_lock = threading.Lock()


def _shift_clocks(job, held: float):
    """停著的時間從「開始到現在」扣掉（剩餘時間、自動調校的速度才不會算錯）。同一支有好幾條在轉：只扣一次."""
    with _hold_lock:
        now = time.time()
        done = getattr(job, "_hold_end", 0.0) if job is not None else 0.0
        held = min(held, now - done)
        if job is None or held <= 0.5:
            return
        job._hold_end = now
        est = getattr(job, "est", None)
        if est is not None and getattr(est, "t0", None):
            est.t0 += held
            if getattr(est, "finish", None):
                est.finish += held
    try:
        import autotune
        with autotune._L:
            autotune._W["t0"] = min(now, autotune._W["t0"] + held)
    except Exception:
        pass


def copy_rest(nbytes: int, seconds: float):
    """The relay copy: at most ~250 MB/s × level while slowed down."""
    lv = level()
    if lv >= 0.999:
        return
    want = nbytes / max(15e6, 250e6 * lv)
    if want > seconds:
        time.sleep(min(2.0, want - seconds))


def label(st: dict | None = None) -> str:
    st = st or state()
    if st.get("hs"):
        return st["hs"]
    if st.get("central") or st["mode"] == "full":
        return "全速"
    if st["mode"] == "manual":
        return f"降速 {st['pct']}%"
    return f"智慧降速：{'有人在用電腦 → ' + str(st['pct']) + '%' if st['active'] else '沒人在用 → 全速'}"
