"""🐢 共用規則 3：搬檔、複製、大量讀寫一定要慢，不准讓電腦卡死.

* 速度上限：傳統硬碟 80、SSD 200、看不出來的 20 MB/s；你在用電腦時減半。一小塊一小塊寫、中間歇一下。
* 忙就停：來源、目的、系統碟忙到 85%，或別的程式把 CPU 用到 80%，就停在原地，等閒了再接著搬；看不到用量就先不搬。
* 硬碟明顯變慢（一小塊 4 MB 寫超過 2 秒）：馬上停，休息 30 秒，再發生就加倍（最多 5 分鐘）。
* 一次只搬一個：轉檔正在等的先，再來是預先複製，最後才是搬成品、修補。
* 聽「效能調度」：搬檔（xfer）、修補（fix）可以單獨先停、繼續、設速度上限。
* 確定目的那份完整（大小一樣、已寫進硬碟）才刪來源。
FFmpeg 自己讀寫大檔（合併、補標記）也一樣：超過速度或硬碟忙，就讓它暫停一下（不會壞檔，畫質完全一樣）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time

import core

CHUNK = 4 << 20
MB = 1e6
CAP = {"SSD": 200.0, "HDD": 80.0, "": 20.0}
BUSY, BUSY_OK, CPU_MAX = 85.0, 50.0, 80.0
SLOW_S = 2.0
START_WAIT = 300.0            # 剛打開、剛更新：會自己跑的先等 5 分鐘
_T0 = time.time()
_L = threading.RLock()
_ACT: dict = {}               # 正在搬的：{key: {"prio","t","wait","act"}}
_REST = {"until": 0.0, "s": 30.0, "t": 0.0}


def _perf():
    """(資料, 有沒有取樣器)."""
    try:
        from PySide6.QtWidgets import QApplication
        p = getattr(QApplication.instance(), "_fs_perf", None)
        return (dict(getattr(p, "data", {}) or {}), True) if p is not None else ({}, False)
    except Exception:
        return {}, False


def _user_active() -> bool:
    try:
        import prio
        return bool(prio._user_active())
    except Exception:
        return False


def _letters(paths) -> list:
    import disks
    out = []
    for p in list(paths) + [os.environ.get("SystemDrive", "") + os.sep if os.name == "nt" else ""]:
        L = disks.drive(str(p)) if p else ""
        if L and L not in out:
            out.append(L)
    return out


def cap_mb(paths, act: str) -> float:
    """現在最快可以幾 MB/s."""
    import disks
    c = min([CAP.get(k if k in CAP else "", 20.0) for k in (disks.kind(str(p)) for p in paths if p)] or [20.0])
    if _user_active():
        c /= 2
    try:
        import dispatch
        u = dispatch.limit(act)
        if u:
            c = min(c, float(u))
    except Exception:
        pass
    return max(1.0, c)


def clear_rest():
    """使用者按了「繼續」：休息中的馬上再試（還是會慢慢搬、還是會看硬碟忙不忙）."""
    _REST.update(until=0.0, s=30.0)


def fresh_wait() -> float:
    """剛打開／剛更新還要等幾秒（會自己跑的搬檔用）."""
    if not _perf()[1]:
        return 0.0
    return max(0.0, _T0 + START_WAIT - time.time())


class Gov:
    """一件搬檔的煞車。with Gov(...) as g: 每寫一塊叫 g.step(位元組, 花了幾秒)."""

    def __init__(self, paths, act="xfer", prio=1, cancel=None, on_wait=None, stop=None, go=None, trickle_after=None,
                 expect=0):
        self.expect = expect                              # 總共要讀寫多少（知道的話就報得出幾 %）
        self.paths, self.act, self.prio = [str(p) for p in paths if p], act, prio
        self.cancel, self.on_wait, self._stop, self._go = cancel, on_wait, stop, go
        self.trickle_after = trickle_after                # 轉檔正在等的：等太久改成很慢地做（不會整個卡死）
        self.t, self.n, self.chk, self.hot = time.time(), 0, 0.0, 0
        self.waiting = ""
        self.waited = 0.0
        self.total = 0
        self.t_start = time.time()

    def __enter__(self):
        with _L:
            _ACT[id(self)] = {"prio": (self.prio, time.time(), id(self)), "t": time.time(), "wait": "", "act": self.act, "mbs": 0.0, "beat": time.time()}
        return self

    def __exit__(self, *a):
        with _L:
            _ACT.pop(id(self), None)
        try:
            import boss
            boss.moved(self.act, self.total, time.time() - self.t_start)      # 最近 24 小時搬了多少、平均多快
        except Exception:
            pass

    def _mark(self, why="", mbs=None):
        with _L:
            r = _ACT.get(id(self))
            if r is not None:
                r["t"], r["wait"], r["pct"] = time.time(), why, (min(99, int(self.total / self.expect * 100)) if self.expect else None)
                if why or self.total != r.get("total"):       # 停著等、或真的有在讀寫：不是卡住
                    r["beat"], r["total"] = time.time(), self.total
                if mbs is not None:
                    r["mbs"] = mbs

    def reason(self) -> str:
        """現在該停的原因；可以搬回空字串."""
        now = time.time()
        try:
            import dispatch
            if dispatch.hold(self.act):
                return dispatch.why(self.act)
        except Exception:
            pass
        if now < _REST["until"]:
            return f"硬碟變慢了，休息一下再試（還有 {_REST['until'] - now:.0f} 秒）"
        with _L:
            me = _ACT.get(id(self), {}).get("prio")
            for k, r in _ACT.items():
                if k != id(self) and me and r["prio"] < me and now - r["t"] < 30 and not r["wait"]:
                    return "一次只搬一個，等前一個"
        d, have = _perf()
        if not have:
            return ""                                      # 沒有畫面（自動測試）：照最慢的速度
        if now - float(d.get("t") or 0) > 15:
            return "看不到硬碟忙不忙，先不搬"
        lim = BUSY_OK if self.waiting.startswith("硬碟忙") else BUSY
        dk = d.get("disks") or {}
        hot = [L for L in _letters(self.paths) if float((dk.get(L) or {}).get("busy") or 0) >= lim]
        self.hot = self.hot + 1 if hot else 0
        if hot and (self.hot >= 3 or self.waiting):
            return "硬碟忙（" + "、".join(L + ":" for L in hot) + "），等它閒了再搬"
        try:
            import cpucap
            other = float(d.get("cpu") or 0) - float(cpucap.use() or 0)
        except Exception:
            other = 0.0
        if other >= (CPU_MAX - 15 if self.waiting.startswith("CPU") else CPU_MAX):
            return "CPU 很忙，等一下再搬"
        try:
            w = _hs_wait(self.paths, self.act)
            if w:
                return w
        except Exception:
            pass
        return ""

    def block(self) -> bool:
        """該停就停在這裡。回 False＝被取消."""
        t0, stopped = time.time(), False
        try:
            while True:
                if self.cancel and self.cancel():
                    return False
                why = self.reason()
                self.waiting = why
                self._mark(why)
                if not why:
                    return True
                held = why.startswith("🚦")
                if self.trickle_after and not held and time.time() - t0 > self.trickle_after:
                    self.slow_until = time.time() + 60          # 等太久：這一分鐘用 5 MB/s 慢慢做
                    self.waiting = ""
                    self._mark("")
                    return True
                if not stopped and self._stop:
                    self._stop()
                    stopped = True
                if self.on_wait:
                    try:
                        self.on_wait(why, time.time() - t0)
                    except Exception:
                        pass
                time.sleep(0.5)
        finally:
            dt = time.time() - t0
            if dt > 0.4:
                self.waited += dt
                self.t, self.n = time.time(), 0
                if self.on_wait:
                    try:
                        self.on_wait("", dt)
                    except Exception:
                        pass
            if stopped and self._go:
                self._go()

    slow_until = 0.0

    def step(self, n: int, dt: float | None = None) -> bool:
        now = time.time()
        self.n += n
        self.total += n
        if dt is not None and n >= CHUNK // 2 and dt > SLOW_S:       # 平常 0.1 秒的事變成好幾秒：硬碟塞住了
            if now - _REST["t"] > 1800:
                _REST["s"] = 30.0
            _REST.update(until=now + _REST["s"], t=now)
            core.log(f"gentle: 硬碟變慢（{n / MB:.0f} MB 花 {dt:.1f} 秒），休息 {_REST['s']:.0f} 秒", "job_log.txt")
            _REST["s"] = min(300.0, _REST["s"] * 2)
        if now - self.chk >= 1.0 or now < _REST["until"]:
            self.chk = now
            if self.waiting != "" or self.reason():
                if not self.block():
                    return False
            self.rate = cap_mb(self.paths, self.act)
        rate = 5.0 if time.time() < self.slow_until else getattr(self, "rate", None) or cap_mb(self.paths, self.act)
        need = self.n / (rate * MB) - (time.time() - self.t)
        if need > 0.02:
            if self._stop:
                self._stop()
            try:
                e = time.time() + need
                while time.time() < e:
                    if self.cancel and self.cancel():
                        return False
                    self._mark("")
                    time.sleep(min(0.5, max(0.0, e - time.time())))
            finally:
                if self._go:
                    self._go()
        el = time.time() - self.t
        self._mark("", self.n / MB / el if el > 0.3 else None)
        if el > 5:                                          # 不累積「以前沒用完的份」：不會突然衝
            self.t, self.n = time.time(), 0
        return True


def _hs_wait(paths, act) -> str:
    """🤝 不是照中央的時候：別的程式正在用同一顆傳統硬碟 → 輪流（使用者按過「繼續」就不聽）."""
    import dispatch
    if dispatch.central() or dispatch.forced(act):
        return ""
    import disks
    import hsbridge
    w = set(hsbridge.decide().get("hdd_wait") or [])
    hit = sorted({disks.drive(p) for p in paths} & w)
    return f"{'、'.join(d + ':' for d in hit)} 別的程式正在用，等它用完" if hit else ""


def active(act: str) -> dict | None:
    """這一類現在在搬的（給調度回報：{'wait': 原因, 'mbs': 速度}）."""
    with _L:
        L = [dict(r) for r in _ACT.values() if r["act"] == act and time.time() - r["t"] < 60]
    if not L:
        return None
    r = next((x for x in L if not x["wait"]), L[0])
    return {"wait": r["wait"], "mbs": r["mbs"], "n": len(L), "still": max(0.0, time.time() - r["beat"])}


def pct(act: str) -> int | None:
    """這一類現在做到幾 %（知道總量的才有）."""
    with _L:
        return next((r["pct"] for r in _ACT.values() if r["act"] == act and r.get("pct") is not None), None)


def beating(act: str = "stitch") -> bool:
    """這一類的搬檔還活著（正在慢慢讀寫、或停著等硬碟）：轉檔的「卡住」檢查不要算這段時間."""
    with _L:
        return any(r["act"] == act and time.time() - r["beat"] < 30 for r in _ACT.values())


def _act_now() -> tuple:
    """這條執行緒是在轉檔還是在修補：(動作, 先後)."""
    return ("stitch", 0) if threading.current_thread().name.startswith("job") else ("fix", 3)


def copy_file(src: str, dst: str, act="xfer", prio=2, cancel=None, on_wait=None) -> None:
    """慢慢複製一個檔（寫完整、寫進硬碟才算；不刪來源）."""
    total = os.path.getsize(src)
    with Gov((src, dst), act, prio, cancel, on_wait) as g, open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            t = time.time()
            b = fi.read(CHUNK)
            if not b:
                break
            fo.write(b)
            if not g.step(len(b), time.time() - t):
                raise OSError("已取消")
        fo.flush()
        os.fsync(fo.fileno())
    if os.path.getsize(dst) != total:
        os.remove(dst)
        raise OSError(f"複製不完整：{src}")


def move(src: str, dst: str, act="xfer", prio=2) -> None:
    """搬一個檔：同一顆硬碟直接改名（不用搬資料）；不同顆慢慢複製，確定完整才刪來源."""
    try:
        os.rename(src, dst)
        return
    except OSError:
        if not os.path.isfile(src) or os.path.exists(dst):
            raise
        try:
            same = os.stat(src).st_dev == os.stat(os.path.dirname(os.path.abspath(dst))).st_dev
        except OSError:
            same = True
        if same:                                          # 同一顆還改不了名：檔案正被開著，不是要跨硬碟
            raise
    tmp = str(dst) + ".moving"
    try:
        copy_file(src, tmp, act, prio)
        shutil.copystat(src, tmp)
        os.replace(tmp, dst)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    os.remove(src)


class _Proc:
    """看著一個 FFmpeg：讀寫太快、硬碟忙、被先停 → 讓它暫停；好了再放行."""

    def __init__(self, p, paths, act, prio, cancel=None, timeout=None, on_wait=None, expect=0, on_pct=None):
        self.p, self.done, self.timed_out, self.cancelled = p, threading.Event(), False, False
        self.busy_s = 0.0
        self.susp = False
        self.timeout, self.on_pct = timeout, on_pct
        try:
            import psutil
            self.ps = psutil.Process(p.pid)
        except Exception:
            self.ps = None

        def cx():
            return self.done.is_set() or bool(cancel and cancel())
        self.user_cancel = cancel
        self.g = Gov(paths, act, prio, cx, on_wait, self._stop, self._go, trickle_after=600 if act == "stitch" else None,
                     expect=expect)
        self.th = threading.Thread(target=self._loop, daemon=True, name="gentle-ff")
        self.th.start()

    def _stop(self):
        if not self.susp and self.ps is not None:
            try:
                self.ps.suspend()
                self.susp = True
            except Exception:
                pass

    def _go(self):
        if self.susp:
            try:
                self.ps.resume()
            except Exception:
                pass
            self.susp = False

    def _loop(self):
        last, t = 0, time.time()
        try:
            with self.g as g:
                while not self.done.wait(0.1) and self.p.poll() is None:
                    if self.user_cancel and self.user_cancel():
                        self.cancelled = True
                        self._go()
                        self.p.kill()
                        return
                    try:
                        io = self.ps.io_counters()
                        n = io.read_bytes + io.write_bytes
                    except Exception:
                        n = last
                    g.step(max(0, n - last))
                    last = n
                    if self.on_pct and g.expect:
                        self.on_pct(min(99, int(g.total / g.expect * 100)))
                    self.busy_s = time.time() - t - g.waited
                    if self.timeout and self.busy_s > self.timeout * 4:     # （限速會變久：放寬；停著等的不算）
                        self.timed_out = True
                        self._go()
                        self.p.kill()
                        return
        except Exception as e:
            core.log(f"gentle: {type(e).__name__} {e}")
        finally:
            self._go()

    def close(self):
        self.done.set()
        self.th.join(5)
        self._go()


def watch(p, paths, act=None, cancel=None) -> _Proc:
    """自己開的 FFmpeg（自己讀它的輸出）也照規矩；做完叫 .close()."""
    a, pr = _act_now()
    return _Proc(p, paths, act or a, 0 if (act or a) == "stitch" else pr, cancel)


def run(cmd, paths, timeout=None, act=None, cancel=None, on_wait=None, expect=0, on_pct=None) -> subprocess.CompletedProcess:
    """跟 subprocess.run(capture_output=True) 一樣，但讀寫大檔會慢慢來."""
    import ffm as ff
    a, pr = _act_now()
    a = act or a
    p = subprocess.Popen([str(c) for c in cmd], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         creationflags=ff.NO_WINDOW)
    try:
        import cpucap
        cpucap.tie(p.pid)
    except Exception:
        pass
    w = _Proc(p, paths, a, 0 if a == "stitch" else pr, cancel, timeout, on_wait, expect, on_pct)
    try:
        out, err = p.communicate()
    except BaseException:
        w._go()
        p.kill()
        raise
    finally:
        w.close()
    if w.timed_out:
        raise subprocess.TimeoutExpired(cmd, timeout)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)
