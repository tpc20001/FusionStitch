"""Phone version of the desktop program (same pages as the sidebar): 素材庫, 轉檔佇列, 成品,
電腦效能, LOG, 設定, 線上更新, 升級資訊. Layout follows TikLive's phone page.

Everything that touches the window (scan a folder, queue clips, full-auto) runs on the Qt
thread through bus.uiCall; reads are plain data. Served by webremote (same PIN / login).
"""
from __future__ import annotations

import json
import os
import re
import string
import threading
import time
from pathlib import Path

import core


# ---------------------------------------------------------------- helpers
def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance()


def _win():
    return getattr(_app(), "_fs_window", None)


def _queue():
    return getattr(_app(), "_fs_queue", None)


_UIQ: dict = {}                                       # 排在畫面執行緒、還沒做的手機請求 {id: 排進去的時間}
_UIQ_LOCK = threading.Lock()


def ui(fn, timeout=30.0):
    """Run fn on the Qt thread and return its result."""
    if threading.current_thread() is threading.main_thread():
        return fn()                                   # 電腦版自己呼叫（已經在畫面執行緒）：直接做，不要等自己
    w = _win()
    if w is None:
        raise RuntimeError("程式視窗還沒準備好")
    # 🖱 畫面執行緒忙的時候，手機每幾秒問一次會在它後面排一長串；以前問的人等不到放棄了，
    #   那些事情還是會一件一件做完 → 越排越長，主程式永遠動不了。現在：放棄的就不做、排太多就先不收
    now = time.time()
    with _UIQ_LOCK:
        for k_ in [k_ for k_, t_ in _UIQ.items() if now - t_ > 60]:
            _UIQ.pop(k_, None)                        # （熱更新後舊的不會回來：一分鐘後不算）
        if len(_UIQ) >= 6:
            raise RuntimeError("電腦程式忙碌中，請稍後再試")
    box, ev = {"cancel": False}, threading.Event()
    key_ = id(box)

    def run():
        with _UIQ_LOCK:
            _UIQ.pop(key_, None)
        if box["cancel"]:
            ev.set()
            return
        try:
            box["r"] = fn()
        except Exception as e:                        # report, never crash the UI
            box["e"] = e
        finally:
            ev.set()
    with _UIQ_LOCK:
        _UIQ[key_] = now
    w.bus.uiCall.emit(run)
    if not ev.wait(timeout):
        box["cancel"] = True
        raise RuntimeError("電腦程式忙碌中，請稍後再試")
    if "e" in box:
        raise box["e"]
    return box.get("r")


def _fmt_time(meta):
    from naming import created_parts
    d, t = created_parts(meta)
    return f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:4]}" if d != "00000000" else ""


# ---------------------------------------------------------------- 素材庫
def library() -> dict:
    w = _win()
    if w is None:
        return {"folder": "", "clips": []}
    import jobs
    import projects
    lib = w.library
    pkey = core.cfg("preset") or "youtube"
    presets = jobs.all_presets()
    preset = presets.get(pkey, jobs.PRESETS["youtube"])
    out = []
    for cid, c in list((w.clips or {}).items()):
        meta = (w.meta or {}).get(cid) or {}
        try:
            st = lib.clip_status(c)
        except Exception:
            st = ""
        outs, sizes = [], {}
        try:
            outs = [p for p in lib.outputs(c)[0] if p.lower().endswith(".mp4")]
            import fscache
            for p in outs:
                sz_ = fscache.size(p)                  # 30 秒內不再去問硬碟
                if sz_ is not None:
                    sizes[os.path.basename(p)] = sz_
        except Exception:
            pass
        est = 0.0
        if c["kind"] == "video" and meta.get("duration"):
            try:
                wd = int(preset.get("width") or min(5376, preset.get("max_width") or 5376))
                est = jobs.estimate_bytes(preset, wd, wd // 2, float(meta.get("fps") or 29.97), float(meta["duration"]))
            except Exception:
                est = 0.0
        out.append({"id": cid, "name": c["name"], "kind": c["kind"], "num": c["num"], "complete": c["complete"],
                    "time": _fmt_time(meta), "duration": meta.get("duration") or 0, "chapters": len(c["front"]),
                    "size": meta.get("size") or 0, "outputs": sizes, "estimate": est, "wav": bool(c.get("wav")),
                    "status": st, "edited": bool(w.folder and projects.has_edits(w.folder, cid)),
                    "thumb": bool(c.get("thm"))})
    return {"folder": w.folder or "", "clips": out, "preset": pkey,
            "presets": [{"key": k, "label": p.get("label", k)} for k, p in presets.items()]}


def clip_thumb(cid: str) -> bytes | None:
    w = _win()
    c = (w.clips or {}).get(cid) if w else None
    p = (c or {}).get("thm")
    if p and os.path.exists(p):
        with open(p, "rb") as f:
            return f.read()
    return None


_SRC = {}


def _shot_of(j) -> str:
    """拍攝時間 '2026-07-25 21:20'（從成品檔名 20260725_212041_… 來）."""
    import re
    m = re.match(r"(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})", os.path.basename(j.output or ""))
    return f"{m[1]}-{m[2]}-{m[3]} {m[4]}:{m[5]}" if m else ""


def _src_of(j):
    v = _SRC.get(j.id)
    if v is None:
        try:
            v = sum(os.path.getsize(f) for f in (list(j.clip.get("front") or []) + list(j.clip.get("back") or [])) if f.lower().endswith(".mp4"))
        except OSError:
            v = 0
        _SRC[j.id] = v
    return v


def job_pair(jid: str) -> bytes | None:
    """排隊方格的小畫面：跟快速轉檔一樣的前／後鏡頭第 5 秒."""
    import framepair
    q = _queue()
    j = next((x for x in (q.jobs if q else []) if str(x.id) == str(jid)), None)
    if not j:
        return None
    p = framepair.wait(dict(j.clip), 6.0)
    if p:
        with open(p, "rb") as f:
            return f.read()
    return None


def job_live(jid: str) -> bytes | None:
    """📺 正在轉的那一張（拼好的 360 畫面，每 2.5 秒更新）→ JPEG."""
    import numpy as np
    q = _queue()
    j = next((x for x in (q.jobs if q else []) if str(x.id) == str(jid)), None)
    lv = getattr(j, "_live", None) if j else None
    if not lv or j.status != "running":
        return None
    Y, UV, bits, _t, _p = lv
    y = Y.astype(np.float32)
    uv = UV.astype(np.float32)
    if bits == 10:
        y /= 256.0                                     # p010：16 位元，高 10 位是值 → 換成 8 位元的刻度
        uv /= 256.0
    y = (y - 16.0) * (255.0 / 219.0)
    u = (uv[..., 0] - 128.0) * (255.0 / 224.0)
    v = (uv[..., 1] - 128.0) * (255.0 / 224.0)
    rgb = np.stack([y + 1.5748 * v, y - 0.1873 * u - 0.4681 * v, y + 1.8556 * u], -1)
    rgb = np.ascontiguousarray(np.clip(rgb, 0, 255).astype(np.uint8))
    try:
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QImage
        h, w = rgb.shape[:2]
        img = QImage(rgb.data, w, h, 3 * w, QImage.Format_RGB888)
        ba = QByteArray()
        b = QBuffer(ba)
        b.open(QIODevice.WriteOnly)
        img.save(b, "JPG", 80)
        b.close()
        return bytes(ba.data())
    except Exception as e:
        core.log(f"job_live: {e}")
        return None


def clip_pair(cid: str) -> bytes | None:
    """Front + back frame at 5 s (made on demand, waits up to 25 s)."""
    import framepair
    w = _win()
    c = (w.clips or {}).get(cid) if w else None
    if not c:
        return None
    meta = (w.meta or {}).get(cid) or {}
    p = framepair.wait(dict(c, duration=meta.get("duration")), 6.0)
    if p:
        with open(p, "rb") as f:
            return f.read()
    return None


def scan(folder: str) -> dict:
    if not folder or not os.path.isdir(folder):
        return {"ok": False, "message": "找不到這個資料夾"}
    ui(lambda: _win().library.scan(folder))
    return {"ok": True, "message": "掃描中…"}


def queue_clips(ids: list, preset: str | None) -> dict:
    # 先在網頁執行緒（不是畫面）把每支的檔案資訊讀好，畫面那邊加入時就不用等網路磁碟
    try:
        import media
        w0 = _win()
        for cid in ids:
            c = (getattr(w0, "clips", {}) or {}).get(cid)
            if c and c.get("kind") == "video" and c.get("front"):
                try:
                    media.timeline(c["front"])
                    for p in c["front"] + c["back"]:
                        media.probe(p)
                except Exception:
                    pass
    except Exception:
        pass

    def go():
        w = _win()
        n = sum(1 for cid in ids if w.queue_clip(cid, preset or None))
        w.library.refresh_status()
        return n
    n = ui(go)
    return {"ok": True, "message": f"已加入 {n} 個轉檔工作"}


def queue_folders(dirs: list, preset: str | None) -> dict:
    """📂 several footage folders at once (each its own batch)."""
    dirs = [d for d in dirs if d and os.path.isdir(d)]
    if not dirs:
        return {"ok": False, "message": "沒有勾選資料夾"}
    w = _win()
    if hasattr(w, "plan_folders"):                 # (這是網頁的執行緒：掃描、判斷、讀資訊都在這裡做，畫面那邊只負責加)
        plan = w.plan_folders(dirs)
        res = ui(lambda: _win().queue_planned(plan, preset or None), timeout=120)
    else:
        w.warm_folders(dirs)
        res = ui(lambda: _win().queue_folders(dirs, preset or None))
    add = sum(a for a, _ in res.values())
    return {"ok": True, "message": f"📂 {len(dirs)} 個資料夾，共加入 {add} 個轉檔工作",
            "detail": [{"folder": f, "add": a, "skip": k} for f, (a, k) in res.items()]}


# ---------------------------------------------------------------- 📂 勾選資料夾：列出裡面的影片
_MS = {"key": None, "t": 0.0, "busy": False, "msg": "", "groups": [], "clips": {}, "gen": 0}


def _mmeta(c: dict) -> dict:
    import media
    out = {}
    try:
        tl = media.timeline(c["front"])
        info = media.probe(c["front"][0])
        out.update(duration=tl.duration, fps=tl.fps, created=info.get("creation_time"),
                   size=sum(media.probe(p).get("size", 0) for p in c["front"] + c["back"]))
    except Exception:
        pass
    return out


def _mid(f: str, cid: str) -> str:
    import zlib
    return f"{zlib.crc32(os.path.normcase(f).encode('utf-8')):08x}:{cid}"


def _multi_build(dirs: list, gen: int):
    import clips as clips_mod
    import donemark
    import framepair
    import history
    import naming
    try:
        q = _queue()
        jm = {}
        rank = {"running": 5, "queued": 4, "paused": 3, "error": 2, "done": 1}
        for j in (q.jobs if q else []):
            fs = j.clip.get("front") or []
            if fs and j.status in rank:
                k = os.path.normcase(fs[0])
                if k not in jm or rank[j.status] > rank[jm[k].status]:
                    jm[k] = j
        groups, cmap = [], {}
        for i, f in enumerate(dirs):
            if _MS["gen"] != gen:
                return
            try:
                cs = sorted((c for c in clips_mod.scan(f) if c.get("kind") == "video"), key=lambda c: c.get("num", ""))
            except Exception:
                cs = []
            try:
                dfs = donemark.folders_for(str(naming.output_folder(f)))
            except Exception:
                dfs = []
            rows = []
            for n, c in enumerate(cs):
                _MS["msg"] = f"{os.path.basename(f)}（{i + 1}/{len(dirs)}）：{n + 1}/{len(cs)}"
                meta = _mmeta(c) if c.get("complete") else {}
                cc = dict(c, duration=meta.get("duration"))
                mid = _mid(f, c["id"])
                cmap[mid] = (f, c, meta)
                try:
                    framepair.request(cc)
                    pair = framepair.state(cc)
                except Exception:
                    pair = ""
                src = history.source_bytes(c)
                try:
                    done = donemark.find(c, meta, src, dfs)
                except Exception:
                    done = None
                j = jm.get(os.path.normcase((c.get("front") or [""])[0]))
                st = {"running": "轉檔中", "queued": "佇列中", "paused": "已暫停", "error": "失敗",
                      "done": "已轉檔"}.get(j.status, "") if j else ""
                rows.append({"mid": mid, "id": c["id"], "name": c["name"], "num": c.get("num", ""),
                             "complete": bool(c.get("complete")), "time": _fmt_time(meta),
                             "duration": meta.get("duration") or 0, "size": meta.get("size") or 0,
                             "done": done, "status": st, "pair": pair,
                             "err": (j.message[:120] if j is not None and j.status == "error" else "")})
            groups.append({"folder": f, "name": os.path.basename(f.rstrip("\\/")) or f, "clips": rows})
            if _MS["gen"] == gen:
                _MS["clips"].update(cmap)
                _MS["groups"] = groups + [{"folder": d, "name": os.path.basename(d.rstrip("\\/")) or d, "clips": None}
                                          for d in dirs[i + 1:]]
        if _MS["gen"] == gen:
            _MS.update(groups=groups, clips=cmap, t=time.time())
    except Exception as e:
        core.log(f"quick multi: {e}")
    finally:
        if _MS["gen"] == gen:
            _MS["busy"] = False
            _MS["msg"] = ""


def quick_multi(dirs: list, force: bool = False) -> dict:
    dirs = [d for d in (dirs or []) if d and os.path.isdir(d)][:40]
    k = tuple(dirs)
    if k != _MS["key"]:
        _MS["gen"] += 1
        _MS.update(key=k, groups=[{"folder": d, "name": os.path.basename(d.rstrip("\\/")) or d, "clips": None} for d in dirs],
                   clips={}, busy=False, t=0.0)
    if dirs and not _MS["busy"] and (force or time.time() - _MS["t"] > 8):
        _MS["busy"] = True
        threading.Thread(target=_multi_build, args=(dirs, _MS["gen"]), daemon=True, name="quick-multi").start()
    return {"groups": _MS["groups"], "loading": _MS["busy"], "msg": _MS["msg"]}


def multi_pair(mid: str) -> bytes | None:
    import framepair
    hit = _MS["clips"].get(mid)
    if not hit:
        return None
    _f, c, meta = hit
    p = framepair.wait(dict(c, duration=meta.get("duration")), 6.0)
    if p:
        with open(p, "rb") as f:
            return f.read()
    return None


def multi_queue(mids: list, preset: str | None) -> dict:
    items = [_MS["clips"][m] for m in mids if m in _MS["clips"]]
    if not items:
        return {"ok": False, "message": "沒有勾選影片"}
    import media
    for _f, c, _m in items:                             # (網頁執行緒先讀好資訊，畫面那邊很快)
        try:
            media.timeline(c["front"])
        except Exception:
            pass

    def go():
        w = _win()
        n = 0
        for f, c, _m in items:
            try:
                if w.queue_clip(c["id"], preset or None, folder=f, clip=c):
                    n += 1
            except Exception as e:
                core.log(f"multi queue {c.get('id')}: {e}")
        try:
            w.library.refresh_status()
        except Exception:
            pass
        return n
    n = ui(go) or 0
    _MS["t"] = 0.0
    return {"ok": bool(n), "message": f"已加入 {n} 個轉檔工作" + (f"（{len(items) - n} 個沒加：已在佇列或不完整）" if n < len(items) else "")}


def multi_fail(mids: list) -> dict:
    items = [_MS["clips"][m] for m in mids if m in _MS["clips"]]
    if not items:
        return {"ok": False, "message": "沒有勾選影片"}
    import failmove
    r = failmove.move([c for _f, c, _m in items], "手動移到 fail")
    for m in mids:
        _MS["clips"].pop(m, None)
    _MS["t"] = 0.0
    return r


def queue_new(preset: str | None) -> dict:
    lib = library()
    ids = [c["id"] for c in lib["clips"] if c["status"] == "" and c["complete"]]
    return queue_clips(ids, preset)


def auto(ids: list) -> dict:
    def go():
        lib = _win().library
        return lib.auto_process(ids or None, confirm=False)
    n = ui(go) or 0
    return {"ok": bool(n), "message": f"已加入 {n} 段全自動處理" if n else "沒有可以處理的影片素材"}


def dirs(path: str) -> dict:
    """Folder browser for the phone (drives, then sub-folders)."""
    if not path:
        if os.name == "nt":
            ds = [f"{L}:\\" for L in string.ascii_uppercase if os.path.exists(f"{L}:\\")]
        else:
            ds = ["/"]
        try:
            import disks
            dinfo = [disks.info(x) for x in ds]
        except Exception:
            dinfo = []
        return {"path": "", "parent": None, "dirs": ds, "drives": dinfo}
    p = Path(path)
    if not p.is_dir():
        return {"path": path, "parent": None, "dirs": [], "error": "找不到資料夾"}
    try:
        subs = sorted((str(x) for x in p.iterdir() if x.is_dir() and not x.name.startswith(("$", "."))),
                      key=str.lower)
    except OSError as e:
        return {"path": str(p), "parent": str(p.parent) if p.parent != p else "", "dirs": [], "error": str(e)}
    try:
        import disks
        di = disks.info(str(p))
    except Exception:
        di = None
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else "", "dirs": subs[:500], "drive": di}


