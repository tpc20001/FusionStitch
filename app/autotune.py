"""🧪 自動調校：在你的電腦上，邊轉檔邊試幾個「只影響速度、不影響畫質」的開關，留下最快的.

開關（畫面完全一樣，只差在電腦怎麼排工作）：
  depth        顯示卡上同時排幾張畫面（2／3）
  seam_lock    兩條拼接是不是輪流算接縫融合表（開／關）
  seam_thread  接縫融合表是不是放到另一條執行緒，跟等顯示卡重疊（關／開）
做法：一次只比一個開關。所有轉檔條一起用同一組設定跑一個「時段」（約 4 段），量這段時間總共轉了幾格／秒，
然後換另一個值再跑一個時段，輪流各跑 3 次以上；快 3% 以上才換，然後比下一個開關。全部比完就固定用最快的，
之後每 2 小時重比一次最可疑的那個（電腦、素材會變）。結果記在設定 autotune（每台電腦各自的）。
設定 autotune_on = False 可以關掉。
"""
from __future__ import annotations

import statistics
import threading
import time

import core

KNOBS = [("depth", [2, 3, 4]), ("seam_lock", [True, False]), ("seam_thread", [False, True]), ("gil", [2, 5]),
         ("raw_upload", [False, True]), ("dec1", [False, True])]
NAMES = {"depth": "顯示卡排隊張數", "seam_lock": "接縫表輪流算", "seam_thread": "接縫表另開執行緒",
         "gil": "Python 換手間隔", "raw_upload": "原始畫面直接送顯示卡（不佔 Python 的鎖）",
         "dec1": "硬體解碼只用 1 條 CPU 執行緒"}
WIN_FRAMES = 3600          # 一個時段約幾格（2 條 × 2 段 × 900 格）
MIN_RUNS = 3
GAIN = 1.03
RECHECK_S = 2 * 3600
_L = threading.Lock()
_W = {"cfg": None, "t0": 0.0, "frames": 0, "val": None}


def on() -> bool:
    return core.cfg("autotune_on") is not False and not core.cfg("safe_mode")


def _state() -> dict:
    st = core.cfg("autotune") or {}
    st.setdefault("best", {"depth": 3, "seam_lock": True, "seam_thread": False})
    st["best"].setdefault("gil", 2)
    st["best"].setdefault("raw_upload", False)
    st["best"].setdefault("dec1", False)
    st.setdefault("i", 0)
    st.setdefault("runs", {})
    st.setdefault("done", False)
    st.setdefault("t_done", 0)
    st.setdefault("log", [])
    if st["done"] and st["runs"]:                 # 新版本多了要比的項目：接著比新的那幾項
        miss = [i for i, (k, vs) in enumerate(KNOBS) if any(str(v) not in st["runs"].get(k, {}) for v in vs)]
        if miss:
            st.update(done=False, i=miss[0])
    return st


def _save(st):
    core.set_cfg("autotune", st)


def current() -> dict:
    """這一段要用的設定（轉檔條每段開始前來拿）."""
    if not on():
        return {}
    with _L:
        st = _state()
        if st["done"] and time.time() - st.get("t_done", 0) > RECHECK_S:
            st.update(done=False, i=0, runs={})
            _save(st)
        if _W["cfg"] is None:
            _new_window(st)
        return dict(_W["cfg"])


def _new_window(st):
    cfg = dict(st["best"])
    val = None
    if not st["done"]:
        k, vals = KNOBS[st["i"] % len(KNOBS)]
        runs = st["runs"].get(k, {})
        # 跑得最少次的那個值先跑（輪流）
        val = min(vals, key=lambda v: len(runs.get(str(v), [])))
        cfg[k] = val
    _W.update(cfg=cfg, t0=time.time(), frames=0, val=val)


def report(frames: int):
    """一段做完：算進這個時段. 時段滿了 → 記錄速度、換下一個值."""
    if not on() or frames <= 0:
        return
    with _L:
        if _W["cfg"] is None:
            return
        _W["frames"] += frames
        if _W["frames"] < WIN_FRAMES:
            return
        fps = _W["frames"] / max(1.0, time.time() - _W["t0"])
        st = _state()
        if not st["done"] and _W["val"] is not None:
            k, vals = KNOBS[st["i"] % len(KNOBS)]
            runs = st["runs"].setdefault(k, {})
            runs.setdefault(str(_W["val"]), []).append(round(fps, 2))
            if all(len(runs.get(str(v), [])) >= MIN_RUNS for v in vals):
                med = {v: statistics.median(runs[str(v)]) for v in vals}
                cur = st["best"][k]
                win = max(vals, key=lambda v: med[v])
                if win != cur and med[win] >= med[cur] * GAIN:
                    st["best"][k] = win
                msg = (f"🧪 自動調校：{NAMES[k]} " + "、".join(f"{_vtxt(k, v)} {med[v]:.2f} 格/秒" for v in vals)
                       + f" → 用 {_vtxt(k, st['best'][k])}")
                core.log(msg, "job_log.txt")
                st["log"] = (st["log"] + [{"t": round(time.time()), "msg": msg}])[-20:]
                st["i"] += 1
                if st["i"] >= len(KNOBS):
                    st.update(done=True, t_done=time.time())
                    core.log(f"🧪 自動調校完成：{_cfg_txt(st['best'])}", "job_log.txt")
            _save(st)
        _W["cfg"] = None
        _new_window(st)


