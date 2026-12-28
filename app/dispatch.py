"""🚦 效能調度（Dispatch）公版 v3：FusionStitch 這邊的接法.

公版客戶端 sched_client.py 是從 TikLive 照抄的（一字不改）；這個檔只做 FusionStitch 自己的部分：
  ・設定：sched_urls（中央網址，照順序試）、sched_key（金鑰，只存在本機 settings.json）、sched_machine（看不出是哪台才用）
  ・整套只有一個 Dispatch（D()）；動作：stitch（360 轉檔）、xfer（中繼複製和搬成品）、fix（補標記、檢查修補）
  ・開始一支之前 gate_new()（中央點頭才開）；轉的時候每格看 go()；份量用 share／cpu_share
  ・被停著：停在那一格等、照實報 wait；超過 10 分鐘或中央要卸 → 放回排隊把顯示卡讓出來（不算失敗）
  ・按「放行（照常）」：這邊以前的暫停、重試等待解開一次，之後照順位、照轉檔時段
  ・按「強制繼續」：再加上握手叫停、轉檔時段都不管，直到按放行或先停；硬碟滿、記憶體不夠這種保護照舊
  ・會停住轉檔的地方全在這裡：效能調度、使用者按暫停、轉檔時段、握手、剛打開等 3 分鐘、失敗等重試、匯入中、記憶體保護、硬碟滿
  ・舊的 Lv／上限／優先畫面 V2.94.0 拿掉了（ui 3）：先後、份量、停不停只有「效能調度」能調，這邊只顯示
  ・不是照中央的時候（沒設定、連不到、總開關關著）一律放行，照原本的握手（app_handshake）跑 —— 絕不卡死
隱私：金鑰、帶 #v= 的網址不寫進 LOG、回報、試算表；note 只放數字（第幾支、幾倍速）。
"""
from __future__ import annotations

import re
import sys
import threading
import time

import core

APP = "FusionStitch"
ACT = "stitch"
_S = {"d": None, "want": 0.0, "lock": threading.Lock(), "seen": set(), "starting": False}


def urls() -> list:
    v = core.cfg("sched_urls")
    if isinstance(v, str):
        v = [x.strip() for x in v.replace(",", "\n").splitlines()]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def default_urls(machine: str) -> list:
    """規格書 2.1：1060 用本機；3060、4080 走 Tailscale 連 1060."""
    if machine == "1060":
        return ["http://127.0.0.1:9061"]
    return ["https://desktop-797chjd.tail7f02d7.ts.net:9060", "http://desktop-797chjd.tail7f02d7.ts.net:9061"]


def _queue():
    try:
        from PySide6.QtWidgets import QApplication
        return getattr(QApplication.instance(), "_fs_queue", None)
    except Exception:
        return None


def _jobs():
    q = _queue()
    return list(q.jobs) if q is not None else []


def _want(on: bool):
    _S["want"] = time.time() if on else 0.0


def _wanting() -> bool:
    """正在等中央點頭（排程每 3 秒會再問一次；10 秒沒再問＝不等了，報回 idle）."""
    return bool(_S["want"]) and time.time() - _S["want"] < 10


def _block(js) -> tuple:
    """不是調度停的，而是這邊自己停著：(原因, 是不是保護用的)。沒有回 ("", False)."""
    import jobs as J
    q = _queue()
    if any(j.status == "running" for j in js):
        return "", False
    wait = [j for j in js if j.status == "queued"]
    if wait:
        try:
            if q.importing():
                return "還在匯入，全部進來才開始", False
        except Exception:
            pass
        if getattr(q, "waiting_schedule", False) and not J.in_schedule():
            return "不在你設定的轉檔時段（按強制繼續會馬上轉）", False
        if getattr(q, "hs_hold", False) and not forced():
            return "握手：同一台別的軟體先跑", False
        if getattr(q, "mem_wait", False):
            return "記憶體快滿了，先不開新的（保護）", True
        nb = [getattr(j, "not_before", 0) or 0 for j in wait]
        if nb and min(nb) > time.time():
            return ("剛打開程式，等一下自己開始" if any(getattr(j, "hold", False) for j in wait) else "剛剛失敗，等一下自動重試"), False
        return "", False
    stop = [j for j in js if j.status == "paused"]
    if stop:
        k = [getattr(j, "pause_by", "") for j in stop]
        if all(x == "disk" for x in k):
            return "成品硬碟滿了（保護）", True
        if all(x == "start" for x in k):
            return "設定成打開程式不自動繼續", False
        return "使用者在 FusionStitch 按了暫停", False
    return "", False


