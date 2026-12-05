"""背景小幫手：畫面執行緒不能等硬碟（網路磁碟、睡著的硬碟一等就幾秒到幾分鐘 → 「沒有回應」）.

畫面那邊問「檔案多大、影片多長、硬碟剩多少」時，沒有現成的答案就先回舊的（或預設值），
真正去讀硬碟的事丟給這裡的背景執行緒做，做完下次再問就有了。同一件事排隊中不重複排。
"""
from __future__ import annotations

import queue
import threading

_Q: "queue.Queue" = queue.Queue()
_PEND: set = set()
_L = threading.Lock()
_T = {"th": None}


def on_ui() -> bool:
    return threading.current_thread() is threading.main_thread()


def later(key, fn, *args):
    """排一件背景工作（同一個 key 排隊中就不再排）."""
    with _L:
        if key in _PEND:
            return
        _PEND.add(key)
        # 兩條：一個慢的（網路磁碟睡著要等十幾秒）不會讓其他的小事全部排在它後面
        ths = [t for t in (_T["th"] or []) if t.is_alive()]
        while len(ths) < 2:
            t = threading.Thread(target=_run, daemon=True, name=f"bgwork{len(ths) + 1}")
            t.start()
            ths.append(t)
        _T["th"] = ths
    _Q.put((key, fn, args))


def _run():
    try:
        import core
        core.low_thread_priority()
    except Exception:
        pass
    while True:
        key, fn, args = _Q.get()
        try:
            fn(*args)
        except Exception:
            pass
        finally:
            with _L:
                _PEND.discard(key)
