"""🧊 主程式卡住偵測：畫面執行緒超過 4 秒沒動，就把它（和其他執行緒）當下在做什麼記到 LOG\\freeze_log.txt.

畫面執行緒每 0.5 秒拍一下心跳；背景執行緒每秒看一次。卡住時只記一次（同一次卡住不重複記），
恢復時記下總共卡了幾秒。之後把 freeze_log.txt 傳過來，就知道是哪一行讓畫面卡住。
熱更新安全：狀態掛在 QApplication 上，換新程式碼時舊的監看執行緒會自己停。
"""
from __future__ import annotations

import sys
import threading
import time
import traceback

import core

GEN = 1
STALL = 4.0


def _st():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    st = getattr(app, "_fs_freeze", None)
    if st is None:
        st = {"beat": time.time(), "gen": 0, "main": threading.main_thread().ident, "timer": None}
        app._fs_freeze = st
    return app, st


TICK = 0.1            # 量畫面順不順：每 0.1 秒拍一下，晚了多少就是「畫面延遲」


def _beat(st):
    now = time.perf_counter()
    last = st.get("pc")
    st["pc"] = now
    st["beat"] = time.time()
    if last is not None:
        lag = max(0.0, (now - last) - TICK) * 1000.0
        h = st.setdefault("lags", [])
        h.append((st["beat"], lag))
        if len(h) > 200:
            del h[:100]


def ui_lag(window: float = 5.0) -> float:
    """最近 window 秒畫面執行緒最慢晚了幾毫秒（主程式順不順；卡住中的話＝已經卡多久）."""
    try:
        _app, st = _st()
    except Exception:
        return 0.0
    now = time.time()
    cur = (now - st.get("beat", now)) * 1000.0 - TICK * 1000.0      # 現在正卡著
    xs = [lag for t, lag in list(st.get("lags", [])) if now - t <= window]
    return max([cur] + xs) if xs else max(0.0, cur)


_LAST_ST = None          # （給 pace 快速看心跳用：不用每次去拿 QApplication）


def start():
    global _LAST_ST
    from PySide6.QtCore import QTimer
    app, st = _st()
    _LAST_ST = st
    st["gen"] += 1
    g = st["gen"]
    if st.get("timer") is None or st.get("tick") != TICK:
        if st.get("timer") is not None:
            try:
                st["timer"].stop()
            except Exception:
                pass
        t = QTimer(app)
        t.setTimerType(Qt_precise())
        t.setInterval(int(TICK * 1000))
        t.timeout.connect(lambda: _beat(st))
        t.start()
        st["timer"], st["tick"] = t, TICK
    st["beat"] = time.time()
    gc_unwatch()                                       # （V2.87.4 的 gc 計時在 CI 會讓程式直接掛掉：先拿掉）
    threading.Thread(target=_watch, args=(st, g), daemon=True, name="freezewatch").start()


def Qt_precise():
    from PySide6.QtCore import Qt
    return Qt.PreciseTimer


def _stacks(main_id) -> str:
    fr = sys._current_frames()
    names = {t.ident: t.name for t in threading.enumerate()}
    out = []
    m = fr.get(main_id)
    if m is not None:
        out.append("=== 畫面執行緒（卡住的這個）===\n" + "".join(traceback.format_stack(m)[-14:]))
    for tid, f in fr.items():
        if tid == main_id or names.get(tid) == "freezewatch":
            continue
        st = traceback.extract_stack(f)
        top = st[-1] if st else None
        if top:
            out.append(f"--- {names.get(tid, tid)}: {top.filename.split(chr(92))[-1].split('/')[-1]}:{top.lineno} {top.name}()")
    return "\n".join(out)


SLOW = 0.5                # 畫面慢超過 0.5 秒：記下畫面執行緒當下在哪一行（累計，每 5 分鐘寫一次前幾名）
_HOT: dict = {}


def _where(main_id) -> str:
    f = sys._current_frames().get(main_id)
    if f is None:
        return ""
    st = traceback.extract_stack(f)
    own = [x for x in st if "site-packages" not in x.filename and "PySide6" not in x.filename]
    pick = own[-3:] if own else st[-2:]
    return " ← ".join(f"{x.filename.split(chr(92))[-1].split('/')[-1]}:{x.lineno} {x.name}" for x in reversed(pick))


_HOT2: dict = {}
_IDLE_FN = ("wait", "sleep", "select", "accept", "get", "_wait_for_tstate_lock", "readinto", "read", "recv", "_recv",
            "serve_forever", "_watch", "loop", "_loop", "join", "acquire", "poll", "_peek_wait")


def _others(main_id) -> list:
    """別的執行緒（不是在等、不是在睡的）現在在哪一行."""
    out = []
    names = {t.ident: t.name for t in threading.enumerate()}
    for tid, f in sys._current_frames().items():
        if tid == main_id or names.get(tid) in ("freezewatch", "prio", "perfprobe"):
            continue
        if f.f_code.co_name in _IDLE_FN:
            continue
        fn = f.f_code.co_filename.split(chr(92))[-1].split("/")[-1]
        out.append(f"{fn}:{f.f_lineno} {f.f_code.co_name}（{(names.get(tid) or '')[:16]}）")
    return out


# 🗑 Python 自己整理記憶體（gc）停多久：畫面執行緒上一次停超過 50 ms 就記（累計，跟慢的地方一起寫）
_GC = {"t0": 0.0, "n": 0, "sum": 0.0, "max": 0.0}