def _actions() -> list:
    """這套「所有」的動作（順序＝預設先後）：360 轉檔、搬檔、修補。只放數字和原因，不放檔名、路徑."""
    js = _jobs()
    run = [j for j in js if j.status == "running"]
    queued = [j for j in js if j.status == "queued"]
    paused = [j for j in js if j.status == "paused"]
    for j in run:
        _S["seen"].add(j.id)
    try:
        import jobs as J
        g_ = J._enc_probe.get("_gpu")
        kind = "compute" if (g_ and g_[0] and core.cfg("engine") != "cpu") else "encode"
    except Exception:
        kind = "encode"
    a = {"id": ACT, "label": "360 轉檔", "kind": kind, "state": "idle"}
    held = hold()
    a["q"] = len(queued) + len(paused) + (len(run) if held else 0)      # 還有幾支沒轉（停著的也算）
    if run:
        done = sum(1 for j in js if j.status == "done" and j.id in _S["seen"])
        n = done + len(run) + len(queued)
        j0 = run[0]
        prog = int(round(sum(float(j.progress or 0) for j in run) / len(run) * 100))
        note = f"第 {done + 1}/{max(n, 1)} 支"
        try:
            src = float((j0.clip or {}).get("fps") or 0)
            if src > 0 and float(j0.fps or 0) > 0:
                note += f" {float(j0.fps) / src:.1f} 倍速"
        except Exception:
            pass
        a.update(state="wait" if held else "run", prog=max(0, min(100, prog)), note=note)
    elif queued and (held or _wanting()):
        a["state"] = "wait"
    else:
        try:
            b, prot = _block(js)
        except Exception:
            b, prot = "", False
        if b:
            a["block"] = b[:40]
            if prot and queued:
                a["state"] = "wait"
    _boss(a, lambda b: b.stitch(js, held))
    if "merge" in a:                                       # 合併大檔會慢慢做：說明跟著動，不會被當成卡住
        a["note"] = re.sub(r" [\d.]+ 倍速$", "", a.get("note", "")) + f" 合併 {a.pop('merge')}%"
    out = [a, _act_xfer(), _act_fix()]
    for x in out:                                          # 中央會把全形逗號拿掉，字會黏在一起：換成空格
        for k in ("block", "about"):
            if x.get(k):
                x[k] = x[k].replace("，", " ")
    return out


def _boss(a: dict, fn) -> None:
    """規則 6：多快、手上在做什麼、還有多少（算不出來就少報，不能拖累回報）."""
    try:
        import boss
        a.update(fn(boss))
    except Exception as e:
        if not _S.get("boss_err"):
            _S["boss_err"] = True
            core.log(f"boss: {type(e).__name__} {e}")


def _act_xfer() -> dict:
    a = {"id": "xfer", "label": "搬檔", "kind": "cpu", "state": "idle", "q": 0}
    try:
        import gentle
        import staging
        r = gentle.active("xfer")
        import boss
        a["q"] = boss.pending() + (1 if r and hold("xfer") else 0)
        if r:
            a["state"] = "wait" if r["wait"] else "run"
            if r["wait"] and not hold("xfer"):
                a["block"] = r["wait"].split("（還有")[0][:40]
        elif a["q"]:
            if hold("xfer"):
                a["state"] = "wait"
            elif gentle.fresh_wait() > 0:
                a["block"] = "剛打開程式，等幾分鐘再搬"
            elif "空間不足" in str(staging._state.get("note") or ""):
                a["block"] = "硬碟空間不夠（保護）"
        u = limit("xfer")
        a["limit"] = {"unit": "MB/s", "now": round(r["mbs"], 1) if r and not r["wait"] else 0, "cap": u or 0, "set": [0, 10, 20, 40, 80]}
        _boss(a, lambda b: b.xfer(r, hold("xfer")))
    except Exception:
        pass
    return a


