"""🚦 效能調度（Dispatch）公版 v3：FusionStitch 這邊的接法.

公版客戶端 sched_client.py 是從 TikLive 照抄的（一字不改）；這個檔只做 FusionStitch 自己的部分：
  ・設定：sched_urls（中央網址，照順序試）、sched_key（金鑰，只存在本機 settings.json）、sched_machine（看不出是哪台才用）
  ・整套只有一個 Dispatch（D()）；動作只有一個 'stitch'（360 轉檔；有用顯示卡接縫報 compute，否則 encode）
  ・開始一支之前 gate_new()（中央點頭才開）；轉的時候每格 pace 裡看 go()／pace()；份量用 share／cpu_share
  ・不是照中央的時候（沒設定、連不到、總開關關著）一律放行，照原本的握手（app_handshake）跑 —— 絕不卡死
隱私：金鑰、帶 #v= 的網址不寫進 LOG、回報、試算表；note 只放數字（第幾支、幾倍速）。
"""
from __future__ import annotations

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
        a.update(state="run", prog=max(0, min(100, prog)), note=note)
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
            out["vram"] = round(float(g.get("mem_used") or 0) / float(g["mem_total"]) * 100)
        return {k: round(float(v)) for k, v in out.items() if isinstance(v, (int, float))} or None
    except Exception:
        return None


def D():
    """唯一的 Dispatch（還沒建好回 None：建的時候要問 nvidia-smi 是哪張卡，放在背景做）."""
    if _S["d"] is None and not _S["starting"]:
        _S["starting"] = True

        def mk():
            try:
                import sched_client as SC
                d = SC.Dispatch(app=APP, ver="V" + core.APP_VERSION, urls=urls(), key=str(core.cfg("sched_key") or ""),
                                actions=_actions, machine=str(core.cfg("sched_machine") or "") or None, sys_fn=_sys,
                                old_ui_removed=False)          # 舊的 Lv／效能上限畫面還在（等調度 App 最下面那一行變 ✔ 才拿掉）
                _S["d"] = d.start()
            except Exception as e:
                core.log(f"dispatch: {type(e).__name__}")
            finally:
                _S["starting"] = False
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


def level():
    """照中央的時候：轉檔可以用的份量（0.05～1；顯示卡用 share、CPU 用 cpu_share，取小的）；不是照中央回 None."""
    if not central():
        return None
    d = _S["d"]
    try:
        return max(0.05, min(1.0, min(d.share(ACT), d.cpu_share()) / 100.0))
    except Exception:
        return None


def hold() -> bool:
    """中央叫這個動作先停（go False）或卸載：轉檔停在這一格等."""
    if not central():
        return False
    d = _S["d"]
    try:
        return (not d.go(ACT)) or d.unload(ACT)
    except Exception:
        return False


def wait_while_held(job=None):
    """每一格都會叫：中央叫停就停在這裡（安全：只是暫停這一格），最多每 0.5 秒看一次；中央不在了馬上放行."""
    if not hold():
        return
    _want(True)
    try:
        D().poke()
    except Exception:
        pass
    t0 = time.time()
    while hold():
        if job is not None and (getattr(job, "cancel", False) or getattr(job, "pause", False)):
            break
        time.sleep(0.5)
        _want(True)
        if time.time() - t0 > 3600:
            break
    _want(False)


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