def make_dir(parent: str, name: str) -> dict:
    """New folder from the phone's folder picker."""
    name = (name or "").strip().rstrip(". ")
    if not parent or not os.path.isdir(parent):
        return {"ok": False, "message": "上層資料夾不存在"}
    if not name or name in (".", "..") or any(ch in name for ch in '<>:"/\\|?*') or len(name) > 120:
        return {"ok": False, "message": '資料夾名稱不能空白，也不能有 \\ / : * ? " < > |'}
    p = Path(parent) / name
    try:
        existed = p.is_dir()
        p.mkdir(exist_ok=True)
    except OSError as e:
        return {"ok": False, "message": f"無法新增：{e}"}
    core.log(f"phone: new folder {p}")
    return {"ok": True, "path": str(p), "message": ("已有這個資料夾" if existed else "已新增資料夾") + f"：{name}"}


# ---------------------------------------------------------------- 轉檔佇列
def job_action(jid: int, action: str) -> dict:
    q = _queue()
    if not q:
        return {"ok": False}
    if action in ("pause", "resume", "cancel"):
        getattr(q, action)(jid)
    elif action in ("up", "down"):
        q.move(jid, -1 if action == "up" else 1)
    elif action == "top":
        q.move(jid, -10000)
    return {"ok": True}


def queue_action(action: str, value=None) -> dict:
    q = _queue()
    if not q:
        return {"ok": False}
    if action == "clear":
        q.clear_finished()
    elif action == "retry":
        n = 0
        for j in list(q.jobs):
            if j.status == "error":
                q.resume(j.id)
                n += 1
        return {"ok": True, "message": f"重新開始 {n} 個失敗的工作" if n else "沒有失敗的工作"}
    elif action == "after":
        core.set_cfg("after_queue", str(value or "none"))
    elif action in ("pause", "resume"):
        for j in list(q.jobs):
            if action == "pause" and j.status in ("running", "queued"):
                q.pause(j.id)
            elif action == "resume" and j.status == "paused":
                q.resume(j.id)
    return {"ok": True}


def set_route(cache_dir: str | None, dest: str | None, cache_dir2: str | None = None) -> dict:
    if cache_dir2 is not None:
        core.set_cfg("cache_dir2", cache_dir2.strip())
        core.set_cfg("relay_plan_done", True)
    if cache_dir is not None:
        core.set_cfg("relay_plan_done", True)            # chosen by hand: no automatic layout change
        core.set_cfg("cache_dir", cache_dir.strip())
        try:
            import staging
            staging.start()
        except Exception:
            pass
    if dest is not None:
        d = dest.strip()
        if d:
            core.set_cfg("out_folder", d)
            core.set_cfg("out_folder_mode", "custom")
        else:
            core.set_cfg("out_folder_mode", "beside")
        w = _win()
        if w is not None:
            w._out_cache = (0, None, [])
    return {"ok": True}


def _ov_of(j):
    try:
        import history
        return history.overall(j)
    except Exception:
        return None


def _copy_of(j):
    try:
        import staging
        if core.cfg("cache_dir") and j.status in ("running", "queued"):
            staging.start()                    # restarts the copier if it is gone
        return staging.job_copy(j)
    except Exception:
        return None


def _bid(j) -> str:
    try:
        import batches
        return batches.bid_of(j)
    except Exception:
        return ""


def batch_set(body: dict) -> dict:
    import batches
    ids = [str(x) for x in (body.get("ids") or []) if x]
    if not ids:
        return {"ok": False, "message": "沒有選批次"}
    dest = body.get("dest") if "dest" in body else None
    spares = body.get("spares") if "spares" in body else None
    for f in ([dest] if dest else []) + [x for x in (spares or []) if x]:
        if not os.path.isdir(f):
            return {"ok": False, "message": f"找不到資料夾：{f}"}
    r = batches.update(ids, dest=dest, spares=spares)
    msg = f"已套用到 {len(ids)} 個批次"
    if dest is not None:
        msg += f"，{r['moved']} 支排隊中的影片改存到新位置（正在轉的那支不變）"
    return {"ok": True, "message": msg}


def queue_state() -> dict:
    q = _queue()
    jobs_ = []
    all_ = list(q.jobs) if q else []
    # 中繼複製進度／整體進度只有「在轉的＋接下來 3 支」畫面上看得到：其他的不用每 2.5 秒去問硬碟
    near = {j.id for j in all_ if j.status == "running"} | {j.id for j in [x for x in all_ if x.status == "queued"][:3]}
    for j in all_:
        nb = getattr(j, "not_before", 0) or 0
        jobs_.append({"id": j.id, "title": j.title, "status": j.status, "progress": j.progress, "fps": j.fps,
                      "eta": j.eta, "message": j.message, "detail": getattr(j, "detail", ""),
                      "engine": getattr(j, "engine_desc", ""), "name": os.path.basename(j.output or ""),
                      "retry_in": max(0, int(nb - time.time())) if j.status == "queued" and nb > time.time() else 0,
                      "hold": bool(getattr(j, "hold", False)),
                      "batch": _bid(j), "out_dir": os.path.dirname(j.output or ""), "copy": _copy_of(j) if j.id in near else None, "ov": _ov_of(j) if j.id in near else None,
                      "shot": _shot_of(j), "src": _src_of(j), "num": str(j.clip.get("num") or "")})
    relay = ""
    try:
        import staging
        relay = staging.status_text() if core.cfg("cache_dir") else ""
    except Exception:
        pass
    try:
        import batches
        bs = batches.summary()
    except Exception as e:
        core.log(f"batch summary: {e}")
        bs = {"batches": [], "drives": []}
    try:
        import staging
        ru = staging.relay_usage() if core.cfg("cache_dir") else None
    except Exception:
        ru = None
    try:
        import pace
        pst = pace.state()
        pst["label"] = pace.label(pst)
        pst.pop("idle", None)
    except Exception:
        pst = None
    try:
        import hsbridge
        hst = hsbridge.status()
    except Exception:
        hst = None
    try:
        afin = all_finish(list(q.jobs) if q else [])
    except Exception:
        afin = None
    try:
        import donefolder
        dfs = donefolder.status()
    except Exception:
        dfs = None
    try:
        import donefolder
        for b in bs.get("batches") or []:
            b["src"] = donefolder.batch_src(b.get("folder") or "")
    except Exception:
        pass
    return {"pace": pst, "hs": hst, "all_finish": afin, "donefolder": dfs, "relay_use": ru, "batches": bs["batches"], "drives": bs["drives"], "jobs": jobs_, "after": core.cfg("after_queue") or "none", "relay": relay,
            "cache_dir": core.cfg("cache_dir") or "", "cache_dir2": core.cfg("cache_dir2") or "",
            "dest": core.cfg("out_folder") if core.cfg("out_folder_mode") == "custom" else ""}


