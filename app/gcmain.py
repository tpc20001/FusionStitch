"""🛟 Python 整理記憶體（gc）只在畫面執行緒做.

PySide6 的視窗物件如果剛好在「背景執行緒」被 gc 收掉，Qt 會在錯的執行緒刪掉它 → 程式偶爾整個掛掉
（0xC0000005／0xC0000409，雲端自我測試、熱更新時看得到）。所以把自動 gc 關掉，改成畫面執行緒每 0.5 秒看一次
要不要收（跟 Python 原本的門檻一樣：第 0 代 700 個、第 1 代 10 次、第 2 代 10 次），一定在畫面執行緒收。
背景執行緒照樣用 reference counting 立刻釋放一般物件，只有「互相指來指去」的那種垃圾等畫面執行緒收。
"""
from __future__ import annotations

import gc

_T = {"n1": 0, "n2": 0}


def _tick():
    try:
        c0 = gc.get_count()[0]
        t0, t1, t2 = gc.get_threshold()
        if c0 < (t0 or 700):
            return
        _T["n1"] += 1
        if _T["n1"] >= (t1 or 10):
            _T["n1"] = 0
            _T["n2"] += 1
            if _T["n2"] >= (t2 or 10):
                _T["n2"] = 0
                gc.collect(2)
            else:
                gc.collect(1)
        else:
            gc.collect(0)
    except Exception:
        pass


def start(app):
    """在畫面執行緒叫（開程式、熱更新都叫：舊的計時器先停掉）."""
    from PySide6.QtCore import QTimer
    old = getattr(app, "_fs_gc_timer", None)
    if old is not None:
        try:
            old.stop()
            old.deleteLater()
        except Exception:
            pass
    gc.disable()
    t = QTimer(app)
    t.setInterval(500)
    t.timeout.connect(_tick)
    t.start()
    app._fs_gc_timer = t
