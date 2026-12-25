"""🚦 效能調度（Dispatch）公版 v3：FusionStitch 這邊的接法.

公版客戶端 sched_client.py 是從 TikLive 照抄的（一字不改）；這個檔只做 FusionStitch 自己的部分：
  ・設定：sched_urls（中央網址，照順序試）、sched_key（金鑰，只存在本機 settings.json）、sched_machine（看不出是哪台才用）
  ・整套只有一個 Dispatch（D()）；動作只有一個 'stitch'（360 轉檔；有用顯示卡接縫報 compute，否則 encode）
  ・開始一支之前 gate_new()（中央點頭才開）；轉的時候每格看 go()；份量用 share／cpu_share
  ・被停著：停在那一格等、照實報 wait；超過 10 分鐘或中央要卸 → 放回排隊把顯示卡讓出來（不算失敗）
  ・舊的 Lv／上限／優先畫面 V2.94.0 拿掉了（ui 3）：先後、份量、停不停只有「效能調度」能調，這邊只顯示
  ・不是照中央的時候（沒設定、連不到、總開關關著）一律放行，照原本的握手（app_handshake）跑 —— 絕不卡死
隱私：金鑰、帶 #v= 的網址不寫進 LOG、回報、試算表；note 只放數字（第幾支、幾倍速）。
"""
from __future__ import annotations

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


def _jobs():
    try:
        from PySide6.QtWidgets import QApplication
        q = getattr(QApplication.instance(), "_fs_queue", None)
        return list(q.jobs) if q is not None else []
    except Exception:
        return []


def _want(on: bool):
    _S["want"] = time.time() if on else 0.0


def _wanting() -> bool:
    """正在等中央點頭（排程每 3 秒會再問一次；10 秒沒再問＝不等了，報回 idle）."""
    return bool(_S["want"]) and time.time() - _S["want"] < 10


def _actions() -> list:
    """這套「所有」的動作：只有 360 轉檔一個。進度說明只放數字."""
    js = _jobs()
    run = [j for j in js if j.status == "running"]
    queued = [j for j in js if j.status == "queued"]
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
    elif _wanting():
        a["state"] = "wait"
    return [a]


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
    d = _FS(app=APP, ver="V" + core.APP_VERSION, urls=urls(), key=str(core.cfg("sched_key") or ""),
                    actions=_actions, machine=str(core.cfg("sched_machine") or "") or getattr(old, "machine", "") or None,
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


def gate_new(cancel=None) -> bool:
    """要開始新的一支：先報成 wait，中央點頭才開（不是照中央的時候直接放行）."""
    if not central():
        _want(False)
        return True
    _want(True)
    ok = D().wait_go(ACT, timeout=3, cancel=cancel)
    if ok:
        _want(False)
        D().poke()
    return ok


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
        return max(0.05, min(1.0, min(d.share(ACT), c) / 100.0))
    except Exception:
        return None


def hold() -> bool:
    """中央說這個動作現在不能跑（使用者按了「先停」、或要先讓別的）：轉檔停在原地等."""
    d = _S["d"]
    try:
        return d is not None and not d.go(ACT)
    except Exception:
        return False


def why() -> str:
    """現在不能跑的原因（畫面顯示用的一句話）；沒有被停著回空字串."""
    if not hold():
        return ""
    try:
        return "🚦 " + (_S["d"].reason(ACT) or "效能調度要這邊先等一下")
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
