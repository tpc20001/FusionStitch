"""📦 移到 fail：轉不了（或先不要轉）的片段，把它「所有」原始檔搬到素材資料夾裡的 fail 子資料夾.

同一支（同一個 GP 編號）的前鏡頭、後鏡頭、各章節、.WAV 聲音、.LRV、.THM 全部一起搬，
保留原本的 100GFRNT／100GBACK 結構（例 20260417\\fail\\100GFRNT\\GPFR6179.MP4），
之後把 fail 資料夾整個拿去就能再匯入。只搬不刪；fail 資料夾裡的影片不會再出現在清單裡。
"""
from __future__ import annotations

import os
import time

import core
import gentle

FAIL = "fail"


def related(c: dict) -> list[str]:
    """這一支的所有原始檔（同資料夾、同編號）."""
    import clips as clips_mod
    num = str(c.get("num") or "")
    dirs, out = set(), []
    for k in ("front", "back", "wavs"):
        for p in c.get(k) or []:
            dirs.add(os.path.dirname(p))
    for d in sorted(dirs):
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            m = clips_mod.VIDEO_RE.match(n.upper())
            if m and m.group(3) == num:
                out.append(os.path.join(d, n))
    for k in ("front", "back", "wavs"):                 # (名字不照規則的也別漏)
        for p in c.get(k) or []:
            if p not in out and os.path.exists(p):
                out.append(p)
    return out


def move(cs: list[dict], why: str = "") -> dict:
    """把這幾支搬到各自素材資料夾的 fail. 回傳 {ok, moved(支), files, fail:[訊息]}."""
    import srcrec
    moved, files, errs, fronts = 0, 0, [], set()
    for c in cs:
        top = srcrec.top_of_clip(c)
        if not top:
            continue
        dest = os.path.join(top, FAIL)
        n_ok = 0
        for p in related(c):
            rel = os.path.relpath(p, top)
            if rel.startswith(".."):
                rel = os.path.basename(p)
            tgt = os.path.join(dest, rel)
            try:
                os.makedirs(os.path.dirname(tgt), exist_ok=True)
                if os.path.exists(tgt):
                    b, e = os.path.splitext(tgt)
                    tgt = f"{b}_{int(time.time())}{e}"
                gentle.move(p, tgt)                  # 同一顆硬碟＝改名；不同顆慢慢搬，完整才刪
                n_ok += 1
            except OSError as e:
                errs.append(f"{os.path.basename(p)}：{e.strerror or e}")
        if n_ok:
            moved += 1
            files += n_ok
            fronts.update(os.path.normcase(p) for p in c.get("front") or [])
            try:
                with open(os.path.join(dest, "說明.txt"), "a", encoding="utf-8") as f:
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  GP{c.get('num', '')}（{n_ok} 個檔）"
                            f"{'：' + why if why else ''}  — {srcrec.pc()}\n")
            except OSError:
                pass
            core.log(f"failmove: GP{c.get('num')} {n_ok} files -> {dest} {why}", "job_log.txt")
    _drop_jobs(fronts)
    return {"ok": moved > 0, "moved": moved, "files": files, "errors": errs,
            "message": (f"已把 {moved} 支（{files} 個檔）搬到 fail" if moved else "沒有搬到任何檔案")
                       + (f"；{len(errs)} 個檔搬不動（可能正被開著）" if errs else "")}


def _drop_jobs(fronts: set):
    """搬走的片段：佇列裡還在排／暫停／失敗的工作改成取消（不然會一直卡著、或找不到檔）."""
    if not fronts:
        return
    try:
        from PySide6.QtWidgets import QApplication
        q = getattr(QApplication.instance(), "_fs_queue", None)
        if q is None:
            return
        for j in list(q.jobs):
            fs = {os.path.normcase(p) for p in (j.clip.get("front") or [])}
            if fs & fronts and j.status in ("queued", "paused", "error"):
                j.status = "cancelled"
                j.message = "原始檔已搬到 fail"
        q.save()
    except Exception as e:
        core.log(f"failmove jobs: {e}")
