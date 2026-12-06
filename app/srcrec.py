"""🤝 共用轉檔紀錄：放在素材資料夾（日期那一層）裡的「FusionStitch_轉檔紀錄.json」.

兩台（或更多）電腦讀同一個區網資料夾時，哪一支轉過、在哪台轉的，大家都看得到。
  • 轉好一支 → 寫進它所在素材資料夾的紀錄檔（資料夾改名 -FS DONE 時紀錄跟著走）。
  • 用舊方法（這台的轉檔紀錄、成品資料夾）認出「轉過」的 → 也順手補寫進去，別台就知道了。
  • 認同一支：前鏡頭檔名（GPFR5976.MP4）＋檔案大小。紀錄是一個資料夾一份，
    所以不同年份、不同資料夾剛好同號（GoPro 流水號亂跳）也不會搞混；檔案大小不一樣就當作不同的影片。
"""
from __future__ import annotations

import json
import os
import re
import socket
import threading
import time

import core

NAME = "FusionStitch_轉檔紀錄.json"
SUB_RE = re.compile(r"^\d{3}G[A-Z]{4}$", re.I)        # 100GFRNT、100GBACK
_C: dict = {}                                          # top -> (讀的時間, mtime, entries)
_PEND: dict = {}                                       # top -> {key: entry}
_LOCK = threading.Lock()
_T = {"timer": None}
_SZ: dict = {}                                         # 檔案大小快取（網路磁碟上每次問很慢）


def pc() -> str:
    return (os.environ.get("COMPUTERNAME") or socket.gethostname() or "PC").strip()


def top_of_clip(c: dict) -> str:
    fs = c.get("front") or []
    if not fs:
        return ""
    d = os.path.dirname(os.path.normpath(fs[0]))
    if SUB_RE.match(os.path.basename(d)):
        d = os.path.dirname(d)
    return d


def key(c: dict) -> str:
    fs = c.get("front") or []
    if not fs:
        return ""
    h = _SZ.get(fs[0])
    if h and time.time() - h[0] < 120:
        sz = h[1]
    else:
        try:
            sz = os.path.getsize(fs[0])
        except OSError:
            return ""
        _SZ[fs[0]] = (time.time(), sz)
    return f"{os.path.basename(fs[0]).upper()}|{sz}"


def load(top: str) -> dict:
    """這個資料夾的紀錄 {key: entry}（10 秒內不重讀；檔案有改才重讀）."""
    if not top:
        return {}
    p = os.path.join(top, NAME)
    now = time.time()
    c = _C.get(top)
    if c and now - c[0] < 10:
        return c[2]
    try:
        mt = os.path.getmtime(p)
    except OSError:
        _C[top] = (now, 0, {})
        return {}
    if c and c[1] == mt:
        _C[top] = (now, mt, c[2])
        return c[2]
    try:
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        ent = d.get("clips") or {}
    except (OSError, ValueError):
        ent = c[2] if c else {}
    _C[top] = (now, mt, ent)
    return ent


def find(c: dict) -> dict | None:
    k = key(c)
    if not k:
        return None
    return load(top_of_clip(c)).get(k) or (_PEND.get(top_of_clip(c)) or {}).get(k)


def _entry(c: dict, out: str, how: str) -> dict:
    return {"num": c.get("num", ""), "time": c.get("time") or "", "out": out or "", "pc": pc(), "t": round(time.time()),
            "how": how, "app": core.APP_VERSION}


def _write(top: str, add: dict) -> bool:
    p = os.path.join(top, NAME)
    for i in range(3):
        try:
            try:
                with open(p, encoding="utf-8") as f:
                    d = json.load(f)
            except FileNotFoundError:
                d = {}
            ent = d.get("clips") or {}
            ent.update(add)
            d = {"v": 1, "note": "FusionStitch 各台電腦共用的轉檔紀錄（哪一支轉過、在哪台轉）。可以刪，刪了只是少了紀錄。",
                 "clips": ent}
            tmp = p + f".{pc()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=0)
            os.replace(tmp, p)
            _C.pop(top, None)
            return True
        except (OSError, ValueError) as e:
            if i == 2:
                core.log(f"srcrec: {p}: {e}")
            time.sleep(0.3 + i)
    return False