# ---------------------------------------------------------------- 成品
def _out_folder() -> Path | None:
    w = _win()
    if w is None or not w.folder:
        return None
    from naming import output_folder
    return output_folder(w.folder)


_OC: dict = {}


def outputs(sel: str = "") -> dict:
    """（15 秒內同一個選擇重用：每支手機每 30 秒、成品頁每幾秒都在問，成品資料夾在網路磁碟上每次讀全部檔案很慢）"""
    c = _OC.get(sel)
    if c and time.time() - c[0] < 15:
        return c[1]
    v = _outputs(sel)
    _OC[sel] = (time.time(), v)
    return v


def _outputs(sel: str = "") -> dict:
    """Videos of every folder on the 成品 list (or only folder `sel`, its index), newest first."""
    import outfolders
    fs = outfolders.all_()
    cur = outfolders.current()
    items, folders = [], []
    for i, f in enumerate(fs):
        n = 0
        if f.is_dir():
            try:
                for p in f.iterdir():
                    if not p.is_file() or p.suffix.lower() not in (".mp4", ".jpg") or ".joining" in p.name \
                            or ".tmp" in p.name or p.name.endswith(".moving"):
                        continue
                    n += 1
                    if sel not in ("", str(i)):
                        continue
                    st = p.stat()
                    items.append({"name": f"{i}|{p.name}", "file": p.name, "dir": i, "size": st.st_size,
                                  "mtime": st.st_mtime, "video": p.suffix.lower() == ".mp4"})
            except OSError:
                pass
        folders.append({"i": i, "path": str(f), "name": f.name or str(f), "count": n, "exists": f.is_dir(),
                        "current": bool(cur) and i == 0, "removable": not (bool(cur) and i == 0)})
    items.sort(key=lambda x: -x["mtime"])
    try:                                               # 來源：日期資料夾\前鏡頭檔（從轉檔佇列查）
        import re as _re
        q = _queue()
        sm = {}
        for j in (q.jobs if q else []):
            f_ = (j.clip.get("front") or [""])[0]
            if j.output and f_:
                sm[os.path.basename(j.output).lower()] = f_
        for it in items[:800]:
            f_ = sm.get(it["file"].lower())
            if f_:
                ps_ = Path(f_).parts
                top_ = next((x for x in reversed(ps_[:-1]) if not _re.match(r"^\d{3}G[A-Z]{4}$", x, _re.I)), "")
                it["src"] = f"{top_}\\{Path(f_).name}"
                it["srcp"] = f_
    except Exception:
        pass
    return {"folder": str(fs[int(sel)]) if sel.isdigit() and int(sel) < len(fs) else (str(cur or "")),
            "folders": folders, "sel": sel, "items": items[:800], "total": len(items)}


def output_path(name: str) -> Path | None:
    import outfolders
    return outfolders.resolve(name)


def output_thumb(name: str) -> bytes | None:
    p = output_path(name)
    if not p:
        return None
    try:
        import ffm
        import outputs_page
        info = ffm.probe(str(p)) if p.suffix.lower() == ".mp4" else {}
        tp = outputs_page.make_thumb(p, info)
        return tp.read_bytes() if tp else None
    except Exception:
        return None


def requeue_output(name: str) -> dict:
    p = output_path(name)
    if not p:
        return {"ok": False, "message": "找不到這個成品"}
    ok = ui(lambda: _win().requeue_output(str(p)))
    return {"ok": bool(ok), "message": "已加入重新轉檔" if ok else "找不到對應的素材（素材庫要開同一個資料夾）"}


def delete_output(name: str) -> dict:
    _OC.clear()                                        # 刪了檔：成品清單重讀
    p = output_path(name)
    if not p:
        return {"ok": False, "message": "找不到這個成品"}
    import outfolders
    cur = outfolders.current()
    if not cur or os.path.normcase(str(p.parent)) != os.path.normcase(str(cur)):
        return {"ok": False, "message": "加入清單的資料夾只能看，不會刪除裡面的檔案"}
    try:
        os.remove(p)
    except OSError as e:
        return {"ok": False, "message": f"無法刪除（可能正在播放）：{e}"}
    return {"ok": True, "message": f"已刪除 {name}"}


# ---------------------------------------------------------------- LOG / 升級資訊
LOGS = ["job_log.txt", "auto_log.txt", "update_log.txt", "crash_log.txt", "app_log.txt"]


def log_tail(name: str, n: int = 400) -> dict:
    if name not in LOGS:
        name = "job_log.txt"
    p = core.LOG_DIR / name
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 400_000))
            txt = f.read().decode("utf-8", "replace")
    except OSError:
        txt = "（沒有這個紀錄檔）"
    return {"name": name, "names": LOGS, "text": "\n".join(txt.splitlines()[-n:])}


def changelog() -> list:
    try:
        return json.loads((core.APP_DIR / "CHANGELOG.json").read_text(encoding="utf-8"))[:40]
    except (OSError, ValueError):
        return []


# ---------------------------------------------------------------- 設定
def _schema():
    import jobs
    import autoproc
    presets = [[k, p.get("label", k)] for k, p in jobs.all_presets().items()]
    sch = core.cfg("schedule") or {}
    return [
        {"group": "輸出", "items": [
            {"key": "preset", "label": "轉檔預設（加入佇列用）", "type": "select", "options": presets},
            {"key": "out_folder_mode", "label": "輸出位置", "type": "select",
             "options": [["beside", "素材資料夾裡的 stitched 子資料夾"], ["custom", "指定資料夾"]]},
            {"key": "out_folder", "label": "指定資料夾", "type": "dir"},
            {"key": "name_pattern", "label": "檔名規則", "type": "text",
             "hint": "{date} {time} {num} {preset}"},
            {"key": "segment_seconds", "label": "斷點續轉分段（秒）", "type": "int", "min": 5, "max": 600},
        ]},
        {"group": "轉檔", "items": [
            {"key": "parallel_jobs", "label": "同時處理幾支影片（錯開：一支準備／收尾時另一支用 GPU 轉檔）", "type": "select",
             "options": [[1, "1 支（一支接一支）"], [2, "2 支（預設）"], [3, "3 支"]]},
            {"key": "gpu_jobs", "label": "同時用 GPU 轉檔的影片數", "type": "select",
             "options": [[1, "1 支（預設，GPU 輪流用）"], [2, "2 支"]]},
            {"key": "parallel_segments", "label": "同時轉檔段數", "type": "select",
             "options": [[1, "1 段"], [2, "2 段（預設）"], [3, "3 段"]]},
            {"key": "cache_dir", "label": "中繼 SSD 資料夾（主要；空白＝不使用）", "type": "dir"},
            {"key": "cache_dir2", "label": "中繼 SSD 2（備援：主要那顆到上限時才用；建議系統碟放這裡）", "type": "dir"},
            {"key": "cache2_max_gb", "label": "中繼 SSD 2 最多先存多少素材（GB）", "type": "float", "min": 0, "max": 20000},
            {"key": "cache_reserve_gb", "label": "中繼 SSD 保留空間（GB）", "type": "float", "min": 1, "max": 2000},
            {"key": "cache_max_gb", "label": "中繼 SSD 最多先存多少素材（GB，0＝不限）", "type": "float", "min": 0, "max": 20000},
            {"key": "auto_resume", "label": "開啟程式時自動繼續沒轉完的工作", "type": "bool"},
            {"key": "auto_retry", "label": "失敗自動重試次數", "type": "int", "min": 0, "max": 5},
            {"key": "schedule.on", "label": "只在指定時段轉檔", "type": "bool", "value": bool(sch.get("on"))},
            {"key": "schedule.start", "label": "時段開始", "type": "time", "value": sch.get("start", "01:00")},
            {"key": "schedule.end", "label": "時段結束", "type": "time", "value": sch.get("end", "07:00")},
            {"key": "after_queue", "label": "全部轉完後", "type": "select",
             "options": [["none", "不做任何事"], ["sleep", "睡眠"], ["shutdown", "關機（60 秒後）"]]},
        ]},
        {"group": "🖱 主程式優先", "items": [
            {"key": "ui_guard", "label": "主程式畫面一慢（超過 0.25 秒）轉檔就先讓路", "type": "bool",
             "hint": "建議開：主程式不會卡到按不動。關掉＝轉檔永遠全速"},
            {"key": "ui_first", "label": "轉檔排在你在用的程式後面（CPU、硬碟、記憶體優先權調低）", "type": "bool",
             "hint": "沒人搶的時候速度一樣；改了下一支轉檔開始生效"},
            {"key": "gpu_low", "label": "顯示卡也排在你在用的程式後面", "type": "bool",
             "hint": "看影片、用別的程式時桌面不卡；改了要重開程式"},
            {"key": "eco_when_active", "label": "你在用電腦時，FFmpeg 用省電核心（效率模式）", "type": "bool",
             "hint": "i9 筆電這種有大小核的：你在用時 FFmpeg 排到小核，大核留給你；沒在用時全速"},
            {"key": "auto_restart_min", "label": "主程式整個卡住超過幾分鐘就自動重開（0＝不要）", "type": "int", "min": 0, "max": 60,
             "hint": "先存好佇列，重開後轉到一半的從中斷處繼續；半小時內最多自動重開一次"},
        ]},
        {"group": "全自動處理", "items": [
            {"key": "auto_preset", "label": "全自動處理用的預設", "type": "select", "options": presets},
            {"key": "auto_outputs", "label": "轉出哪些格式", "type": "multi",
             "options": [[k, v[0]] for k, v in autoproc.OUTPUTS.items()]},
            {"key": "auto_tone", "label": "自動調色", "type": "bool"},
            {"key": "auto_tone_all", "label": "一般轉檔也自動調色（沒手動調過的素材）", "type": "bool"},
            {"key": "auto_wb", "label": "自動白平衡", "type": "bool"},
            {"key": "auto_exposure_strength", "label": "自動亮度強度（0～1）", "type": "float", "min": 0, "max": 1},
            {"key": "auto_on_scan", "label": "掃描到新素材自動全自動處理", "type": "bool"},
        ]},
        {"group": "顏色與方向", "items": [
            {"key": "default_view", "label": "預設正面", "type": "select",
             "options": [["back", "後鏡頭（相機反裝）"], ["front", "前鏡頭"]],
             "hint": "360 畫面一開始朝哪個鏡頭；全自動分析判斷出行進方向時以行進方向為準"},
            {"key": "color_mode", "label": "轉檔顏色", "type": "select",
             "options": [["auto", "自動調色＋白平衡"], ["gopro", "原廠色彩"]],
             "hint": "原廠色彩要先在 工具 → 🎨 原廠色彩對標 算一次"},
            {"key": "gopro_lut_strength", "label": "原廠色彩強度（0～1）", "type": "float", "min": 0, "max": 1},
        ]},
        {"group": "聲音與視窗", "items": [
            {"key": "spatial_audio", "label": "360 空間音訊（實驗）", "type": "bool"},
            {"key": "minimize_to_tray", "label": "關閉視窗時縮到系統匣", "type": "bool"},
            {"key": "perf_float_start", "label": "啟動時顯示效能浮窗", "type": "bool"},
        ]},
        {"group": "手機網頁", "items": [
            {"key": "web_pin", "label": "PIN（4～20 字）", "type": "text"},
        ]},
        {"group": "☁ LOG 自動上傳", "items": _cloudlog_items()},
    ]


