"""📋 共用規則 6：效能調度是使用者的總覽，每個功能都報清楚——多快、手上在做什麼、還有多少、大概還要多久.

每個動作多帶 speed、cur、work、left_s、about（公版客戶端不用換，直接放進 actions）。算不出來的就不送，不亂填。
另外多送（中央還看不懂的會略過，不會壞）：
  ・still／bad／ask：名字和意思照 ComfyRemote V0.4.93 提的，兩套一樣，TikLive 做一次就好
      still＝真的沒動靜幾分鐘（有卡住才帶）、bad＝近一天失敗幾件、ask＝要使用者自己動手才會好的一句話（40 字內）
  ・speed.full：沒有被壓的時候大概幾倍速（看得出「多分一點給它」值不值得）
只放數字和種類，不放檔名、路徑、帳號。
會碰硬碟的（檔案多大、影片多長、放不放得下）都在背景查，查過就記住：硬碟在睡也不會拖到每 5 秒一次的回報。
電腦版、手機版的佇列頁也用這裡的數字（line），兩邊看到的一樣。
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque

import core

DAY = 86400.0
WIN = 120.0                      # 「現在幾倍速」看最近 2 分鐘實際走了多少
STILL_MIN = 8                    # 幾分鐘沒有任何動靜才算卡住（自己的保護是 15 分鐘會放掉重試）
ABOUT = {"stitch": "把 GoPro Fusion 前後兩顆鏡頭的原檔接成 360 影片、轉好就可以傳 YouTube",
         "xfer": "先把素材複製到快的 SSD、轉好的影片再慢慢搬到成品資料夾",
         "fix": "檢查素材有沒有壞掉、剪掉壞的地方、幫轉好的影片補 360 和色彩標記"}
PHASE = {"copy": " 等素材", "prep": " 準備中", "finish": " 合併中"}
_I: dict = {}                    # 工作 id → {"gb","s","miss"}（查過的）
_B = {"busy": False, "t": 0.0, "left": None, "warn": [], "pend": (0, 0)}
_P: dict = {}                    # 工作 id → 上次看到的進度
_W = {"acc": 0.0, "q": deque()}
_LOG = core.PACKAGE_DIR / "xfer_day.json"
_D = {"v": None}
_LK = threading.RLock()


def kind(j) -> str:
    o = j.opts or {}
    if o.get("auto"):
        return "自動分析"
    if (j.clip or {}).get("kind") == "photo":
        return "360照片"
    return "截圖" if o.get("still") is not None else "360影片"


def _phase(j) -> str:
    try:
        import history
        return history.overall(j).get("phase", "")
    except Exception:
        return ""


# ---------------------------------------------------------------- 背景查：多大、多長、放不放得下
def _look(jobs):
    import history
    import media
    try:
        act = [j for j in jobs if j.status in ("running", "queued", "paused")]
        for j in act:
            r = _I.setdefault(j.id, {})
            if "gb" not in r and time.time() >= r.get("re", 0):
                n = history.source_bytes(j.clip or {})
                if n > 0:
                    r["gb"], r["miss"] = n / 1e9, False
                else:                                          # 一個檔都讀不到：10 分鐘後再看（不要一直叫醒硬碟）
                    r["miss"], r["re"] = True, time.time() + 600
            if "s" not in r and kind(j) == "360影片" and not r.get("miss"):
                try:
                    tl = media.timeline_nowait(j.clip["front"])
                    r["s"] = max(1.0, (float(j.opts.get("end") or 0) or tl.duration) - float(j.opts.get("start") or 0))
                except LookupError:
                    pass                                       # 背景讀取中：下次再看
                except Exception:
                    r["s"] = 0.0
        go, left = [j for j in act if j.status != "paused"], None
        if go and len(go) == len(act):
            v = list(history.schedule(go).values())
            if v and all(v):
                left = max(v) - time.time()
        _B["left"] = (time.time(), left)
        import staging
        _B["pend"] = staging.pending_size() if staging.root() is not None else (0, 0)
        _B["warn"] = _warn(jobs)
        ids = {j.id for j in jobs}
        for k in [k for k in list(_I) if k not in ids]:
            _I.pop(k, None)
    except Exception as e:
        core.log(f"boss: {type(e).__name__} {e}")
    finally:
        _B["busy"] = False


def refresh(jobs):
    """該更新就在背景更新一次（平常 30 秒，還有不知道的 15 秒）."""
    with _LK:
        miss = _B["pend"][0] or any("gb" not in _I.get(j.id, {}) for j in jobs if j.status in ("running", "queued", "paused"))
        if _B["busy"] or time.time() - _B["t"] < (15 if miss else 30):
            return
        _B.update(busy=True, t=time.time())
    threading.Thread(target=_look, args=(list(jobs),), daemon=True, name="boss-look").start()


WHY = (("空間", "硬碟空間不夠"), ("找不到", "找不到檔案"), ("讀不到", "素材讀不到"), ("打不開", "素材打不開"), ("解碼", "素材壞掉"),
       ("Invalid", "素材壞掉"), ("moov", "素材壞掉"), ("不完整", "素材壞掉"), ("比應有的短", "素材壞掉"), ("沒有任何進度", "卡住太久"))


def _short_disk(jobs) -> str:
    """排隊的全部轉完，成品硬碟放不放得下；放不下 → 只夠再放幾支."""
    import batches
    sm = batches.summary()
    by = {j.id: j for j in jobs}
    for d in sm.get("drives") or []:
        if not d.get("need") or not d.get("total") or d["after"] >= batches.MARGIN:
            continue
        room, n, spare = d["free"] - batches.MARGIN, 0, False
        for b in sm.get("batches") or []:
            if (b.get("drive") or {}).get("drive") != d["drive"]:
                continue
            spare = spare or d["after"] + float(b.get("spare_free") or 0) >= batches.MARGIN
            for i in b["jobs"]:
                j = by.get(i)
                if j is None or j.status not in ("running", "queued", "paused"):
                    continue
                room -= b["job_size"].get(i, 0) * (1 - (float(j.progress or 0) if j.status != "queued" else 0))
                if room < 0:
                    break
                n += 1
            if room < 0:
                break
        return f"成品硬碟只夠再放 {n} 支" + ("、之後改放備用資料夾" if spare else "、請清出空間")
    return ""


def _warn(jobs) -> list:
    """要使用者處理的事，最要緊的在最前面（不是「被停著」，是放著不管會出事的）."""
    out = []
    if any(j.status == "paused" and getattr(j, "pause_by", "") == "disk" for j in jobs):
        out.append("成品硬碟滿了、清出空間再按繼續")
    elif any(j.status in ("running", "queued") for j in jobs):      # 沒有工作的時候不去問硬碟（讓它睡）
        try:
            s = _short_disk(jobs)
            if s:
                out.append(s)
        except Exception:
            pass
    miss = sum(1 for j in jobs if j.status in ("running", "queued", "paused") and _I.get(j.id, {}).get("miss"))
    if miss:
        out.append(f"{miss} 支的素材讀不到、硬碟可能沒接上")
    bad = [j for j in jobs if j.status == "error"]
    if bad:
        ws = [next((t for k, t in WHY if k in str(j.message)), "") for j in bad]
        w = max(set(ws), key=ws.count)
        out.append(f"{len(bad)} 支轉失敗（{w or '原因看佇列'}）")
    if core.cfg("engine") != "cpu" and any(j.status == "running" and "CPU 拼接" in str(getattr(j, "engine_desc", "")) for j in jobs):
        out.append("沒有用到顯示卡、會很慢")
    if core.cfg("safe_mode"):
        out.append("連續失敗過、現在用保守的方式轉、比較慢")
    return out[:3]


def _sum(js) -> dict:
    """幾 GB、幾小時（有一支還不知道就不報那一欄，不亂填）."""
    out = {}
    g = [_I.get(j.id, {}).get("gb") for j in js]
    if g and all(x is not None for x in g):
        out["gb"] = round(sum(g), 2)
    h = [_I.get(j.id, {}).get("s") for j in js]
    if h and all(h):
        out["h"] = round(sum(h) / 3600, 2)
    return out


# ---------------------------------------------------------------- 360 轉檔
def _now_speed(run) -> float | None:
    """最近 2 分鐘：影片實際走了幾秒 ÷ 花了幾秒（讓路停著的時間也算）."""
    with _LK:                                              # （畫面和回報都會來問）
        t = time.time()
        for j in run:
            s, p = _I.get(j.id, {}).get("s"), float(j.progress or 0)
            o = _P.get(j.id)
            if s and o is not None and p > o:
                _W["acc"] += (p - o) * s
            _P[j.id] = p
        ids = {j.id for j in run}
        for k in [k for k in _P if k not in ids]:
            _P.pop(k, None)
        q = _W["q"]
        if not run:
            q.clear()
            return None
        if not q or t - q[-1][0] >= 1.0:
            q.append((t, _W["acc"]))
        while len(q) > 2 and t - q[1][0] >= WIN:
            q.popleft()
        dt = t - q[0][0]
        if dt < 15 or not any(_I.get(j.id, {}).get("s") for j in run):
            return None
        return round((_W["acc"] - q[0][1]) / dt, 2)


def _day_stitch() -> dict:
    """最近 24 小時：做完幾支、幾小時的影片、平均幾倍速（同時轉兩支的時間不重複算）；full＝沒被壓的那幾支大概幾倍速."""
    import history
    t0, n, sec, iv, full = time.time() - DAY, 0, 0.0, [], []
    for r in reversed(history.records()):
        t = float(r.get("time") or 0)
        d, w = float(r.get("duration") or 0) * float(r.get("speed") or 1), float(r.get("wall") or 0)
        if d > 0 and w > 0:
            if t >= t0:
                n += 1
                sec += d
                iv.append((t - w, t))
            if len(full) < 20 and d > 30 and not r.get("throttled"):
                full.append(d / w)
        if t < t0 and (len(full) >= 20 or t < t0 - 30 * DAY):
            break
    out = {}
    if n:
        busy, end = 0.0, 0.0
        for a, b in sorted(iv):
            busy += max(0.0, b - max(a, end))
            end = max(end, b)
        out = {"avg": round(sec / max(1.0, busy), 2), "n": n, "h": round(sec / 3600, 2)}
    if len(full) >= 3:
        out["full"] = round(sorted(full)[len(full) // 2], 2)
    return out


def _left(js, held) -> int | None:
    v = _B["left"]
    if not v or not v[1] or time.time() - v[0] > 90 or held or not js or any(j.status == "paused" for j in js):
        return None
    return int(max(1, v[1] - (time.time() - v[0])))


def stitch(jobs, held: bool) -> dict:
    refresh(jobs)
    js = [j for j in jobs if j.status in ("running", "queued", "paused")]
    run = [j for j in js if j.status == "running"]
    wait = [j for j in js if j.status != "running"]
    bad = sum(1 for j in jobs if j.status == "error")
    ph = {j.id: _phase(j) for j in run}
    out = {"about": ABOUT["stitch"]}
    sp = _day_stitch()
    now = _now_speed(run)
    if now is not None and not held and (now > 0 or any(p == "encode" for p in ph.values())):
        sp["now"] = now                                    # （只在準備、合併：沒有在轉畫面，不報 0 倍速）
    if sp:
        out["speed"] = dict(sp, unit="倍速")
    if run:
        ps = set(ph.values())
        c = dict({"what": kind(run[0]) + (PHASE.get(next(iter(ps)), "") if len(ps) == 1 else "")}, **_sum(run))
        if len(run) > 1:
            c["n"] = len(run)
        out["cur"] = c
        try:                                              # 準備、合併的時候也會動（不會被當成卡住）
            import history
            out["prog"] = int(sum(history.overall(j)["pct"] for j in run) / len(run) * 100)
        except Exception:
            pass
        bt = [getattr(j, "beat_t", 0) for j in run]
        if not held and all(bt):
            m = int((time.time() - min(bt)) / 60)
            if m >= STILL_MIN:                             # 真的沒有任何動靜（不是慢、也不是被停著）
                out["still"] = m
                out["speed"] = dict(out.get("speed") or {"unit": "倍速"}, now=0)
        if "finish" in ph.values():
            import gentle
            p = gentle.pct("stitch")
            if p is not None:
                out["merge"] = p
    ks = []
    for j in wait:
        if kind(j) not in ks:
            ks.append(kind(j))
    w = [dict({"what": k, "n": sum(kind(j) == k for j in wait)}, **_sum([j for j in wait if kind(j) == k])) for k in ks[:5]]
    if bad:
        w.append({"what": "失敗 要你看", "n": bad})         # 失敗的也要讓老闆看到（現在的畫面只看得到在做、在等、被停）
    if w:
        out["work"] = w
    L = _left(js, held)
    if L:
        out["left_s"] = L
    n = sum(1 for j in jobs if j.status == "error" and time.time() - (getattr(j, "fail_t", 0) or j.created or 0) < DAY)
    if n:
        out["bad"] = n
    a = next((w for w in _B["warn"] if not w.startswith("連續失敗過") and "備用" not in w), "")
    if a:
        out["ask"] = (a + ("、到 FusionStitch 看" if "轉失敗" in a else ""))[:40]
    return out


# ---------------------------------------------------------------- 搬檔、修補：最近 24 小時搬了多少
def _day() -> list:
    if _D["v"] is None:
        try:
            v = json.loads(_LOG.read_text(encoding="utf-8"))
            _D["v"] = [x for x in v if isinstance(x, list) and len(x) == 4]
        except Exception:
            _D["v"] = []
    return _D["v"]


def moved(act: str, nbytes: int, seconds: float) -> None:
    """一件搬完（gentle 會叫）."""
    if act not in ("xfer", "fix") or nbytes < 20e6 or seconds <= 0:
        return
    with _LK:
        v = _day()
        v.append([round(time.time()), act, int(nbytes), round(seconds, 1)])
        _D["v"] = v = [x for x in v if time.time() - x[0] < DAY][-2000:]
        txt = json.dumps(v)
    try:
        core.write_text_safe(_LOG, txt)
    except OSError:
        pass


def _day_mb(act: str) -> dict:
    with _LK:
        v = [x for x in _day() if x[1] == act and time.time() - x[0] < DAY]
    s = sum(x[3] for x in v)
    return {"avg": round(sum(x[2] for x in v) / 1e6 / s, 1), "n": len(v)} if s > 0 else {}


def _mb(act: str, r: dict | None) -> dict:
    sp = _day_mb(act)
    if r and not r["wait"] and r.get("mbs"):
        sp["now"] = round(r["mbs"], 1)
    return sp


def pending() -> int:
    """還有幾個成品等著搬（背景查的）."""
    return int(_B["pend"][0])


def xfer(r: dict | None, held: bool) -> dict:
    import staging
    out = {"about": ABOUT["xfer"]}
    sp = _mb("xfer", r)
    if sp:
        out["speed"] = dict(sp, unit="MB/s")
    left = 0.0
    cs = [("素材", staging._state.get("copy") or staging._state.get("jcopy")), ("成品", staging._state.get("move"))]
    cs = [(k, c) for k, c in cs if c and c.get("total")]    # 兩個都開著：素材先搬（轉檔在等）
    if cs:
        k, c = cs[0]
        out["cur"] = {"what": k, "gb": round(c["total"] / 1e9, 2)}
        out["prog"] = int(c.get("done", 0) / c["total"] * 100)
        left = sum(x["total"] - x.get("done", 0) for _k, x in cs)
    n, size = _B["pend"]
    if n:
        out["work"] = [{"what": "成品", "n": n, "gb": round(size / 1e9, 2)}]
        left += size
    v = sp.get("now") or sp.get("avg")
    if left and v and not held:
        out["left_s"] = int(left / 1e6 / v) + 1
    if r and not r["wait"] and not held and r.get("still", 0) >= STILL_MIN * 60:
        out["still"] = int(r["still"] / 60)
    return out


def fix(r: dict | None) -> dict:
    import colortag
    import repair
    out = {"about": ABOUT["fix"]}
    sp = _mb("fix", r)
    if sp:
        out["speed"] = dict(sp, unit="MB/s")
    c, p = colortag._S, repair._S
    if c.get("busy"):
        tot, done = int(c.get("total") or 0), int(c.get("done") or 0)
        out["cur"] = {"what": "補標記", "n": 1}
        if tot - done > 1:
            out["work"] = [{"what": "補標記", "n": tot - done - 1}]
        if tot:
            out["prog"] = int(done / tot * 100)
    elif p.get("busy"):
        out["cur"] = {"what": "檢查素材", "n": 1}
        out["prog"] = int(min(1.0, float(p.get("frac") or 0)) * 100)
    if r and not r["wait"] and r.get("still", 0) >= STILL_MIN * 60:
        out["still"] = int(r["still"] / 60)
    return out


# ---------------------------------------------------------------- 自己的畫面（電腦版、手機版佇列頁最上面那一行）
def _hr(h: float) -> str:
    return f"{max(1, round(h * 60))} 分鐘" if h < 1 else f"{h:.1f} 小時"


def _gb(g: float) -> str:
    return f"{g / 1000:.1f} TB" if g >= 1000 else f"{g:.0f} GB" if g >= 10 else f"{g:.1f} GB"


def clock(sec: float) -> str:
    """幾點做完（今天 23:10、明天 06:40、12/29 06:40）."""
    import datetime as dt
    now, t = dt.datetime.now(), dt.datetime.now() + dt.timedelta(seconds=sec)
    d = (t.date() - now.date()).days
    return ("今天" if d == 0 else "明天" if d == 1 else f"{t.month}/{t.day}") + t.strftime(" %H:%M")


def view(jobs) -> dict:
    """{"parts": [一段一段的字], "warn": [要處理的]}；沒什麼好說的回空的."""
    try:
        import dispatch
        held = dispatch.hold()
    except Exception:
        held = False
    s = stitch(jobs, held)
    sp, P = s.get("speed") or {}, []
    v = [f"現在 {sp['now']:.1f}" if "now" in sp else "", f"平均 {sp['avg']:.1f}" if "avg" in sp else ""]
    if any(v):
        P.append("・".join(x for x in v if x) + " 倍速")
    if sp.get("n"):
        P.append(f"近一天做完 {sp['n']} 支（影片共 {_hr(sp['h'])}）")
    js = [j for j in jobs if j.status in ("running", "queued", "paused")]
    if js:
        t = _sum(js)
        x = [_gb(t["gb"]) if "gb" in t else "", f"影片共 {_hr(t['h'])}" if "h" in t else ""]
        x = "、".join(y for y in x if y)
        P.append(f"還有 {len(js)} 支" + (f"（{x}）" if x else ""))
    if s.get("left_s"):
        P.append(f"大約{clock(s['left_s'])} 做完")
    return {"parts": P, "warn": list(_B["warn"])}