def mark(c: dict, out: str, how: str = "轉檔完成") -> None:
    """轉好一支：馬上寫."""
    top, k = top_of_clip(c), key(c)
    if top and k and os.path.isdir(top):
        _write(top, {k: _entry(c, out, how)})


def learn(c: dict, out: str, how: str) -> None:
    """舊方法認出轉過的：先記著，2 秒後一起寫（列表一次會問很多支）."""
    top, k = top_of_clip(c), key(c)
    if not top or not k or k in load(top):
        return
    with _LOCK:
        _PEND.setdefault(top, {})[k] = _entry(c, out, how)
        if _T["timer"] is None:
            t = threading.Timer(2.0, _flush)
            t.daemon = True
            _T["timer"] = t
            t.start()


def _flush():
    with _LOCK:
        pend = dict(_PEND)
        _PEND.clear()
        _T["timer"] = None
    for top, add in pend.items():
        if os.path.isdir(top):
            _write(top, add)


def backfill(jobs: list) -> int:
    """開程式時：佇列裡已經轉好、成品還在的，補寫進各自素材資料夾的紀錄（別台就看得到）."""
    by: dict = {}
    for j in jobs:
        try:
            if j.status != "done" or not j.output or not os.path.exists(j.output):
                continue
            c = j.clip
            top, k = top_of_clip(c), key(c)
            if top and k and k not in load(top):
                by.setdefault(top, {})[k] = _entry(c, j.output, "轉檔完成（補記）")
        except Exception:
            pass
    n = 0
    for top, add in by.items():
        if os.path.isdir(top) and _write(top, add):
            n += len(add)
    if n:
        core.log(f"srcrec: backfilled {n} clips into {len(by)} folders")
    return n


def startup(q) -> None:
    """開程式 20 秒後在背景：把這台知道「轉過」的補寫進共用紀錄（佇列裡完成的、最近用過的素材資料夾）."""
    def go():
        core.low_thread_priority()          # 🖱 背景雜事：排在畫面和你在用的程式後面
        time.sleep(20)
        try:
            backfill(list(getattr(q, "jobs", []) or []))
        except Exception as e:
            core.log(f"srcrec backfill: {e}")
        if time.time() - float(core.cfg("srcrec_learn_t") or 0) < 86400:
            return                          # 💽 掃最近用過的素材資料夾（網路磁碟上幾百個資料夾）一天做一次就好：不是每次開程式／熱更新都掃
        core.set_cfg("srcrec_learn_t", time.time())
        try:
            import clips as clips_mod
            import donemark
            import folders
            import history
            seen, tops = set(), []
            for r in folders.recent()[:30]:
                cand = [r]
                if not clips_mod.has_clips(r):
                    try:
                        cand = [e.path for e in os.scandir(r) if e.is_dir()][:300]
                    except OSError:
                        cand = []
                for f in cand:
                    k = os.path.normcase(f)
                    if k not in seen and clips_mod.has_clips(f):
                        seen.add(k)
                        tops.append(f)
            n = 0
            for f in tops[:120]:
                try:
                    for c in clips_mod.scan(f):
                        if c.get("kind") == "video" and c.get("complete") and not find(c):
                            if donemark.find(c, {}, history.source_bytes(c), []):
                                n += 1
                except Exception:
                    pass
                time.sleep(0.3)                    # 慢慢來：別跟轉檔搶
            if n:
                core.log(f"srcrec: learned {n} converted clips from this PC's history")
        except Exception as e:
            core.log(f"srcrec startup: {e}")
    threading.Thread(target=go, daemon=True, name="srcrec").start()