def _act_fix() -> dict:
    a = {"id": "fix", "label": "修補檢查", "kind": "cpu", "state": "idle", "q": 0}
    try:
        import colortag
        import gentle
        import repair
        _boss(a, lambda b: b.fix(gentle.active("fix")))
        c, r = colortag._S, repair._S
        if c.get("busy") or r.get("busy"):
            g = gentle.active("fix")
            h = hold("fix")
            left = max(0, int(c.get("total") or 0) - int(c.get("done") or 0)) if c.get("busy") else 1
            a.update(state="wait" if h or (g and g["wait"]) else "run", q=left if h else max(0, left - 1))
            if g and g["wait"] and not h:
                a["block"] = g["wait"].split("（還有")[0][:40]
    except Exception:
        pass
    return a


def _sys():
    try:
        from PySide6.QtWidgets import QApplication
        p = getattr(QApplication.instance(), "_fs_perf", None)
        d = dict(getattr(p, "data", {}) or {})
        g = dict(getattr(p, "gpu", {}) or {})
        out = {"cpu": d.get("cpu"), "ram": d.get("ram_pct"), "gpu": g.get("gpu")}
        if g.get("mem_total"):
            vr = [round(float(g.get("mem_used") or 0) / 1024, 1), round(float(g["mem_total"]) / 1024, 1)]     # [用掉, 總共] GB
        else:
            vr = None
        out = {k: round(float(v)) for k, v in out.items() if isinstance(v, (int, float))}
        if vr:
            out["vram"] = vr
        dk = [{"n": str(L)[:1], "busy": round(float(v.get("busy") or 0))} for L, v in (d.get("disks") or {}).items() if isinstance(v, dict)]
        if dk:                                             # 中央用同一台最新回報的那一套：少報這一欄，調度的「硬碟」就會一下有一下沒有
            out["disk"] = dk[:16]
        return out or None
    except Exception:
        return None


def _use():
    """use.cpu：主程式＋自己開的 FFmpeg 加起來，實際用掉整台的幾 %."""
    try:
        import cpucap
        u = cpucap.use()
        return None if u is None else {"cpu": u}
    except Exception:
        return None


def _old_ones(keep=None) -> list:
    """熱更新前那一版留下來、還在回報的 Dispatch（背景線的名字就叫 Dispatch）."""
    out = []
    for th in threading.enumerate():
        if th.name == "Dispatch":
            o = getattr(getattr(th, "_target", None), "__self__", None)
            if o is not None and o is not keep and getattr(o, "app", "") == APP:
                out.append(o)
    return out


def _make(old=None):
    import sched_client as SC
    class _FS(SC.Dispatch):                                # 公版檔一字不改；多報一欄「整套實際用了多少 CPU」
        def report(self):
            r = super().report()
            u = _use()
            if u:
                r["use"] = u
            return r

        def step(self):
            n = super().step()
            try:
                _after_reply(self)                         # 剛拿到新的回答：先停、放行、強制繼續馬上照做
            except Exception as e:
                core.log(f"dispatch reply: {type(e).__name__} {e}")
            return n
    d = _FS(app=APP, ver="V" + core.APP_VERSION, urls=urls(), key=str(core.cfg("sched_key") or ""),
                    actions=_actions, machine=str(core.cfg("sched_machine") or "") or getattr(old, "machine", "") or which_machine() or None,
                    sys_fn=_sys, old_ui_removed=True)      # 舊的 Lv／效能上限畫面都拿掉了 → 回報 ui 3
    if old is not None and old.key == d.key:               # 熱更新：先沿用上一次的回答，中間不會有幾秒當成「沒在管」
        d.r, d.ok_t, d.url, d.acked = old.r, old.ok_t, old.url if old.url in d.urls else "", dict(old.acked)
        d.peers, d.safe = list(old.peers), old.safe
    # 熱更新前的舊模組可能還有人在用（舊視窗的 🚦、停著等的那條轉檔線）：它們手上的也換成這一個.
    # 不換的話，舊模組看到自己的停掉了會再建一個舊版的，兩個輪流回報.
    olds = _old_ones(keep=d)
    mods = sys.__dict__.setdefault("_fs_dsp_mods", [])
    for s_ in [_S] + [getattr(o.actions, "__globals__", {}).get("_S") for o in olds]:
        if isinstance(s_, dict) and not any(s_ is m for m in mods):
            mods.append(s_)
    del mods[:-6]
    d.start()
    for s_ in mods:
        s_["d"] = d
    for o in olds:                                         # 整套只能有一個在回報：舊的停掉
        o.stop()