def _cloudlog_items() -> list:
    try:
        import cloudlog
        st = cloudlog.status()
    except Exception:
        st = {"msg": "", "has_token": False}
    last = (time.strftime("%m/%d %H:%M ", time.localtime(st["last"])) + st["msg"]) if st.get("last") else "還沒傳過"
    return [
        {"key": "cloudlog_on", "label": "轉檔時每 30 分鐘把 LOG 傳到我的 GitHub 私人倉庫", "type": "bool",
         "hint": "給 Claude 直接看 LOG，不用每次手動匯出。最近一次：" + last},
        {"key": "cloudlog_repo", "label": "倉庫（帳號/名稱）", "type": "text",
         "hint": "先在 GitHub 建一個 Private 倉庫，例如 tpc20001/FusionStitch-LOG"},
        {"key": "cloudlog_token", "label": "Token", "type": "text", "value": "",
         "hint": ("✓ 已設定（要換才貼新的）" if st.get("has_token") else "GitHub → Settings → Developer settings → Fine-grained tokens："
                  "只選這個倉庫，Contents 選 Read and write")
                 + "。不會被匯出或顯示出來。"},
        {"key": "cloudlog_test", "label": "現在傳一次（填 1 按儲存）", "type": "text", "value": ""},
    ]


DEFAULTS = {"default_view": "back", "color_mode": "gopro", "gopro_lut_strength": 1.0, "auto_resume": True, "auto_tone": True, "auto_tone_all": True, "auto_wb": True, "auto_retry": 2,
            "parallel_segments": 2, "parallel_jobs": 2, "gpu_jobs": 1, "segment_seconds": 30, "cache_reserve_gb": 20, "cache_max_gb": 50, "cache2_max_gb": 50,
            "auto_exposure_strength": 0.5, "after_queue": "none", "out_folder_mode": "beside",
            "auto_preset": "youtube", "preset": "youtube", "auto_outputs": ["equirect"]}


def settings() -> dict:
    groups = _schema()
    for g in groups:
        for it in g["items"]:
            if "value" not in it:
                v = core.cfg(it["key"])
                it["value"] = DEFAULTS.get(it["key"]) if v is None else v
    return {"groups": groups}


def set_setting(key: str, value) -> dict:
    allowed = {it["key"]: it for g in _schema() for it in g["items"]}
    it = allowed.get(key)
    if not it:
        return {"ok": False, "message": "這個設定不能從手機改"}
    t = it["type"]
    try:
        if t == "bool":
            value = bool(value)
        elif t == "int":
            value = max(it.get("min", -1e9), min(it.get("max", 1e9), int(value)))
        elif t == "float":
            value = max(it.get("min", -1e9), min(it.get("max", 1e9), float(value)))
        elif t == "multi":
            ok = {o[0] for o in it["options"]}
            value = [v for v in (value or []) if v in ok] or ["equirect"]
        elif t == "select":
            ok = {o[0] for o in it["options"]}
            if value not in ok:
                value = int(value) if str(value).isdigit() and int(value) in ok else None
            if value is None:
                return {"ok": False, "message": "選項不正確"}
        elif t == "time":
            h, m = (int(x) for x in str(value).split(":"))
            value = f"{h:02d}:{m:02d}"
        else:
            value = str(value).strip()
    except (TypeError, ValueError):
        return {"ok": False, "message": "格式不正確"}
    if key == "cloudlog_token" and not value:
        return {"ok": True, "message": "沒改（空白就保留原本的）"}
    if key == "cloudlog_test":
        import cloudlog
        r = cloudlog.upload_once()
        return {"ok": r["ok"], "message": r["msg"]}
    if key == "cloudlog_repo":
        value = value.replace("https://github.com/", "").strip("/ ")
    if key == "web_pin" and (not 4 <= len(value) <= 20 or any(ch.isspace() for ch in value)):
        return {"ok": False, "message": "PIN 要 4～20 個字、不能有空白"}
    if key.startswith("schedule."):
        sch = dict(core.cfg("schedule") or {})
        sch[key.split(".", 1)[1]] = value
        core.set_cfg("schedule", sch)
    else:
        core.set_cfg(key, value)
    if key in ("out_folder", "out_folder_mode"):
        w = _win()
        if w is not None:
            w._out_cache = (0, None, [])
    return {"ok": True, "message": "已儲存"}


# ---------------------------------------------------------------- TikLive-style widgets
def perf_data() -> dict:
    """📊 效能 (floating panel and page): current values + 3 minutes of 1-second history."""
    app = _app()
    pf = getattr(app, "_fs_perf", None)
    if pf is None:
        return {"error": "效能資料還沒準備好"}
    d, h = pf.snapshot()
    g = d.get("gpu") or {}
    n = max([len(v) for v in h.values()] or [0])

    def col(k):
        v = list(h.get(k) or [])
        return [None] * (n - len(v)) + v
    cols = {k: col(k) for k in h}
    hist = []
    for i in range(n):
        hist.append({"cpu": cols.get("cpu", [None] * n)[i], "ram": cols.get("ram", [None] * n)[i],
                     "gpu": cols.get("gpu", [None] * n)[i], "enc": cols.get("enc", [None] * n)[i],
                     "dec": cols.get("dec", [None] * n)[i], "fps": cols.get("fps", [None] * n)[i],
                     "ui": cols.get("ui", [None] * n)[i],
                     "disk": {k[5:]: cols[k][i] for k in cols if k.startswith("disk_")}})
    drives = [{"d": L, "busy": x.get("busy", 0), "rd": x.get("read", 0), "wr": x.get("write", 0)}
              for L, x in (d.get("disks") or {}).items()]
    import shutil as _sh
    for x in drives:                                   # each drive on its own: one bad drive must not hide the rest
        try:
            L = str(x["d"]).rstrip(":\\/")
            u = _sh.disk_usage(f"{L}:\\") if os.name == "nt" and len(L) == 1 else _sh.disk_usage(str(x["d"]) if os.name == "nt" else "/")
            x.update(total=u.total, free=u.free)
        except Exception:
            pass
    q = _queue()
    run = q.running() if q else None
    return {"time": time.strftime("%H:%M:%S"), "cpu": d.get("cpu"), "ram": d.get("ram_pct"), "ui": d.get("ui"),
            "ram_used": d.get("ram_used"), "ram_total": d.get("ram_total"), "cores": d.get("cores"),
            "gpus": [{"name": getattr(pf, "gpu_name", "") or "GPU", "use": g.get("gpu"), "enc": g.get("enc"),
                      "dec": g.get("dec"), "temp": g.get("temp"), "power": g.get("power"),
                      "power_limit": g.get("power_limit"), "mem_used": g.get("mem_used"),
                      "mem_total": g.get("mem_total")}] if g else [],
            "drives": drives, "hist": hist, "doing": doing(q), "procs": procs(), "speed": speed_hist(), "why": why_not_full(d, g, drives, q),
            "job": {"title": run.title, "fps": run.fps, "progress": run.progress, "eta": run.eta} if run else None}


def speed_hist() -> dict:
    """📈 每個版本轉完的影片平均幾格／秒（看每一版有沒有變快）."""
    try:
        import history
        rs = [r for r in history.records() if r.get("fps") and r.get("version")][-400:]
    except Exception:
        return {}
    by: dict = {}
    for r in rs:
        by.setdefault(r["version"], []).append(float(r["fps"]))
    vers = sorted(by, key=lambda v: [int(x) for x in re.findall(r"\d+", v)])[-8:]
    last = [{"v": r["version"], "fps": round(float(r["fps"]), 2), "name": os.path.basename(r.get("output") or "")[:40],
             "t": r.get("time")} for r in rs[-6:]][::-1]
    return {"by_ver": [{"v": v, "n": len(by[v]), "fps": round(sum(by[v]) / len(by[v]), 2)} for v in vers], "last": last}


