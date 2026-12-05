"""🔬 轉檔時抽樣：每 0.05 秒看一次每條轉檔執行緒「正在哪一行」，統計最近 30 秒時間花在哪一步.

用來回答「為什麼沒有跑滿」：拼接那一步到底是在等顯示卡、算接縫、把畫面送進顯示卡，還是在等 Python 的鎖
（別的工作，例如下一支的轉檔前分析，在搶）。只有在轉檔時抽樣；一分鐘寫一次到 job_log（🔬 開頭）。
熱更新安全：狀態掛在 QApplication 上，換新版時舊的抽樣執行緒會自己停。
"""
from __future__ import annotations

import collections
import os
import sys
import threading
import time

import core

GEN = 1
# 這些執行緒大部分時間在 time.sleep（內建函式看不到），不算在搶
QUIET = ("FSCloudUpd", "perf", "freezewatch", "hsdecide", "srcrec", "bgwork", "handshake", "pace", "fs-err", "cloudlog", "fs-convcheck",
         "fs-writer", "fs-reader", "prio")      # 讀解碼／寫壓縮器的執行緒大多卡在管線（不搶 Python 的鎖），不列
WIN = 30.0
IDLE_FN = {"wait", "_wait_for_tstate_lock", "get", "sleep", "select", "accept", "recv", "recv_into", "readinto",
           "read", "readline", "_recv", "join", "acquire", "wait_for", "poll", "serve_forever", "_worker", "exec"}

# (檔名, 函式) → 白話的一步；由內往外找第一個對得上的
STEPS = [
    (("gpu.py", "_collect"), "等顯示卡畫完、把拼好的畫面拿回來"),
    (("gpu.py", "read"), "等顯示卡畫完、把拼好的畫面拿回來"),
    (("gpu.py", "_upload"), "把原始畫面送進顯示卡"),
    (("gpu.py", "upload"), "把原始畫面送進顯示卡"),
    (("seamdyn.py", None), "動態接縫光流（CPU 算）"),
    (("gpu.py", "_dynseam_pass"), "動態接縫光流（CPU 算）"),
    (("geometry.py", None), "接縫融合表（CPU 算）"),
    (("gpu.py", "_seam_tables"), "接縫融合表（CPU 算）"),
    (("gpu.py", "_seamgain_pass"), "接縫融合表（CPU 算）"),
    (("enhance.py", None), "降噪／銳利化"),
    (("gpu.py", "set_rotation"), "每格參數（防震、曝光、顏色）"),
    (("gpu.py", "set_lens_tone"), "每格參數（防震、曝光、顏色）"),
    (("gpu.py", "set_lens_color"), "每格參數（防震、曝光、顏色）"),
    (("gpu.py", "set_omega"), "每格參數（防震、曝光、顏色）"),
    (("gpu.py", "set_exposure"), "每格參數（防震、曝光、顏色）"),
    (("gpu.py", "_render_now"), "顯示卡繪製指令"),
    (("jobs.py", "_get_frame"), "等原始影片解碼"),
    (("media.py", None), "等原始影片解碼"),
    (("jobs.py", "put"), "等壓縮器收畫面"),
    (("jobs.py", "_live_grab"), "📺 即時畫面縮圖"),
]


def _st():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance()
    st = getattr(app, "_fs_probe", None)
    if st is None:
        st = {"gen": 0, "w": collections.deque(), "o": collections.deque(), "t_log": 0.0}
        app._fs_probe = st
    return st


def start():
    st = _st()
    st["gen"] += 1
    threading.Thread(target=_loop, args=(st, st["gen"]), daemon=True, name="perfprobe").start()


def _busy() -> bool:
    try:
        from PySide6.QtWidgets import QApplication
        q = getattr(QApplication.instance(), "_fs_queue", None)
        return any(j.status == "running" for j in (q.jobs if q else []))
    except Exception:
        return False


def _classify(frame):
    """轉檔執行緒（jobs.worker）→ (True, 步驟)；其他執行緒 → (False, 在做的事 或 None 表示閒著)."""
    chain = []
    f = frame
    while f is not None:
        chain.append((os.path.basename(f.f_code.co_filename), f.f_code.co_name))
        f = f.f_back
    is_worker = any(fn == "jobs.py" and name == "worker" for fn, name in chain)
    if is_worker:
        for fn, name in chain:                                   # 由內往外
            for (sf, sn), lab in STEPS:
                if fn == sf and (sn is None or sn == name):
                    return True, lab
        fn, name = chain[0]
        return True, f"其他（{fn}:{name}）"
    fn, name = chain[0]
    if name in IDLE_FN or fn in ("threading.py", "queue.py", "selectors.py", "socketserver.py", "socket.py", "subprocess.py"):
        return False, None
    if any(n == "perfprobe" for _f, n in chain):
        return False, None
    mod = next((x for x, _n in chain if x not in ("threading.py", "concurrent", "thread.py", "_base.py")), fn)
    return False, f"{mod}:{next((n for x, n in chain if x == mod), name)}"