def _vtxt(k, v):
    if k == "depth":
        return f"{v} 張"
    if k == "gil":
        return f"{v} ms"
    return "開" if v else "關"


def _cfg_txt(c: dict) -> str:
    return "、".join(f"{NAMES[k]} {_vtxt(k, c[k])}" for k, _v in KNOBS if k in c)


def status() -> dict:
    st = _state()
    k = KNOBS[st["i"] % len(KNOBS)][0] if not st["done"] else None
    return {"on": on(), "done": st["done"], "best": _cfg_txt(st["best"]), "testing": NAMES.get(k) if k else None,
            "runs": {NAMES[kk]: {_vtxt(kk, v if kk in ("depth", "gil") else v == "True"): r for v, r in rv.items()}
                     for kk, rv in st["runs"].items() if kk in NAMES},
            "window": {"cfg": _cfg_txt(_W["cfg"]) if _W["cfg"] else "", "frames": _W["frames"], "need": WIN_FRAMES},
            "log": [x["msg"] for x in st["log"][-5:]]}


def apply_process(cfg: dict):
    """整個程式的開關（不是每條拼接各自的）：Python 換手間隔."""
    if "gil" in cfg:
        import sys
        v = max(1, min(10, int(cfg["gil"]))) / 1000.0
        if abs(sys.getswitchinterval() - v) > 1e-6:
            sys.setswitchinterval(v)


# ---------------------------------------------------------------- 一支影片同時轉幾段（以「支」為單位比）
def job_parts(user: int) -> int:
    """這一支要同時轉幾段：先用你設的；也試少一段（和顯示記憶體很空時多一段），各 3 支以上，快 3% 才換."""
    user = max(1, min(3, int(user or 2)))
    if not on():
        return user
    with _L:
        st = _state()
        jp = st.setdefault("jobs", {"user": user, "runs": {}, "best": user})
        if jp.get("user") != user:                       # 你改了設定：重新比
            jp.update(user=user, runs={}, best=user)
            _save(st)
        cands = [user] + ([user - 1] if user > 1 else [])
        try:
            from PySide6.QtWidgets import QApplication
            pf = getattr(QApplication.instance(), "_fs_perf", None)
            g = (pf.snapshot()[0].get("gpu") or {}) if pf else {}
            if user < 3 and g.get("mem_total") and g.get("mem_used", 0) / g["mem_total"] < 0.5:
                cands.append(user + 1)
        except Exception:
            pass
        runs = jp["runs"]
        todo = [c for c in cands if len(runs.get(str(c), [])) < MIN_RUNS]
        if todo:
            return min(todo, key=lambda c: len(runs.get(str(c), [])))
        return int(jp.get("best", user))


def job_done(n: int, fps: float):
    """一支轉完：記下「同時 n 段」這支的拼接速度（格／秒）."""
    if not on() or not fps:
        return
    with _L:
        st = _state()
        jp = st.setdefault("jobs", {"user": n, "runs": {}, "best": n})
        r = jp["runs"].setdefault(str(n), [])
        r.append(round(float(fps), 2))
        del r[:-6]
        done = {k: statistics.median(v) for k, v in jp["runs"].items() if len(v) >= MIN_RUNS}
        if len(done) >= 2:
            user = str(jp.get("user"))
            base = done.get(user, max(done.values()))
            win = max(done, key=lambda k: done[k])
            nb = int(win) if done[win] >= base * GAIN else int(jp.get("user"))
            if nb != jp.get("best"):
                msg = ("🧪 自動調校：一支同時轉幾段 " + "、".join(f"{k} 段 {v:.2f} 格/秒" for k, v in sorted(done.items()))
                       + f" → 用 {nb} 段")
                core.log(msg, "job_log.txt")
                st["log"] = (st["log"] + [{"t": round(time.time()), "msg": msg}])[-20:]
            jp["best"] = nb
        _save(st)
