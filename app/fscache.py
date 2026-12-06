"""檔案資訊快取：同一個檔 30 秒內不再去問硬碟（網路磁碟／睡著的硬碟一問就慢）.
畫面執行緒問的時候：有舊的就先回舊的、背景更新；完全沒問過才真的去問一次."""
from __future__ import annotations

import os
import time

_C: dict = {}
TTL = 30.0


def _now(path):
    try:
        st = os.stat(path)
    except OSError:
        st = None
    if len(_C) > 50000:                              # 💾 開好幾天、看過很多資料夾：太多就整個重來（只是快取）
        _C.clear()
    _C[path] = (time.time(), st)
    return st


_BUSY = {"t": 0.0, "v": True}


def _ttl() -> float:
    """有在轉檔 30 秒；閒著 120 秒（💽 不要一直去問網路磁碟／硬碟：讓它能休眠）."""
    now = time.time()
    if now - _BUSY["t"] > 5:
        _BUSY["t"] = now
        try:
            from PySide6.QtWidgets import QApplication
            q = getattr(QApplication.instance(), "_fs_queue", None)
            _BUSY["v"] = q is None or any(j.status == "running" for j in q.jobs)
        except Exception:
            _BUSY["v"] = True
    return TTL if _BUSY["v"] else 120.0


def stat(path: str):
    """os.stat 的結果，或 None（不存在）."""
    hit = _C.get(path)
    if hit and time.time() - hit[0] < _ttl():
        return hit[1]
    if hit:
        import bgwork
        if bgwork.on_ui():
            bgwork.later(("st", path), _now, path)
            return hit[1]
    return _now(path)


def size(path: str) -> int | None:
    st = stat(path)
    return st.st_size if st else None


def isdir(path) -> bool:
    import stat as _s
    st = stat(str(path))
    return bool(st) and _s.S_ISDIR(st.st_mode)