def D():
    """唯一的 Dispatch（第一次建要問 nvidia-smi 是哪張卡，放在背景做；還沒建好回 None）."""
    d = _S["d"]
    if d is not None and not d._stop:
        return d
    with _S["lock"]:
        if _S["starting"]:
            return _S["d"]
        _S["starting"] = True
    old = next(iter(_old_ones(keep=d)), None) or d

    def mk():
        try:
            _make(old)
        except Exception as e:
            core.log(f"dispatch: {type(e).__name__}")
        finally:
            _S["starting"] = False
    if old is not None and old.machine:                    # 已經知道是哪台：很快，直接建好
        mk()
    else:
        threading.Thread(target=mk, daemon=True, name="dispatch-init").start()
    return _S["d"]


def configure():
    """設定頁改了網址／金鑰／哪台：不用重開."""
    d = D()
    if d is not None:
        d.configure(urls=urls(), key=str(core.cfg("sched_key") or ""), machine=str(core.cfg("sched_machine") or "") or None)


def central() -> bool:
    d = _S["d"]
    try:
        return d is not None and d.mode() == "central"
    except Exception:
        return False


def mode() -> str:
    d = _S["d"]
    try:
        return d.mode() if d is not None else "off"
    except Exception:
        return "off"


def gated() -> bool:
    """開新的一支之前要不要先問中央（調度開著、或使用者按了先停——先停不用等總開關）."""
    d = _S["d"]
    try:
        return central() or (d is not None and d.held(ACT))
    except Exception:
        return False


def gate_new(cancel=None) -> bool:
    """要開始新的一支：先報成 wait，中央點頭才開（沒在管的時候直接放行）."""
    if not gated():
        _want(False)
        return True
    _want(True)
    ok = D().wait_go(ACT, timeout=3, cancel=cancel)
    if ok:
        _want(False)
        D().poke()
    return ok


# ---------------------------------------------------------------- 停和繼續（共用規則 5）
IDS = {ACT: "360 轉檔", "xfer": "搬檔", "fix": "修補檢查"}
RAMP_S = 60.0


def forced(aid: str = ACT) -> int:
    """使用者在調度按過「繼續」（還沒再按先停）：別的軟體叫停的不聽."""
    d = _S["d"]
    try:
        return d.forced(aid) if d is not None else 0
    except Exception:
        return 0


def stop_now(aid: str = ACT) -> bool:
    """中央說「要馬上停」（now＝1：1060 在忙、實驗室要整張卡）：能停在原地就停，不能的停掉、之後重跑."""
    d = _S["d"]
    try:
        return d is not None and not d.go(aid) and bool(d._a(aid).get("now"))
    except Exception:
        return False


def limit(aid: str) -> int:
    """使用者在調度設的速度上限（MB/s；0＝沒設）."""
    d = _S["d"]
    try:
        return int(d._a(aid).get("limit") or 0) if central() else 0
    except Exception:
        return 0


def ramp() -> float:
    """剛放行的前 1 分鐘慢慢加上去（0.25 → 1）."""
    t = time.time() - _S.get("rel_t", 0.0)
    return min(1.0, 0.25 + 0.75 * t / RAMP_S) if 0 <= t < RAMP_S else 1.0


def _log(aid, txt):
    core.log(f"🚦 {IDS.get(aid, aid)}：{txt}", "job_log.txt")