def _loop(st, gen):
    me = threading.get_ident()
    while st.get("gen") == gen:
        if not _busy():
            time.sleep(1.0)
            continue
        now = time.time()
        try:
            names = {t.ident: t.name for t in threading.enumerate()}
            main = threading.main_thread().ident
            for tid, fr in sys._current_frames().items():
                if tid == me:
                    continue
                w, lab = _classify(fr)
                if w:
                    st["w"].append((now, lab))
                elif lab and tid != main and not str(names.get(tid, "")).startswith(QUIET):
                    st["o"].append((now, f"{names.get(tid, '?')} · {lab}"))
                elif lab and tid == main:
                    st["o"].append((now, f"畫面 · {lab}"))
        except Exception:
            pass
        for k in ("w", "o"):
            dq = st[k]
            while dq and now - dq[0][0] > WIN:
                dq.popleft()
        if now - st["t_log"] > 60:
            st["t_log"] = now
            s = summary()
            if s["worker"]:
                core.log("🔬 抽樣（最近 30 秒，轉檔執行緒）：" + "、".join(f"{k} {v:.0f}%" for k, v in s["worker"][:6])
                         + ("｜同時在跑的其他 Python 工作：" + "、".join(f"{k} {v:.0f}%" for k, v in s["others"][:4]) if s["others"] else ""),
                         "job_log.txt")
                cs = cpu_split()
                if cs:
                    core.log("🧮 CPU 分給誰（整台電腦的 %，最近 60 秒）：" + cs + _gpu_note(), "job_log.txt")
        time.sleep(0.25)                   # （每 0.25 秒抽一次就夠準；以前 0.1 秒，每次都要走過幾十條執行緒，佔 Python）


def summary() -> dict:
    try:
        st = _st()
    except Exception:
        return {"worker": [], "others": []}
    w = list(st["w"])
    o = list(st["o"])
    cw = collections.Counter(lab for _t, lab in w)
    n = max(1, len(w))
    co = collections.Counter(lab for _t, lab in o)
    ticks = max(1, len({t for t, _l in w} | {t for t, _l in o}))     # 抽了幾次（其他執行緒：幾成的時間在跑）
    return {"worker": [(k, v * 100.0 / n) for k, v in cw.most_common(8)],
            "others": [(k, min(100.0, v * 100.0 / ticks)) for k, v in co.most_common(6)],
            "samples": len(w)}


_CP: dict = {}


def cpu_split(tag: str = "log") -> str:
    """最近一段時間 CPU 被誰吃掉：程式本身（Python）、壓縮、解碼、其他 ffmpeg、電腦上其他程式.
    自己記 cpu_times 差（不碰效能視窗用的計數）."""
    try:
        import psutil
        import webpc
        n = psutil.cpu_count() or 1
        me = psutil.Process()
        now = time.time()
        cur = {"self": sum(me.cpu_times()[:2])}
        roles: dict = {}
        for k in core.children():
            try:
                nm = k.name().lower()
                if not nm.startswith(("ffmpeg", "ffprobe")):
                    continue
                r = webpc._role(k.cmdline())
                g = "壓縮" if r.startswith("壓縮") else "解碼" if r.startswith("解碼") else "其他 ffmpeg"
                key = (k.pid, k.create_time())
                cur[key] = sum(k.cpu_times()[:2])
                roles[key] = g
            except Exception:
                continue
        tot = psutil.cpu_times()
        cur["all"] = sum(tot) - tot.idle
        prev = _CP.get(tag)
        if prev and now - prev[0] < 4 and _CP.get(tag + "_s"):     # 太短的區間不準：回上一次的
            return _CP[tag + "_s"]
        _CP[tag] = (now, cur, roles)
        if not prev:
            return ""
        t0, p0, _r0 = prev
        dt = max(1e-3, now - t0) * n
        agg: dict = {}
        for key, g in roles.items():
            d = cur[key] - p0.get(key, 0.0)
            agg[g] = agg.get(g, 0.0) + max(0.0, d)
        py = max(0.0, cur["self"] - p0.get("self", cur["self"]))
        allc = max(0.0, cur["all"] - p0.get("all", cur["all"]))
        rest = max(0.0, allc - py - sum(agg.values()))
        parts = [f"整台 {allc / dt * 100:.0f}%", f"程式本身 {py / dt * 100:.0f}%"]
        parts += [f"{g} {v / dt * 100:.0f}%" for g, v in sorted(agg.items(), key=lambda x: -x[1])]
        parts.append(f"電腦上其他程式 {rest / dt * 100:.0f}%")
        _CP[tag + "_s"] = "、".join(parts)
        return _CP[tag + "_s"]
    except Exception:
        return ""


def _gpu_note() -> str:
    try:
        from PySide6.QtWidgets import QApplication
        g = dict(getattr(getattr(QApplication.instance(), "_fs_perf", None), "gpu", {}) or {})
        if not g:
            return ""
        t = (f"｜顯示卡 {g.get('gpu') or 0:.0f}%、NVENC {g.get('enc') or 0:.0f}%、NVDEC {g.get('dec') or 0:.0f}%、"
             f"{g.get('clock') or 0:.0f}/{g.get('clock_max') or 0:.0f} MHz、{g.get('power') or 0:.0f}/{g.get('power_limit') or 0:.0f} W、"
             f"{g.get('temp') or 0:.0f}°C")
        if g.get("pstate"):
            t += f"、{g['pstate']}"
        if g.get("throttle"):
            t += f"、降頻：{g['throttle']}"
        return t
    except Exception:
        return ""