def why_not_full(d: dict, g: dict, drives: list, q) -> list:
    """⚡ 為什麼沒有跑到 100%：照現在的數字判斷，一條一條講（lv: ok／info／warn）."""
    out = []
    if core.cfg("safe_mode"):
        out.append({"lv": "warn", "t": "🛟 安全模式：之前連續失敗 3 次，這一輪的加速新做法先關掉了，照原本的方式轉。把 job_log 傳給 Claude 看原因。"})
    run = [j for j in (q.jobs if q else []) if j.status == "running"]
    if not run:
        return [{"lv": "info", "t": "現在沒有在轉檔，所以不會跑滿（上面的使用率是整台電腦的）。"}]
    try:                                               # 🖱 主程式優先：現在有沒有在讓
        import pace as _pc
        import freezewatch as _fw
        ps_ = _pc.state()
        lag_ = _fw.ui_lag(3.0)
        if ps_.get("ui"):
            out.append({"lv": "info", "t": ps_["ui"] + "：主程式不准卡，所以轉檔先讓一下（畫面順了會慢慢放回）。"})
        elif ps_.get("active"):
            out.append({"lv": "ok", "t": f"🖱 你正在用電腦：主程式畫面延遲 {lag_:.0f} ms（順）。轉檔的 CPU／硬碟／顯示卡都排在你在用的程式後面。"})
    except Exception:
        pass
    cpu = float(d.get("cpu") or 0)
    gu, en, de = float(g.get("gpu") or 0), float(g.get("enc") or 0), float(g.get("dec") or 0)
    mu, mt = float(g.get("mem_used") or 0), float(g.get("mem_total") or 0)
    ram = float(d.get("ram_pct") or 0)
    try:
        import history
        phs = [history.overall(j).get("phase", "") for j in run]
    except Exception:
        phs = []
    if phs and all(p in ("prep", "finish", "copy") for p in phs):
        out.append({"lv": "info", "t": "現在是轉檔前的準備（對齊、分析顏色、聲音）或收尾（合併、寫 360 資訊），這幾步大多一次只用一個 CPU 核心或在等硬碟，本來就不會跑滿；進到「轉檔」階段才會用到顯示卡。"})
    try:
        import hsbridge
        hd = hsbridge.decide()
        cap = hd.get("cpu_cap")
        if cap is not None and float(cap) < 80:
            out.append({"lv": "warn", "t": f"🤝 效能分配限制：現在只讓 FusionStitch 用 {float(cap):.0f}%（{hd.get('why', '')}）。右上角 Lv 按一下可以調「最多用到」。"})
        elif cap is not None and float(cap) < 99:
            out.append({"lv": "info", "t": f"🤝 上限設在 {float(cap):.0f}%：只是讓轉檔每分鐘多休息約 {100 - float(cap):.0f}%，不是現在只跑一半的原因（原因看下面）。"})
    except Exception:
        pass
    if mt and mu / mt > 0.9:
        out.append({"lv": "warn", "t": f"🧠 顯示記憶體快滿了（{mu / 1024:.1f} / {mt / 1024:.1f} GB）：不能再多開同時轉的段數，開了反而會慢或失敗。"})
    if ram > 90:
        out.append({"lv": "warn", "t": f"💾 電腦記憶體快滿了（{ram:.0f}%）：會開始用硬碟當記憶體，變很慢。關掉其他程式，或少開同時轉的段數。"})
    for x in drives:
        if float(x.get("busy") or 0) > 85:
            out.append({"lv": "warn", "t": f"💽 磁碟 {x['d']} 很忙（{float(x['busy']):.0f}%）：讀素材或寫成品來不及，硬碟是瓶頸。素材放 SSD 或開「中繼 SSD」會比較快。"})
    thr = g.get("throttle") or ""
    ck, ckm = float(g.get("clock") or 0), float(g.get("clock_max") or 0)
    if thr and ckm and ck < ckm * 0.85 and (gu >= 50 or en >= 50):
        tip = ("筆電常見：「渦輪／Turbo」模式把電優先給 CPU，顯示卡反而被限功率，轉檔變慢；試試一般／效能模式，或插電、墊高散熱。"
               if "功耗" in thr else "顯示卡太熱降速了：清灰塵、墊高、把風扇調強一點。" if ("溫度" in thr or "過熱" in thr) else "")
        out.append({"lv": "warn", "t": f"🔻 顯示卡降頻中（{thr}）：現在 {ck:.0f} MHz，最高可以 {ckm:.0f} MHz。{tip}"})
    if (g.get("pstate") or "").upper() in ("P8", "P12") and gu < 20:
        out.append({"lv": "warn", "t": f"💤 顯示卡在省電狀態（{g.get('pstate')}）：轉檔可能沒用到這張卡（例如跑到內顯）。到 Windows 設定 → 顯示器 → 圖形，把 FusionStitch 設成「高效能」。"})
    if en >= 90:
        out.append({"lv": "ok", "t": f"🎞 NVENC 編碼器已經滿了（{en:.0f}%）：這是顯示卡壓縮影片的硬體上限，再快就要降畫質或解析度。"})
    if gu >= 90:
        out.append({"lv": "ok", "t": f"🧩 拼接（GPU 3D）已經滿了（{gu:.0f}%）：顯示卡算拼接到頂了。"})
    if de >= 90:
        out.append({"lv": "ok", "t": f"📼 NVDEC 解碼器已經滿了（{de:.0f}%）：讀原始影片到頂了。"})
    if cpu >= 85:
        try:
            import perfprobe
            cs = perfprobe.cpu_split("web")
            if cs:
                out.append({"lv": "warn" if cpu >= 95 else "info",
                            "t": f"🧮 CPU 快滿了（{cpu:.0f}%），分給：{cs}。CPU 滿的時候顯示卡、NVENC 也會跟著等，"
                                 "「電腦上其他程式」很多就關掉它們；「解碼／壓縮」多是 ffmpeg 搬畫面，本來就要。"})
        except Exception:
            pass
    try:
        import perfprobe
        sm = perfprobe.summary()
        if sm.get("samples", 0) > 40 and sm["worker"]:
            top = sm["worker"][0]
            out.append({"lv": "info", "t": "🔬 實際抽樣（最近 30 秒，轉檔執行緒的時間）：" + "、".join(f"{k} {v:.0f}%" for k, v in sm["worker"][:6])
                        + f"。最多的是「{top[0]}」。"})
            if sm["others"]:
                out.append({"lv": "info", "t": "同時在跑、會跟轉檔搶 Python 的其他工作（幾成的時間在跑）：" + "、".join(f"{k} {v:.0f}%" for k, v in sm["others"][:5])})
            hint = {"等顯示卡畫完、把拼好的畫面拿回來": "顯示卡本身在忙（拼接畫得慢，或跟解碼、壓縮搶顯示卡）",
                    "接縫融合表（CPU 算）": "每一格都在 CPU 上算接縫的顏色融合（畫質功能），而且要搶 Python 的鎖；可以改成每幾格算一次中間補，畫質幾乎一樣",
                    "動態接縫光流（CPU 算）": "每一格都在 CPU 上算動態接縫光流（後照鏡那種近物的接縫），是最花 CPU 的畫質功能",
                    "把原始畫面送進顯示卡": "原始畫面送進顯示卡太慢（記憶體→顯示卡的頻寬）",
                    "等原始影片解碼": "解碼跟不上（NVDEC 或硬碟）",
                    "等壓縮器收畫面": "NVENC 壓縮跟不上"}.get(top[0])
            if hint and top[0] == "等壓縮器收畫面" and en < 80:
                hint = (f"在等壓縮器，可是 NVENC 只用了 {en:.0f}%：卡的不是顯示卡的壓縮晶片，是壓縮器那個 ffmpeg 收畫面／寫檔慢"
                        "（CPU 太忙，或成品寫到的硬碟慢）。看上面 🧮 CPU 分給誰。")
            if hint:
                out.append({"lv": "warn" if top[1] > 40 else "info", "t": f"👉 {hint}"})
    except Exception:
        pass
    try:
        import autotune
        at = autotune.status()
        if at["on"]:
            if at["done"]:
                out.append({"lv": "ok", "t": f"🧪 自動調校：已經在你的電腦上比完，用最快的一組（{at['best']}）；每 2 小時會再確認一次。"})
            else:
                w_ = at["window"]
                out.append({"lv": "info", "t": f"🧪 自動調校中（只影響速度、畫質一樣）：正在比較「{at['testing']}」，這個時段用 {w_['cfg']}，"
                                              f"已轉 {w_['frames']}/{w_['need']} 格。" + (f"目前量到：{at['runs']}" if at["runs"] else "")})
            for m_ in at["log"][-2:]:
                out.append({"lv": "info", "t": m_})
    except Exception:
        pass
    tm = None
    for j in run:
        t_ = getattr(j, "tm_last", None)
        if t_ and time.time() - t_.get("t", 0) < 900:
            tm = t_
    if tm and tm.get("el"):
        tot = max(1e-6, tm["el"] * 1.0)
        r_, g_, p_ = tm["read"] / tot, tm["gpu"] / tot, tm["put"] / tot
        big = max((r_, "等原始影片解碼（讀原檔）"), (g_, "拼接（畫面送進顯示卡、拼好再拿回來）"), (p_, "等 NVENC 壓縮"))
        out.append({"lv": "info", "t": f"⏱ 上一段（{tm['fps']:.1f} 格/秒、同時 {tm['workers']} 段）每一段的時間：讀原檔 {r_ * 100:.0f}%、拼接 {g_ * 100:.0f}%、"
                                        f"等壓縮 {p_ * 100:.0f}%。最花時間的是「{big[1]}」。"})
    if not [o for o in out if o["lv"] in ("warn", "ok")] and (not phs or any(p not in ("prep", "finish", "copy") for p in phs)):
        out.append({"lv": "info", "t": f"🔧 程式設計上的限制（不是你的電腦不夠力）：CPU {cpu:.0f}%、拼接 {gu:.0f}%、NVENC {en:.0f}%、NVDEC {de:.0f}% 都沒滿。"
                    "每一段是一條流水線：解碼好的 4K 畫面先回到記憶體，Python 一張一張交給顯示卡拼接，再拿回來送去壓縮；"
                    "這條路一次只走一張，所以每一樣都在等別人、都跑不滿。"
                    + ("可以試著把「同時轉檔段數」加一段（顯示記憶體還夠的話），讓更多條流水線一起跑。" if not mt or mu / mt < 0.75 else
                       "顯示記憶體已經用了不少，不建議再多開段數。")
                    + " 讓畫面不用回到記憶體、直接在顯示卡裡傳的改法，我之後會再研究。"})
    return out


_PR: dict = {}


def _role(cmd: list) -> str:
    """看 ffmpeg 的參數 → 它在做什麼（白話）."""
    c = " ".join(cmd)
    lc = c.lower()
    files = [os.path.basename(x) for x in cmd if re.search(r"\.(mp4|mkv|wav|jpg|mov)$", x, re.I)]
    f0 = files[0] if files else ""
    side = "前鏡頭" if re.search(r"gpfr|gf\d", f0, re.I) else "後鏡頭" if re.search(r"gpbk|gb\d", f0, re.I) else ""
    if os.path.basename(cmd[0]).lower().startswith("ffprobe"):
        return f"讀影片資訊（長度、解析度）{f0}"
    if "showinfo" in lc:
        return f"🩹 修復專區：把 {side}{f0} 完整讀一遍，找壞掉的地方"
    if "-i -" in c and "rawvideo" in lc:
        out = files[-1] if files else ""
        m = re.search(r"part_(\d+)", out)
        return f"壓縮：把拼好的 360 畫面壓成 H.265（第 {int(m.group(1)) + 1} 段）" if m else "壓縮：把拼好的畫面壓成 H.265"
    if "rawvideo" in lc and (" -" in c.rstrip()[-3:] or "pipe:" in lc):
        return f"解碼：讀{side or '原始影片'}（{f0}）解成畫面，交給顯示卡拼接"
    if "concat" in lc:
        return "合併：把各段接成一支成品"
    if "-frames:v 1" in c or "-vframes 1" in c:
        return f"做預覽圖：從 {f0} 抽一張畫面"
    if "colortag" in lc or "_metadata=" in lc:
        return f"補 360 資訊／色彩標記（不重新轉檔）：{f0}"
    if "-c copy" in c and "-ss" in c:
        return f"🩹 修復：剪出 {f0} 好的片段"
    if ".wav" in lc or "-vn" in c:
        return f"處理聲音：{f0}"
    return f"其他 ffmpeg 工作 {f0}"


_ROLE: dict = {}


def procs() -> list:
    """這個程式開的 ffmpeg／ffprobe：每個在做什麼、吃多少 CPU（％ 是整台電腦的，跟工作管理員一樣）."""
    try:
        import psutil
        me = psutil.Process(os.getpid())
        kids = core.children()
        n = psutil.cpu_count() or 1
    except Exception:
        return []
    out, seen = [], set()
    for k in kids:
        try:
            nm = k.name()
            if not nm.lower().startswith(("ffmpeg", "ffprobe")):
                continue
            pr = _PR.get(k.pid)
            if pr is None or pr.create_time() != k.create_time():
                pr = _PR[k.pid] = k
                pr.cpu_percent(None)
                cpu = None
            else:
                cpu = pr.cpu_percent(None) / n
            seen.add(k.pid)
            rk = (k.pid, pr.create_time())
            if rk not in _ROLE:                       # 做什麼不會變：問一次就記住（讀別的程式的命令列要開它的記憶體）
                _ROLE[rk] = _role(k.cmdline())
            out.append({"pid": k.pid, "name": nm, "role": _ROLE[rk], "cpu": cpu,
                        "mem": k.memory_info().rss})
        except Exception:
            continue
    for pid in list(_PR):
        if pid not in seen:
            _PR.pop(pid, None)
    for rk in [rk for rk in _ROLE if rk[0] not in seen]:
        _ROLE.pop(rk, None)
    out.sort(key=lambda x: -(x["cpu"] or 0))
    return out[:40]