def _after_reply(d) -> None:
    if d._stop or not d.linked():
        return
    fresh = d.ok_t != _S.get("ok_seen")                    # 這一次真的有拿到新的回答（斷線時不算）
    _S["ok_seen"] = d.ok_t
    if fresh:
        cs = d.cpu_share() if d.mode() == "central" else None
        if cs != _S.get("cs_seen"):                        # CPU 份量變了：馬上照新的，不等下一輪
            _S["cs_seen"] = cs
            import cpucap
            cpucap.WAKE.set()
    st = _S.setdefault("st", {})
    seen = dict(core.cfg("sched_force_seen") or {})
    for aid in IDS:
        go, held = d.go(aid), d.held(aid)
        o = st.get(aid)
        if not go and (o is None or o["go"]):
            _log(aid, f"被停（{'使用者在效能調度按了先停' if held else '效能調度：' + (d.reason(aid) or '先讓別的')}）")
            st[aid] = {"go": False, "t": time.time(), "held": held}
        elif go and o is not None and not o["go"]:
            _log(aid, f"接著做（停了 {(time.time() - o['t']) / 60:.1f} 分鐘）")
            if o["held"] and aid == ACT:
                _S["rel_t"] = time.time()
            st[aid] = {"go": True, "t": time.time(), "held": False}
        elif o is None:
            st[aid] = {"go": True, "t": time.time(), "held": False}
        elif held:
            o["held"] = True
        f = d.forced(aid)
        if fresh:
            _force_kind(d, aid, f)
        if f > int(seen.get(aid) or 0):                    # 又按了一次「繼續」（存檔：重開還記得，不會重複解開）
            seen[aid] = f
            core.set_cfg("sched_force_seen", dict(seen))
            _force(aid)


FORCE_LONG_S = 66.0       # 「放行」的 force 中央只帶 60 秒；比這久還在＝「強制繼續」


def _force_kind(d, aid: str, f: int) -> None:
    """分出是「放行（照常）」還是「強制繼續」：中央有給 mode 就照它，沒有就看 force 帶多久（存檔：重開馬上知道）."""
    fs = _S.setdefault("fs", {})
    if not f:
        fs.pop(aid, None)
        return
    if fs.get(aid, (0, 0))[0] != f:
        fs[aid] = (f, time.time())
    m = str(d._a(aid).get("mode") or "")
    if (m == "force") if m else (time.time() - fs[aid][1] > FORCE_LONG_S):
        long = dict(core.cfg("sched_force_long") or {})
        if int(long.get(aid) or 0) != f:
            long[aid] = f
            core.set_cfg("sched_force_long", long)
            _log(aid, "是強制繼續：先不管轉檔時段、別的軟體叫停也不聽")


def force_on(aid: str = ACT) -> bool:
    """使用者按的是「強制繼續」（一直帶著），不是「放行（照常）」."""
    f = forced(aid)
    return bool(f) and int((core.cfg("sched_force_long") or {}).get(aid) or 0) == f


def _force(aid: str) -> None:
    """按了「放行」或「強制繼續」：自己以前的暫停解開一次（硬碟滿、記憶體不夠這種保護的照舊）."""
    n = 0
    if aid == ACT:
        q = _queue()
        if q is not None:
            for j in list(q.jobs):
                if j.status == "paused" and getattr(j, "pause_by", "") != "disk":
                    q.resume(j.id)
                    n += 1
            with q.cv:
                for j in q.jobs:
                    if j.status == "queued" and (getattr(j, "not_before", 0) or 0) > time.time():
                        j.not_before, j.hold = 0.0, False
                        n += 1
            _S["rel_t"] = time.time()
            with q.cv:
                q.cv.notify_all()
    else:
        import gentle
        gentle.clear_rest()
    _log(aid, "使用者在效能調度按了放行或強制繼續" + (f"，解開 {n} 支" if n else ""))


def cpu_share():
    """中央給整套的 CPU 上限（%）；不是照中央回 None."""
    return _S["d"].cpu_share() if central() else None


def level():
    """照中央的時候：轉檔可以用的份量（0.05～1）；不是照中央回 None.
    share 是顯示卡的份量；cpu_share 是整套 CPU 的上限，由 cpucap 用核心數擋住（擋得住就不用再歇第二次）."""
    if not central():
        return None
    d = _S["d"]
    try:
        import cpucap
        cap, cs = cpucap.active(), d.cpu_share()
        c = 100.0 if cs >= 100 else cs if cap is None else min(100.0, cs / cap * 100)
        return max(0.05, min(1.0, min(d.share(ACT), c) / 100.0) * ramp())
    except Exception:
        return None


def _bye() -> bool:
    try:
        import bye
        return bye.going()
    except Exception:
        return False


