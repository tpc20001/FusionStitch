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


def start():
    from PySide6.QtCore import QTimer
    app, st = _st()
    st["gen"] += 1
    g = st["gen"]
    if st.get("timer") is None:
        t = QTimer(app)
        t.setInterval(500)
        t.timeout.connect(lambda: st.__setitem__("beat", time.time()))
        t.start()
        st["timer"] = t
    st["beat"] = time.time()
    threading.Thread(target=_watch, args=(st, g), daemon=True, name="freezewatch").start()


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


def _watch(st, g):
    stuck = 0.0
    while st.get("gen") == g:
        time.sleep(1.0)
        d = time.time() - st["beat"]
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
        elif d < 2 and stuck:
            core.log(f"恢復了，總共卡了 {time.time() - stuck:.0f} 秒", "freeze_log.txt")
            stuck = 0.0