def _gc_cb(phase, info):
    try:
        if threading.current_thread() is not threading.main_thread() or info.get("generation") != 2:
            return
        if phase == "start":
            _GC["t0"] = time.perf_counter()
        elif _GC["t0"]:
            d = time.perf_counter() - _GC["t0"]
            _GC["t0"] = 0.0
            if d >= 0.05:
                _GC["n"] += 1
                _GC["sum"] += d
                _GC["max"] = max(_GC["max"], d)
    except Exception:
        pass


def gc_watch():
    import gc
    for cb in [c for c in gc.callbacks if getattr(c, "__name__", "") == "_gc_cb"]:   # 熱更新：拿掉舊版的
        gc.callbacks.remove(cb)
    gc.callbacks.append(_gc_cb)


def gc_unwatch():
    import gc
    for cb in [c for c in gc.callbacks if getattr(c, "__name__", "") == "_gc_cb"]:
        gc.callbacks.remove(cb)


def hot_spots(n: int = 6) -> list:
    return sorted(_HOT.items(), key=lambda x: -x[1])[:n]


def _watch(st, g):
    stuck = 0.0
    last_rep = time.time()
    k = 0
    while st.get("gen") == g:
        time.sleep(0.25)
        d = time.time() - st["beat"]
        if d > SLOW:                                       # 🖱 畫面慢的地方（比卡住更細：0.5 秒以上就記）
            try:
                w = _where(st["main"])
                if w:
                    _HOT[w] = _HOT.get(w, 0.0) + 0.25
                for w2 in _others(st["main"]):             # 同一時間別的執行緒在哪（佔著 Python 鎖的多半在這裡面）
                    _HOT2[w2] = _HOT2.get(w2, 0.0) + 0.25
            except Exception:
                pass
        if time.time() - last_rep > 300 and (_HOT or _GC["n"]):
            last_rep = time.time()
            try:
                gct = (f"\n  🗑 整理記憶體（gc）停了 {_GC['n']} 次、共 {_GC['sum']:.2f} 秒、最久 {_GC['max'] * 1000:.0f} ms"
                       if _GC["n"] else "")
                core.log("🖱 這 5 分鐘畫面慢的地方（累計秒數）：\n" + "\n".join(f"  {v:.1f} 秒  {w}" for w, v in hot_spots())
                         + "\n  同時別的執行緒在：\n" + "\n".join(f"  {v:.1f} 秒  {w}" for w, v in
                                                          sorted(_HOT2.items(), key=lambda x: -x[1])[:8]) + gct,
                         "freeze_log.txt")
            except Exception:
                pass
            _GC.update(n=0, sum=0.0, max=0.0)
            _HOT.clear()
            _HOT2.clear()
        k += 1
        if k % 4:
            continue
        if d > STALL and not stuck:
            stuck = st["beat"]
            try:
                core.log(f"畫面卡住 {d:.0f} 秒，當下：\n{_stacks(st['main'])}", "freeze_log.txt")
            except Exception:
                pass
        elif d > 20 and stuck and int(d) % 30 == 0:
            try:
                core.log(f"還卡著（{d:.0f} 秒）：\n{_stacks(st['main'])}", "freeze_log.txt")
            except Exception:
                pass
            _auto_restart(d)
        elif d < 2 and stuck:
            core.log(f"恢復了，總共卡了 {time.time() - stuck:.0f} 秒", "freeze_log.txt")
            stuck = 0.0


def _auto_restart(d: float):
    """🔄 主程式整個卡住超過 auto_restart_min 分鐘（預設 5）：自動存佇列、重新開程式（轉到一半的從中斷處繼續）.
    半小時內最多一次（避免一直重開）；只有 EXE 版才做；設定 auto_restart_min=0 關掉."""
    try:
        import sys
        lim = float(core.cfg("auto_restart_min") if core.cfg("auto_restart_min") is not None else 5) * 60
        if lim <= 0 or d < lim or not getattr(sys, "frozen", False):
            return
        last = float(core.cfg("last_auto_restart") or 0)
        if time.time() - last < 1800:
            return
        core.set_cfg("last_auto_restart", time.time())
        core.log(f"🔄 主程式卡住 {d / 60:.1f} 分鐘：自動重新開程式（佇列已存，轉到一半的會從中斷處繼續）", "freeze_log.txt")
        import webpc
        webpc.restart_app()
    except Exception as e:
        try:
            core.log(f"auto restart: {e}", "freeze_log.txt")
        except Exception:
            pass


def stuck_info() -> dict:
    """主程式畫面現在卡了幾秒、卡在哪一行（給手機看：主程式卡住時手機會跳出提示）."""
    st = _LAST_ST
    if st is None:
        return {"sec": 0}
    d = time.time() - st.get("beat", time.time())
    if d < 3:
        return {"sec": 0}
    try:
        w = _where(st["main"])
    except Exception:
        w = ""
    try:                                               # 幾秒後會自動重開（0＝不會）
        import sys
        lim = float(core.cfg("auto_restart_min") if core.cfg("auto_restart_min") is not None else 5) * 60
        auto = max(0, round(lim - d)) if lim > 0 and getattr(sys, "frozen", False) and \
            time.time() - float(core.cfg("last_auto_restart") or 0) >= 1800 else None
    except Exception:
        auto = None
    return {"sec": round(d), "where": w, "auto_in": auto}