def hold(aid: str = ACT) -> bool:
    """中央說這個動作現在不能跑（使用者按了「先停」、或要先讓別的）：停在原地等."""
    d = _S["d"]
    if _bye():                                             # 🌙 Windows 要關機：搬檔、轉檔都停在原地
        return True
    try:
        return d is not None and not d.go(aid)
    except Exception:
        return False


def why(aid: str = ACT) -> str:
    """現在不能跑的原因（畫面顯示用的一句話）；沒有被停著回空字串."""
    if not hold(aid):
        return ""
    if _bye():
        return "🌙 電腦要關機，先停在這裡"
    try:
        return "🚦 " + (_S["d"].reason(aid) or "效能調度要這邊先等一下")
    except Exception:
        return "🚦 效能調度要這邊先等一下"


HOLD_RELEASE_S = 600      # 停超過 10 分鐘：把顯示卡讓出來


def must_release(held_s: float) -> bool:
    """停著的這一支要不要把顯示卡還出來（放回排隊，放行後從做好的段接著轉）：
    中央說要卸（別的功能要整張卡），或已經停超過 10 分鐘."""
    try:
        return hold() and (held_s >= HOLD_RELEASE_S or (held_s >= 2 and _S["d"].unload(ACT)))
    except Exception:
        return False


def wait_while_held(job=None):
    """轉檔每一格都會叫：中央叫停就停在這一格等，放行（或中央不在了）馬上接著跑.
    取消、暫停、這一支被換掉的時候會離開。回停了幾秒."""
    if not hold():
        return 0.0
    tok = getattr(job, "_attempt", None)
    t0 = time.time()
    poke()                                     # 馬上告訴中央：這邊停下來等了
    if job is not None:
        job.throttled = True                   # 停過的這一支不拿來學「平常的速度」
    while hold():
        if job is not None:
            if getattr(job, "cancel", False) or getattr(job, "pause", False) or getattr(job, "_attempt", None) is not tok:
                break
            m = int((time.time() - t0) // 60)
            job.detail = why() + (f"（停了 {m} 分鐘）" if m else "")     # 畫面那一行寫原因；接著轉時會自己換回來
            job.d_parked = time.time()         # 有拿著顯示卡在等（佇列看這個決定要不要放回排隊）
        time.sleep(0.25)
    held = time.time() - t0
    poke()
    return held


def poke():
    d = _S["d"]
    if d is not None:
        try:
            d.poke()
        except Exception:
            pass


def btn() -> dict:
    """「🚦」按鈕要的東西（url 當場算、不要存）."""
    d = D()
    if d is None:
        import sched_client as SC
        return {"mode": "off", "tip": SC.BTN["tip"]["off"], "dot": SC.BTN["dot"]["off"], "url": "", "icon": "🚦"}
    return d.btn()


def ping(url: str) -> bool:
    import sched_client as SC
    return SC.Dispatch(app=APP, ver="", urls=[], key="", actions=lambda: [], machine="x").ping(url)


def which_machine() -> str:
    import sched_client as SC
    try:
        import nvml
        m = nvml.which_machine()                           # 直接問驅動，不用開 nvidia-smi
        if m:
            return m
    except Exception:
        pass
    return SC.which_machine()


class _Proxy:
    """給公版按鈕程式碼用的「D」：Dispatch 還在背景建的時候也能用."""
    def btn(self, compact=False):
        return btn()

    def view_url(self, compact=False):
        d = D()
        return d.view_url(compact) if d is not None else ""

    def status_text(self):
        return btn().get("tip", "")


PROXY = _Proxy()


def make_dispatch_button(D, open_settings):
    from PySide6.QtWidgets import QToolButton
    from PySide6.QtCore import QTimer, QUrl
    from PySide6.QtGui import QDesktopServices
    b = QToolButton(); b.setText('🚦'); b.setFixedSize(28, 28); b.setAutoRaise(True)
    def tick():
        x = D.btn()
        b.setToolTip(x['tip'])
        b.setStyleSheet(f"QToolButton{{border:1px solid #374151;border-bottom:3px solid {x['dot']};border-radius:8px;background:#111827;font-size:16px}}")
    def click():
        u = D.view_url()
        if u: QDesktopServices.openUrl(QUrl(u))
        else: open_settings()
    b.clicked.connect(click); t = QTimer(b); t.timeout.connect(tick); t.start(5000); tick()
    return b