def doing(q) -> dict:
    """🔎 這個程式現在在用 CPU／GPU／NVENC／NVDEC／顯示記憶體／硬碟做什麼（大綱）."""
    out = {k: [] for k in ("cpu", "gpu", "enc", "dec", "vram", "disk")}
    try:
        import history
        for j in [x for x in (q.jobs if q else []) if x.status == "running"]:
            try:
                ph = history.overall(j).get("phase", "")
            except Exception:
                ph = ""
            nm = f"#{j.id} {j.title}"
            msg = (j.message or "")[:40]
            if ph == "copy":
                out["disk"].append(f"{nm}：複製原始素材到中繼 SSD")
                out["cpu"].append(f"{nm}：等素材複製（幾乎不用 CPU）")
            elif ph == "prep":
                out["cpu"].append(f"{nm}：轉檔前準備 — {msg or '對齊接縫、分析顏色／白平衡、處理聲音'}")
                out["dec"].append(f"{nm}：抽幾張畫面出來分析")
                out["disk"].append(f"{nm}：讀原始素材")
            elif ph == "finish":
                out["cpu"].append(f"{nm}：收尾 — 合併各段、寫入 360 資訊、檢查")
                out["disk"].append(f"{nm}：寫成品、搬到成品資料夾")
            else:
                det = getattr(j, "detail", "") or ""
                out["cpu"].append(f"{nm}：搬畫面 — 讀解碼好的畫面交給顯示卡、拼好的再送去壓縮（{det}）" if det else
                                  f"{nm}：搬畫面 — 讀解碼好的畫面交給顯示卡、拼好的再送去壓縮")
                out["dec"].append(f"{nm}：解碼前、後鏡頭原始影片")
                out["gpu"].append(f"{nm}：拼接 — 前後鏡頭貼成 360、調色、亮度、防震")
                out["enc"].append(f"{nm}：壓縮成 H.265 成品（每段一個編碼器）")
                out["vram"].append(f"{nm}：拼接用的畫面暫存＋編碼器（同時轉的段數越多越大）")
                out["disk"].append(f"{nm}：讀原始素材、寫各段暫存檔")
    except Exception:
        pass
    extra = []
    try:
        import staging
        t = staging.status_text() if core.cfg("cache_dir") else ""
        if t and "閒置" not in t:
            out["disk"].append("中繼 SSD：" + t[:60])
    except Exception:
        pass
    try:
        import repair
        if repair._S.get("busy"):
            extra.append(("cpu", "🩹 修復專區：" + (repair._S.get("cur") or "處理中")))
            extra.append(("dec", "🩹 修復專區：完整解碼檢查壞掉的地方"))
    except Exception:
        pass
    try:
        import outcheck
        if outcheck._C.get("scanning"):
            extra.append(("cpu", f"🧪 成品健檢：{outcheck._C.get('done')}/{outcheck._C.get('total')}"))
    except Exception:
        pass
    if _MS.get("busy"):
        extra.append(("cpu", "📂 讀取勾選資料夾的影片資訊：" + (_MS.get("msg") or "")))
    try:
        import framepair
        n_ = len(framepair._S.get("busy") or ()) + len(framepair._S.get("todo") or ())
        if n_:
            extra.append(("cpu", f"🖼 做快速轉檔的預覽圖（ffmpeg 抽前後鏡頭畫面，還有 {n_} 張）"))
    except Exception:
        pass
    for k, t in extra:
        out[k].append(t)
    return out


def bg_status() -> dict:
    """🖥 背景: what the computer is doing (TikLive 後台狀態 format)."""
    q = _queue()
    conv, auto = [], []
    for j in (list(q.jobs) if q else []):
        if j.status not in ("running", "queued", "paused"):
            continue
        st = "run" if j.status == "running" else "wait"
        sub = (f"{j.fps:.1f} fps · 剩 {core.fmt_dur(j.eta)} · {getattr(j, 'detail', '')}" if st == "run" and j.eta
               else ("已暫停" if j.status == "paused" else (j.message or "排隊中")))
        item = {"id": str(j.id), "state": st, "text": f"#{j.id} {j.title} · {os.path.basename(j.output or '')}",
                "sub": sub, "pct": round(j.progress * 100, 1) if st == "run" else None, "cancel": True}
        (auto if j.opts.get("auto") else conv).append(item)
    relay = []
    try:
        import staging
        st_ = staging._state
        c, m = st_.get("copy"), st_.get("move")
        if c:
            relay.append({"id": "copy", "state": "run", "text": "預先複製素材 " + os.path.basename(c["src"]),
                          "sub": f"{core.fmt_bytes(c['done'])} / {core.fmt_bytes(c['total'])}",
                          "pct": round(c["done"] / max(1, c["total"]) * 100, 1)})
        if m:
            relay.append({"id": "move", "state": "run", "text": "搬運成品 " + os.path.basename(m["src"]),
                          "sub": f"{core.fmt_bytes(m['done'])} / {core.fmt_bytes(m['total'])}",
                          "pct": round(m["done"] / max(1, m["total"]) * 100, 1)})
        root = staging.root()
        if root:
            for mk in sorted((root / "done").glob("*.dest")):
                if not m or os.path.basename(m["src"]) != mk.name[:-5]:
                    relay.append({"id": mk.name, "state": "wait", "text": "等待搬運 " + mk.name[:-5], "sub": ""})
        note = st_.get("note") or ""
    except Exception:
        note = ""
    secs = [{"key": "conv", "title": "🎞 轉檔", "note": "一次轉一支；同一支會同時轉幾段", "items": conv},
            {"key": "auto", "title": "✦ 全自動分析", "note": "對齊、防震、方向、調色，分析完自動排轉檔", "items": auto},
            {"key": "relay", "title": "💽 中繼 SSD", "note": note or "素材先複製到 SSD、成品背景搬到成品資料夾",
             "items": relay}]
    from jobs import in_schedule
    guard = "" if in_schedule() else "不在轉檔時段，等時間到自動開始"
    return {"sections": secs, "guard": guard}


def bg_cancel(key: str, id_: str) -> dict:
    if key in ("conv", "auto") and str(id_).isdigit():
        q = _queue()
        if q:
            q.cancel(int(id_))
            return {"ok": True, "message": "已取消"}
    return {"ok": False, "message": "這一項不能取消"}


def badge() -> dict:
    q = _queue()
    js = list(q.jobs) if q else []
    return {"ok": True, "files": sum(1 for j in js if j.status == "done" and not j.opts.get("auto")),
            "pend": 0, "run": sum(1 for j in js if j.status == "running"),
            "wait": sum(1 for j in js if j.status == "queued"), "stuck": _stuck()}


def _stuck() -> dict:
    try:
        import freezewatch
        return freezewatch.stuck_info()
    except Exception:
        return {"sec": 0}


def restart_app() -> dict:
    """🔄 主程式卡住、電腦前面按不動時，從手機重新啟動：先存佇列、停掉 FFmpeg，3 秒後重新開程式（轉到一半的會從中斷處繼續）."""
    import subprocess
    import sys as _sys
    try:
        q = _queue()
        if q is not None:
            for j in q.jobs:
                if j.status == "running":
                    j.status, j.message = "queued", "主程式重新啟動：從中斷處繼續"
            q._save_now()
    except Exception as e:
        core.log(f"restart_app save: {e}")
    try:
        for ch in core.children(0):
            try:
                ch.kill()
            except Exception:
                pass
    except Exception:
        pass
    exe = _sys.executable
    core.log(f"🔄 手機要求重新啟動主程式（主程式卡住 {_stuck().get('sec', 0)} 秒）", "freeze_log.txt")
    try:
        if os.name == "nt":
            subprocess.Popen(f'cmd /c timeout /t 3 /nobreak >nul & start "" "{exe}"', shell=True,
                             creationflags=0x08000000, close_fds=True)
        else:
            subprocess.Popen([exe] + _sys.argv, close_fds=True)
    except Exception as e:
        return {"ok": False, "message": f"開不起新的：{e}"}
    threading.Timer(0.8, lambda: (core.settings_flush(), __import__('projects').flush(), core.log_flush(), __import__('faulthandler').disable(), os._exit(0))).start()
    return {"ok": True, "message": "主程式 3 秒後重新開（轉到一半的會從中斷處繼續）"}


def issues() -> dict:
    """📋 LOG 與問題: self check, recent problems, what the program did by itself."""
    import re as _re
    import shutil as _sh
    checks = []
    try:
        import ffm
        checks.append(["ok", "FFmpeg", ffm.version()[:60]])
        import jobs as _jobs
        enc = _jobs.encoders() if hasattr(_jobs, "encoders") else (ffm.encoders() if hasattr(ffm, "encoders") else {})
        nv = (enc.get("hevc_nvenc") or {}).get("ok")
        checks.append(["ok" if nv else "warn", "NVENC 顯示卡編碼", "可以用" if nv else "不能用（會改用 CPU，比較慢）"])
    except Exception as e:
        checks.append(["bad", "FFmpeg", str(e)])
    for label, path in (("成品資料夾", str(_out_folder() or "")), ("中繼 SSD", core.cfg("cache_dir") or "")):
        if not path:
            continue
        try:
            u = _sh.disk_usage(path)
            pct = u.used / u.total * 100
            checks.append(["bad" if u.free < 20e9 else "warn" if pct > 90 else "ok", f"{label}空間",
                           f"剩 {core.fmt_bytes(u.free)}（已用 {pct:.0f}%）· {path}"])
        except OSError as e:
            checks.append(["bad", label, f"讀不到：{e}"])
    from jobs import in_schedule
    sch = core.cfg("schedule") or {}
    if sch.get("on"):
        checks.append(["ok" if in_schedule() else "warn", "轉檔時段",
                       f"{sch.get('start')}～{sch.get('end')}（{'現在可以轉' if in_schedule() else '現在不在時段內'}）"])
    errs, acts = [], []
    now = time.time()
    try:
        with open(core.LOG_DIR / "job_log.txt", "rb") as f_:      # 只讀最後 600 KB（檔案很大時不整個讀進來）
            f_.seek(0, 2)
            f_.seek(max(0, f_.tell() - 600_000))
            txt = f_.read().decode("utf-8", errors="replace")
    except OSError:
        txt = ""
    cur = None
    for line in txt.splitlines():
        m = _re.match(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)", line)
        if m:
            try:
                t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
            msg = m.group(2)
            cur = None
            if now - t > 7 * 86400:
                continue
            if "FAILED" in msg:
                cur = {"t": t, "title": msg[:160], "detail": ""}
                errs.append(cur)
            elif _re.search(r"retry|改存成|moved|空間不足|spatial audio skipped|auto tone|無聲音", msg):
                acts.append({"t": t, "auto": True, "msg": msg[:200]})
        elif cur is not None and line.strip() and len(cur["detail"]) < 600:
            cur["detail"] += line.strip()[-200:] + "\n"
    return {"checks": checks, "errors": errs[-30:][::-1], "actions": acts[-60:][::-1]}


