"""📋 給 Claude 的 LOG 摘要：把 job_log 裡跟速度有關的行整理成幾十行文字（貼到對話裡就好，不用傳整包）.

整理：⏱ 每段計時（平均每格各花多少）、🔬 抽樣、🧮 CPU 分配、🔎 解碼檢查、🧪 自動調校、失敗、各步驟時間.
"""
from __future__ import annotations

import collections
import re
import time

import core

_TS = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\] (.*)")
_PART = re.compile(r"⏱ #(\d+) 第 \d+/\d+ 段：(\d+) 格 ([\d.]+) 秒（([\d.]+) 格/秒）｜讀原檔 ([\d.]+)、拼接 ([\d.]+)、等編碼 ([\d.]+)、"
                   r"其他 ([\d.]+) 秒(?:、壓縮器收尾 ([\d.]+) 秒)?.*?同時 (\d+) 段")
_STAGE = re.compile(r"⏱ #(\d+) ([^：第]+)：([\d.]+) 秒")


def _lines(minutes: float, name: str = "job_log.txt"):
    p = core.LOG_DIR / name
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8_000_000))
            data = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    t0 = time.time() - minutes * 60
    out = []
    keep = False
    for ln in data.splitlines():
        m = _TS.match(ln)
        if not m:
            if keep and out and len(out[-1][1]) < 3000:   # 多行的紀錄（卡住時的堆疊）接在上一筆後面
                out[-1] = (out[-1][0], out[-1][1] + "\n" + ln)
            continue
        try:
            t = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            keep = False
            continue
        keep = t >= t0
        if keep:
            out.append((t, m.group(2)))
    return out


def make(minutes: float = 120) -> str:
    L = _lines(minutes)
    head = [f"FusionStitch V{core.APP_VERSION} · {_pc()} · 最近 {minutes:.0f} 分鐘的 job_log 摘要（{len(L)} 行）"]
    if not L:
        return head[0] + "\n（這段時間沒有紀錄）"
    # ⏱ 每段：每格平均（毫秒）
    parts = collections.defaultdict(list)
    for _t, s in L:
        m = _PART.search(s)
        if m:
            n = max(1, int(m.group(2)))
            parts[int(m.group(10))].append({"fps": float(m.group(4)), "read": float(m.group(5)) / n * 1000,
                                            "gpu": float(m.group(6)) / n * 1000, "put": float(m.group(7)) / n * 1000,
                                            "oth": float(m.group(8)) / n * 1000,
                                            "tail": float(m.group(9) or 0)})
    out = head[:]
    if parts:
        out.append("\n⏱ 每段（每格平均毫秒）")
        for w, xs in sorted(parts.items()):
            a = {k: sum(x[k] for x in xs) / len(xs) for k in xs[0]}
            out.append(f"  同時 {w} 段 × {len(xs)} 段：每段 {a['fps']:.1f} 格/秒（全部約 {a['fps'] * w:.1f}）｜讀原檔 {a['read']:.0f}、"
                       f"拼接 {a['gpu']:.0f}、等編碼 {a['put']:.0f}、其他 {a['oth']:.0f} ms｜壓縮器收尾平均 {a['tail']:.0f} 秒")
    st = collections.defaultdict(list)
    for _t, s in L:
        m = _STAGE.search(s)
        if m and "段" not in m.group(2):
            st[m.group(2).strip()].append(float(m.group(3)))
    if st:
        out.append("\n⏱ 各步驟（平均秒 · 次數 · 最久）")
        for k, v in sorted(st.items(), key=lambda x: -sum(x[1]) / len(x[1])):
            out.append(f"  {k}：{sum(v) / len(v):.1f} 秒 · {len(v)} 次 · 最久 {max(v):.0f}")
    for tag, n in (("🔬", 3), ("🧮", 3), ("🔎", 2), ("🧪", 6), ("🖱", 4)):
        xs = [s for _t, s in L if s.startswith(tag)]
        if xs:
            out.append(f"\n{tag} 最近 {min(n, len(xs))} 行（共 {len(xs)}）")
            out += ["  " + x[:400] for x in xs[-n:]]
    try:                                                  # 🖱 主程式順不順（freeze_log.txt）
        FL = _lines(minutes, "freeze_log.txt")
        stuck = [s for _t, s in FL if s.startswith("畫面卡住")]
        hot = [s for _t, s in FL if s.startswith("🖱")]
        rst = [s for _t, s in FL if s.startswith("🔄")]
        if stuck or hot or rst:
            out.append(f"\n🖱 主程式：卡住 {len(stuck)} 次" + (f"、重新啟動 {len(rst)} 次（最近：{rst[-1][:80]}）" if rst else ""))
            out += ["  " + x[:600].replace("\n", "\n  ") for x in (stuck[-2:] + hot[-1:])]
    except Exception:
        pass
    try:                                                  # ⏱ 最近一次開程式花多久（app_log.txt）
        AL = _lines(max(minutes, 24 * 60), "app_log.txt")
        su = [s for _t, s in AL if s.startswith("⏱ 開程式")]
        sp = [s for _t, s in AL if s.startswith("⏱ 建頁面")]
        if su:
            out.append("\n" + su[-1] + (("\n" + sp[-1]) if sp else ""))
    except Exception:
        pass
    try:                                                  # 💥 程式突然不見的紀錄（fatal_log.txt，最近一次）
        fp = core.LOG_DIR / "fatal_log.txt"
        if fp.exists() and time.time() - fp.stat().st_mtime < 3 * 86400:
            with open(fp, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 60_000))
                tx = f.read().decode("utf-8", "replace")
            k = max(tx.rfind("Windows fatal exception"), tx.rfind("Fatal Python error"))
            if k >= 0:
                out.append("\n💥 程式當掉過（fatal_log 最近一次）：\n  " + tx[k:k + 2500].replace("\n", "\n  "))
    except Exception:
        pass
    fails = [s for _t, s in L if "FAILED" in s or "失敗" in s[:40]]
    if fails:
        out.append(f"\n✖ 失敗 {len(fails)} 次，最近 3 個")
        out += ["  " + x[:300] for x in fails[-3:]]
    try:
        g = {}
        from PySide6.QtWidgets import QApplication
        pf = getattr(QApplication.instance(), "_fs_perf", None)
        if pf is not None:
            g = dict(pf.gpu or {})
            out.append(f"\n🖥 {getattr(pf, 'gpu_name', '')}｜設定：同時 {core.cfg('parallel_jobs')} 支、每支 {core.cfg('parallel_segments')} 段、"
                       f"顯示卡 {core.cfg('gpu_jobs')} 支、安全模式 {'開' if core.cfg('safe_mode') else '關'}"
                       + (f"、降頻 {g.get('throttle')}" if g.get("throttle") else ""))
    except Exception:
        pass
    return "\n".join(out)


def _pc() -> str:
    try:
        import srcrec
        return srcrec.pc()
    except Exception:
        return "PC"