def _export_dir() -> Path:
    d = core.LOG_DIR / "exports"
    d.mkdir(parents=True, exist_ok=True)
    try:                                   # ☁ 自動上傳每 30 分鐘一個：只留最近 40 個
        fs = sorted(d.glob("FS_LOG_*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in fs[40:]:
            p.unlink(missing_ok=True)
    except OSError:
        pass
    return d


def logx_make(minutes=None, t_from=None, t_to=None) -> dict:
    """📤 匯出 LOG: lines of every log in the time range + settings (no PIN) + queue, as one zip."""
    import re as _re
    import zipfile
    to = float(t_to) if t_to else time.time()
    fr = float(t_from) if t_from else to - float(minutes or 30) * 60
    name = time.strftime("FS_LOG_%Y%m%d_%H%M", time.localtime(fr)) + time.strftime("-%H%M.zip", time.localtime(to))
    out = _export_dir() / name
    lines = 0
    summary = [f"FusionStitch V{core.APP_VERSION} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(fr))} ～ "
               f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(to))}"]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(core.LOG_DIR.glob("*.txt")):
            keep, on = [], False
            try:                                   # 最近幾小時的：大檔只讀後面 16 MB（自動上傳每 30 分鐘一次，不要每次整個檔掃一遍跟轉檔搶 CPU）
                sz = f.stat().st_size
                if sz > (16 << 20) and fr > time.time() - 6 * 3600:
                    with f.open("rb") as fh:
                        fh.seek(sz - (16 << 20))
                        txt = fh.read().decode("utf-8", errors="replace")
                else:
                    txt = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for line in txt.splitlines():
                m = _re.match(r"\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]", line)
                if m:
                    try:
                        t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
                        on = fr <= t <= to
                    except ValueError:
                        pass
                if on:
                    keep.append(line)
            if keep:
                z.writestr(f.name, "\n".join(keep))
                lines += len(keep)
                summary.append(f"{f.name}：{len(keep)} 行" + (f"，失敗 {sum('FAILED' in x for x in keep)} 次"
                                                             if f.name == "job_log.txt" else ""))
        st = {k: v for k, v in dict(core.settings()).items() if k not in ("web_pin", "web_token", "cloudlog_token", "sched_key")}
        z.writestr("settings.json", json.dumps(st, ensure_ascii=False, indent=1))
        try:
            z.writestr("queue.json", core.QUEUE_FILE.read_text(encoding="utf-8"))
        except OSError:
            pass
        z.writestr("00_摘要.txt", "\n".join(summary))
        try:
            import logsum
            z.writestr("01_給Claude的速度摘要.txt", logsum.make(max(30.0, (to - fr) / 60)))
        except Exception as e:
            z.writestr("01_給Claude的速度摘要.txt", f"（做不出來：{e}）")
    return {"name": name, "bytes": out.stat().st_size, "lines": lines, "summary": "\n".join(summary),
            "from": time.strftime("%m/%d %H:%M", time.localtime(fr)), "to": time.strftime("%m/%d %H:%M", time.localtime(to))}


def logx_list() -> dict:
    fs = sorted(_export_dir().glob("FS_LOG_*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]
    return {"items": [{"name": p.name, "bytes": p.stat().st_size, "t": p.stat().st_mtime} for p in fs]}


def logx_file(name: str) -> bytes | None:
    if not name or "/" in name or "\\" in name or not name.startswith("FS_LOG_"):
        return None
    p = _export_dir() / name
    return p.read_bytes() if p.is_file() else None


def changelog_full() -> dict:
    items = changelog()
    seen = core.cfg("chv_seen")
    if not seen:                                  # first time: everything counts as read
        seen = core.APP_VERSION
        core.set_cfg("chv_seen", seen)
    return {"current": core.APP_VERSION, "seen": seen, "items": items}


def update_status() -> dict:
    return {"current": core.APP_VERSION}


def rollback_list() -> dict:
    import updater
    items = []
    for p in updater.backups()[:12]:
        v = updater.backup_version(p)
        notes = []
        try:
            log = json.loads((p / "CHANGELOG.json").read_text(encoding="utf-8"))
            notes = next((e.get("items", []) for e in log if str(e.get("version")) == v), [])
        except (OSError, ValueError):
            pass
        items.append({"id": p.name, "version": v, "older": core.version_tuple(v) < core.version_tuple(core.APP_VERSION),
                      "time": time.strftime("%m/%d %H:%M", time.localtime(p.stat().st_mtime)), "notes": notes[:8]})
    return {"current": core.APP_VERSION, "pw": False, "items": items}


def rollback_apply(id_: str) -> dict:
    import updater
    p = next((x for x in updater.backups() if x.name == id_), None)
    if not p:
        return {"ok": False, "message": "找不到這個備份"}
    v = updater.backup_version(p)

    def go():
        w = _win()
        cur = updater.backup_current(f"before_rollback_to_V{v}")
        updater.restore(p)
        updater.log_update(f"rollback (phone) V{core.APP_VERSION} -> V{v} ({p.name})")
        w.hot_reload(backup=cur, announce={"from": core.APP_VERSION, "to": v, "items": ["退回舊版"]})
    from PySide6.QtCore import QTimer
    ui(lambda: QTimer.singleShot(300, go))
    return {"ok": True, "to": v, "message": f"退回 V{v} 中"}


# ---------------------------------------------------------------- router
# ---------------------------------------------------------------- 快速轉檔
def quick_state() -> dict:
    import folders
    import history
    import quick_page
    w = _win()
    folder = (w.folder if w else "") or folders.last("footage")
    qp = getattr(w, "quick_page", None) if w else None
    bo = getattr(qp, "_bo", None) if qp is not None else None
    if bo:
        folder = bo                               # 瀏覽上層資料夾中：不顯示舊資料夾的影片
    d = dirs(folder) if folder else dirs("")
    lib = library()
    if bo:
        lib = {**lib, "clips": []}
    q = _queue()
    act = [j for j in (q.jobs if q else []) if j.status in ("running", "queued", "paused")]
    sched = history.schedule(act)
    jobs_ = [{"id": j.id, "title": j.title, "status": j.status, "progress": j.progress, "fps": j.fps,
              "name": os.path.basename(j.output or ""), "detail": getattr(j, "detail", "") or j.message,
              "finish": sched.get(j.id), "eta_ready": bool(getattr(j, "eta_at", None))} for j in act]
    ad = quick_page.advice(folder)
    clips_ = [c for c in lib["clips"] if c["kind"] == "video"]
    extra = clip_extras([c["id"] for c in clips_], lib.get("preset"), ad.get("out") or "")
    for c in clips_:
        c.update(extra["clips"].get(c["id"], {}))
    try:
        import disks
        odrv = disks.info(ad["out"]) if ad.get("out") else None
    except Exception:
        odrv = None
    return {"est_basis": extra["basis"], "out_drive": odrv, "folder": folder, "parent": d.get("parent"), "dirs": [x for x in d.get("dirs", [])
                                                                  if os.path.basename(x).lower() != "stitched"],
            "recent": folders.recent(), "clips": clips_,
            "preset": lib.get("preset"), "presets": lib.get("presets", []),
            "out_mode": core.cfg("out_folder_mode") or "beside", "out": ad["out"], "out_fixed": core.cfg("out_folder") or "",
            "tip": ad["tip"], "level": ad["level"], "relay_on": ad["relay_on"], "relay": ad["relay"], "jobs": jobs_,
            "all_finish": all_finish(act)}


_AF = {"t": 0.0, "k": None, "v": None}


def all_finish(act) -> dict | None:
    """⏱ 預計幾點全部完成（在跑＋排隊；暫停的不算）。手機每 2～3 秒問一次：5 秒內重用上次算的."""
    import history
    js = [j for j in act if j.status in ("running", "queued")]
    k = tuple(j.id for j in js)
    if k == _AF["k"] and time.time() - _AF["t"] < 5:
        return _AF["v"]
    _AF.update(t=time.time(), k=k, v=_all_finish(js, history))
    return _AF["v"]


def _all_finish(js, history):
    if not js:
        return None
    sch = history.schedule(js)
    ts = [t for t in sch.values() if t]
    if not ts:
        return None
    return {"at": max(ts), "n": len(js), "partial": len(ts) < len(js)}


_CX = {"k": None, "t": 0.0, "v": None}


def clip_extras(ids: list, preset: str | None, out_dir: str | None = None) -> dict:
    """（同一個資料夾、同一批影片 8 秒內重用：手機每 3 秒問一次，幾百支每次都算會跟轉檔搶 CPU）
    還在做預覽圖的時候 2 秒就重算，畫面才會跟著出現."""
    k = (tuple(ids), preset, out_dir)
    v = _CX["v"]
    if v is not None and _CX["k"] == k:
        busy = any(r.get("pair") not in ("ok", "bad", "fail", "failed") for r in v["clips"].values())
        if time.time() - _CX["t"] < (2.0 if busy else 8.0):
            return v
    v = _clip_extras(ids, preset, out_dir)
    _CX.update(k=k, t=time.time(), v=v)
    return v


def _clip_extras(ids: list, preset: str | None, out_dir: str | None = None) -> dict:
    """Per clip: picture state, problem, original size, expected output size and ✓ converted before."""
    import donemark
    import framepair
    import history
    import problems
    w = _win()
    if out_dir is None:
        try:
            import quick_page
            out_dir = quick_page.advice(w.folder)["out"] if w and w.folder else ""
        except Exception:
            out_dir = ""
    dfs = donemark.folders_for(out_dir or "")
    allc = (w.clips or {}) if w else {}
    rows, items = {}, []
    for cid in ids:
        c = allc.get(cid)
        if not c:
            continue
        meta = (w.meta or {}).get(cid) or {}
        cc = dict(c, duration=meta.get("duration"))
        framepair.request(cc)                       # in list order, one at a time
        pr = problems.check(c, meta)
        src = history.source_bytes(c)
        rows[cid] = {"pair": framepair.state(cc), "problem": pr, "src": src}
        try:
            rows[cid]["done"] = donemark.find(c, meta, src, dfs)
        except Exception:
            rows[cid]["done"] = None
        fb = 0.0
        try:
            import jobs
            presets = jobs.all_presets()
            pre = presets.get(preset or "youtube", jobs.PRESETS["youtube"])
            if meta.get("duration"):
                wd = int(pre.get("width") or min(5376, pre.get("max_width") or 5376))
                fb = jobs.estimate_bytes(pre, wd, wd // 2, float(meta.get("fps") or 29.97), float(meta["duration"]))
        except Exception:
            pass
        items.append((cid, {"src": src, "fallback": fb}))
    be = history.batch_estimate([x for _c, x in items], preset)
    st = be["stats"]
    for (cid, it), m in zip(items, be["per"]):
        if st.get("n", 0) >= 3 and it["src"]:
            rows[cid].update(est=m, est_lo=it["src"] * st["lo"], est_hi=it["src"] * st["hi"])
        else:
            rows[cid].update(est=m, est_lo=m * 0.75, est_hi=m * 1.35)
    return {"clips": rows, "basis": be["basis"]}


def problem_action(cid: str, action: str) -> dict:
    import problems
    w = _win()
    c = (w.clips or {}).get(cid) if w else None
    if not c:
        return {"ok": False, "message": "找不到這支影片"}
    meta = (w.meta or {}).get(cid) or {}
    if action == "mark":
        problems.mark(c)
        return {"ok": True, "message": f"{c['name']} 已移到問題檔案"}
    if action == "release":
        problems.release(c)
        return {"ok": True, "message": f"{c['name']} 已移回影片清單"}
    if action == "recheck":
        problems.recheck(dict(c, duration=meta.get("duration")))
        return {"ok": True, "message": f"重新讀取 {c['name']}…"}
    return {"ok": False}


def quick_open(path: str) -> dict:
    import folders
    if not path or not os.path.isdir(path):
        return {"ok": False, "message": "找不到這個資料夾"}
    def go():
        w = _win()
        qp = getattr(w, "quick_page", None)
        if qp is not None:
            qp.open_folder(path)                  # 上層資料夾只列子資料夾，不讀全部影片
        else:
            folders.remember("footage", path)
            w.library.scan(path)
    ui(go)
    return {"ok": True}


def quick_out(mode: str, path: str) -> dict:
    if mode == "custom":
        if not path or not os.path.isdir(path):
            return {"ok": False, "message": "找不到這個資料夾"}
        core.set_cfg("out_folder", path)
        import folders
        folders.remember("output", path)
    core.set_cfg("out_folder_mode", "custom" if mode == "custom" else "beside")
    w = _win()
    if w is not None:
        w._out_cache = (0, None, [])
    return {"ok": True}


def quick_ssd(on: bool) -> dict:
    import quick_page
    d = quick_page.set_relay(bool(on))
    if on and not d:
        return {"ok": False, "message": "找不到 SSD，請在電腦上選中繼資料夾"}
    return {"ok": True, "message": ("SSD 加速已開啟：" + d) if on else "SSD 加速已關閉"}


def handle(method: str, path: str, query: dict, body: dict, remote) -> tuple:
    """-> (code, content-type, bytes) or None when the path is not ours."""
    def J(o, code=200):
        return code, "application/json; charset=utf-8", json.dumps(o, ensure_ascii=False).encode()
    try:
        if method == "GET":
            if path == "/api/quick":
                return J(quick_state())
            if path == "/api/library":
                return J(library())
            if path == "/api/queue":
                return J(queue_state())
            if path == "/api/cloud":
                import cloudupd
                return J(cloudupd.status())
            if path == "/api/outcheck":
                import outcheck
                return J(outcheck.status())
            if path == "/api/hs":
                import hsbridge
                return J(hsbridge.status())
            if path == "/api/colortag":
                import colortag
                return J(colortag.status())
            if path == "/api/outputs":
                return J(outputs(str(query.get("dir", "") or "")))
            if path == "/api/dirs":
                return J(dirs(query.get("path", "")))
            if path == "/api/log":
                return J(log_tail(query.get("name", "job_log.txt")))
            if path == "/api/changelog":
                return J(changelog())
            if path == "/api/settings":
                return J(settings())
            if path == "/api/dispatch/btn":              # 🚦 效能調度公版按鈕（只讀；url 當場算，不存、不寫紀錄）
                import dispatch
                return J(dispatch.btn())
            if path == "/api/mpair":
                b = multi_pair(query.get("mid", [""])[0] if isinstance(query.get("mid"), list) else query.get("mid", ""))
                return (200, "image/jpeg", b) if b else (404, "text/plain", b"")
            if path == "/api/clippair":
                b = clip_pair(query.get("id", ""))
                return (200, "image/jpeg", b) if b else (404, "text/plain", b"")
            if path == "/api/joblive":
                b = job_live(query.get("id", "") if not isinstance(query.get("id"), list) else query["id"][0])
                return (200, "image/jpeg", b) if b else (404, "text/plain", b"")
            if path == "/api/jobpair":
                b = job_pair(query.get("id", ""))
                return (200, "image/jpeg", b) if b else (404, "text/plain", b"")
            if path == "/api/clipthumb":
                b = clip_thumb(query.get("id", ""))
                return (200, "image/jpeg", b) if b else (404, "text/plain", b"")
            if path == "/api/cm/status":
                import colormatch
                st = colormatch.status()
                w = _win()
                outs = [o["name"] for o in outputs()["items"] if o["video"]]
                guess = None
                if w and outs:
                    guess = {o: colormatch.guess_clip(o, w.clips or {}) for o in outs}
                return J({**st, "outputs": outs, "guess": guess})
            if path == "/api/cm/preview":
                import colormatch
                p_ = colormatch.lut_dir() / "gopro_match_preview.jpg"
                return (200, "image/jpeg", p_.read_bytes()) if p_.exists() else (404, "text/plain", b"")
            if path == "/api/perf":
                return J(perf_data())
            if path == "/api/bg":
                return J(bg_status())
            if path == "/api/badge":
                return J(badge())
            if path == "/api/issues":
                return J(issues())
            if path == "/api/logx/make":
                return J(logx_make(query.get("min"), query.get("from"), query.get("to")))
            if path == "/api/logsum":
                import logsum
                return J({"text": logsum.make(float(query.get("min") or 120))})
            if path == "/api/logx/list":
                return J(logx_list())
            if path == "/api/logx/dl":
                b = logx_file(query.get("f", ""))
                return (200, "application/zip", b) if b else (404, "text/plain", b"")
            if path == "/api/changelog2":
                return J(changelog_full())
            if path == "/api/update/status":
                return J(update_status())
            if path == "/api/update/rollback":
                return J(rollback_list())
            if path == "/api/outthumb":
                b = output_thumb(query.get("name", ""))
                return (200, "image/jpeg", b) if b else (404, "text/plain", b"")
            return None
        if path == "/api/restart_app":               # 🔄 主程式卡住時從手機重新啟動
            if not body.get("confirm"):
                return J({"ok": False, "message": "要確認"})
            return J(restart_app())
        if path == "/api/safemode":                  # 🛟 安全模式開關
            core.set_cfg("safe_mode", bool(body.get("on")))
            core.set_cfg("fail_streak", 0)
            return J({"ok": True, "message": "安全模式：" + ("開（用原本的做法）" if body.get("on") else "關（用新的加速做法）")})
        if path == "/api/repair":                    # 🩹 修復專區
            import repair
            a = body.get("action")
            if a in ("analyse", "fix"):
                return J(repair.start(a, list(body.get("ids") or [])))
            if a == "stop":
                return J(repair.stop())
            if a == "open":
                return J(quick_open(str(body.get("path") or "")))
            return J(repair.listing(str(body.get("folder") or "")))
        if path == "/api/quick/multi":
            return J(quick_multi(body.get("dirs") or [], bool(body.get("force"))))
        if path == "/api/quick/multi/queue":
            return J(multi_queue(body.get("mids") or [], body.get("preset")))
        if path == "/api/quick/multi/fail":
            return J(multi_fail(body.get("mids") or []))
        if path == "/api/quick/open":
            return J(quick_open(str(body.get("path") or "")))
        if path == "/api/quick/out":
            return J(quick_out(str(body.get("mode") or ""), str(body.get("path") or "")))
        if path.startswith("/api/cloud/"):
            import cloudupd
            act_ = path.rsplit("/", 1)[1]
            if act_ == "check":
                threading.Thread(target=lambda: cloudupd.check(manual=True), daemon=True, name="FSCloudChk").start()
                return J({"ok": True, "message": "檢查中…"})
            if act_ == "update":
                return J(cloudupd.update(force=bool(body.get("force"))))
            if act_ == "skip":
                return J(cloudupd.skip())
            if act_ == "cancel":
                return J(cloudupd.cancel())
            if act_ == "on":
                core.set_cfg("cloud_on", bool(body.get("on")))
                return J({"ok": True, "message": "自動檢查更新：" + ("開" if body.get("on") else "關")})
            return J({"ok": False, "message": "不認得的動作"})
        if path == "/api/outcheck/scan":
            import outcheck
            import outfolders
            d = str(body.get("dir") or "")
            return J(outcheck.scan_async([Path(d)] if d else outfolders.all_()))
        if path == "/api/outcheck/run":
            import outcheck
            return J(outcheck.run_fix(list(body.get("items") or [])))
        if path == "/api/donefolder/rename":
            import donefolder
            return J(donefolder.rename_batch(str(body.get("folder") or ""), bool(body.get("dry", True)), bool(body.get("force"))))
        if path == "/api/donefolder":
            if "fail" in body:
                core.set_cfg("src_fail_move", bool(body.get("fail")))
                return J({"ok": True, "message": "失敗的搬到 fail、資料夾照樣改名：" + ("開" if body.get("fail") else "關")})
            core.set_cfg("src_done_rename", bool(body.get("on")))
            return J({"ok": True, "message": "原檔資料夾轉完自動改名：" + ("開" if body.get("on") else "關")})
        if path == "/api/hs":
            import hsbridge
            return J(hsbridge.act(body))
        if path == "/api/pace":
            if body.get("mode") in ("full", "manual", "smart"):
                core.set_cfg("pace_mode", body["mode"])
            if body.get("pct") is not None:
                core.set_cfg("pace_pct", max(10, min(100, int(body["pct"]))))
            import pace
            pace._cache["t"] = 0
            st = pace.state()
            core.log(f"pace: {pace.label(st)}")
            return J({"ok": True, "message": "轉檔速度：" + pace.label(st)})
        if path == "/api/batch/action":
            import batches
            return J(batches.action([str(x) for x in (body.get("ids") or [])], str(body.get("action") or "")))
        if path == "/api/diag":
            import diag
            return J(diag.report())
        if path == "/api/batch/set":
            return J(batch_set(body))
        if path == "/api/problem":
            return J(problem_action(str(body.get("id") or ""), str(body.get("action") or "")))
        if path == "/api/mkdir":
            return J(make_dir(str(body.get("parent") or ""), str(body.get("name") or "")))
        if path == "/api/quick/ssd":
            return J(quick_ssd(bool(body.get("on"))))
        if path == "/api/library/scan":
            return J(scan(body.get("folder") or (_win().folder if _win() else "")))
        if path == "/api/library/queue":
            return J(queue_clips(list(body.get("ids") or []), body.get("preset")))
        if path == "/api/queue_folders":
            return J(queue_folders([str(x) for x in (body.get("dirs") or [])], body.get("preset")))
        if path == "/api/library/queue_new":
            return J(queue_new(body.get("preset")))
        if path == "/api/library/auto":
            return J(auto(list(body.get("ids") or [])))
        if path.startswith("/api/job/"):
            _, _, _, jid, action = path.split("/")
            return J(job_action(int(jid), action))
        if path.startswith("/api/queue/"):
            return J(queue_action(path.rsplit("/", 1)[1], body.get("value")))
        if path == "/api/outfolders/add":
            import outfolders
            return J(outfolders.add(str(body.get("path") or "")))
        if path == "/api/outfolders/remove":
            import outfolders
            return J(outfolders.remove(str(body.get("path") or "")))
        if path == "/api/outputs/requeue":
            return J(requeue_output(str(body.get("name") or "")))
        if path == "/api/outputs/delete":
            return J(delete_output(str(body.get("name") or "")))
        if path == "/api/bg/cancel":
            return J(bg_cancel(str(body.get("key")), str(body.get("id"))))
        if path == "/api/changelog/seen":
            core.set_cfg("chv_seen", core.APP_VERSION)
            return J({"ok": True})
        if path == "/api/update/rollback":
            return J(rollback_apply(str(body.get("id") or "")))
        if path == "/api/cm/start":
            import colormatch
            w = _win()
            p_ = output_path(str(body.get("ref") or ""))
            c_ = (w.clips or {}).get(str(body.get("clip") or "")) if w else None
            if not p_ or not c_:
                return J({"ok": False, "message": "請選原廠成品和同一段素材"})
            c_ = dict(c_); c_["folder"] = w.folder
            return J(colormatch.start(c_, w.folder, str(p_)))
        if path == "/api/cm/cancel":
            import colormatch
            colormatch._job["cancel"] = True
            return J({"ok": True, "message": "取消中"})
        if path == "/api/route":
            return J(set_route(body.get("cache_dir"), body.get("dest"), body.get("cache_dir2")))
        if path == "/api/settings":
            return J(set_setting(str(body.get("key")), body.get("value")))
        return None
    except Exception as e:
        return J({"ok": False, "message": str(e)}, 200)
