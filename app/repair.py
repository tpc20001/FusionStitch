"""🩹 修復專區（工具）：拍攝時壞掉的片段，找出壞的那幾秒、剪掉，好的部分接起來變成可以轉檔的素材.

做法（不動原始檔，結果放在選的資料夾裡的「repaired」）：
  1. 分析：前、後鏡頭每一個檔都完整解碼一次（ffmpeg + showinfo），記下解碼出錯、跳格、提早讀不到的時間點。
     出錯的地方前後各多留 1 秒當作壞的區塊（幾格壞掉也整塊拿掉，看起來才順）；
     兩個壞點距離不到 3 秒就併成一塊；前、後鏡頭任何一個壞，那一段就兩個都不要。
  2. 修復：剩下的好區段（短於 3 秒的不要），前後鏡頭在「兩個都有關鍵格」的時間點起剪（不重新壓縮，畫質不變、很快），
     依序存成同一個編號的各章節：GPFR6179.MP4、GF016179.MP4、GF026179.MP4…（後鏡頭 GPBK／GB，聲音 WAV 也照剪）。
     快速轉檔讀到時會把章節接起來 → 一支沒有壞畫面的 360 影片。
  3. 後面整段讀不到（例：到 60% 就壞了）→ 只留前面好的。
  4. 打不開的（檔案結尾的索引不見，通常是錄影時沒電／拔卡）→ 這裡修不了，會說明。
修好的影片沒有陀螺儀資料（防震用），其他都一樣。之後測試沒問題，再整合進快速轉檔自動處理。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time

import core
import ffm as ff

PAD = 1.0          # 壞點前後各多拿掉幾秒
JOIN = 3.0         # 兩個壞點距離不到幾秒就併成一塊
MIN_GOOD = 3.0     # 好區段短於幾秒就不要
GAP = 1.0          # 畫格時間跳超過幾秒算壞
OUT = "repaired"
# 解碼器（h264／hevc）自己說的話、或讀檔時說資料不見了，才算壞（檔頭的一般警告不算）
ERR_RE = re.compile(r"^\[(h264|hevc)\s*@|partial file|invalid data found|error while decoding|corrupt", re.I)
PTS_RE = re.compile(r"pts_time:\s*([-\d.]+)")

_S = {"folder": "", "clips": {}, "busy": False, "cur": "", "frac": 0.0, "stop": False, "msg": ""}
_L = threading.Lock()


def _probe_dur(p: str) -> float:
    try:
        r = subprocess.run([ff.FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "json", p],
                           capture_output=True, timeout=60, creationflags=ff.NO_WINDOW)
        return float(json.loads(r.stdout.decode("utf-8", "ignore") or "{}").get("format", {}).get("duration") or 0)
    except Exception:
        return 0.0


def _open_err(p: str) -> str:
    r = subprocess.run([ff.FFPROBE, "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", p],
                       capture_output=True, timeout=60, creationflags=ff.NO_WINDOW)
    if r.returncode != 0:
        return (r.stderr.decode("utf-8", "ignore").strip().splitlines() or ["打不開"])[-1][-160:]
    return ""


def scan_file(p: str, prog=None) -> dict:
    """解碼一個檔 → {dur, last, bad:[(t0,t1)], errs, open_err}."""
    oe = _open_err(p)
    if oe:
        return {"dur": 0.0, "last": 0.0, "bad": [], "errs": 0, "open_err": oe}
    dur = _probe_dur(p)
    cmd = [ff.FFMPEG, "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info", "-threads", "0", "-i", p,
           "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", "showinfo=checksum=0", "-f", "null", "-"]
    import gentle
    pr = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=ff.NO_WINDOW)
    gw = gentle.watch(pr, (p,))                              # 🐢 慢慢讀；可以在效能調度停
    last, prev, bad, errs = None, None, [], 0
    tail = []
    try:
        for raw in pr.stderr:
            if _S["stop"]:
                pr.kill()
                break
            ln = raw.decode("utf-8", "ignore")
            if "Parsed_showinfo" in ln:
                m = PTS_RE.search(ln)
                if m:
                    t = float(m.group(1))
                    if prev is not None and t - prev > GAP:
                        bad.append((prev, t))
                    prev = last = t
                    if prog and dur:
                        prog(min(1.0, t / dur))
                continue
            if ERR_RE.search(ln.strip()):
                errs += 1
                t = last if last is not None else 0.0
                bad.append((t, t))
                tail = (tail + [ln.strip()])[-3:]
    finally:
        pr.wait()
        gw.close()
    last = last or 0.0
    if dur and last < dur - 1.0:                           # 後面讀不到
        bad.append((last, dur))
    return {"dur": dur or last, "last": last, "bad": bad, "errs": errs, "open_err": "", "tail": tail}


def merge(bad: list, dur: float) -> list:
    """壞點 → 壞的區塊（前後多留 PAD 秒、相近的併起來）."""
    xs = sorted((max(0.0, a - PAD), min(dur, b + PAD)) for a, b in bad)
    out = []
    for a, b in xs:
        if out and a - out[-1][1] < JOIN:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def good_from(bad: list, dur: float) -> list:
    out, t = [], 0.0
    for a, b in bad:
        if a - t >= MIN_GOOD:
            out.append((t, a))
        t = max(t, b)
    if dur - t >= MIN_GOOD:
        out.append((t, dur))
    return out


def _keys(p: str) -> list[float]:
    """關鍵格時間（只讀索引，很快）."""
    try:
        r = subprocess.run([ff.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time,flags",
                            "-of", "csv=p=0", p], capture_output=True, timeout=300, creationflags=ff.NO_WINDOW)
        ks = []
        for ln in r.stdout.decode("utf-8", "ignore").splitlines():
            a = ln.split(",")
            if len(a) >= 2 and "K" in a[1]:
                try:
                    ks.append(float(a[0]))
                except ValueError:
                    pass
        return sorted(ks)
    except Exception:
        return []


def _start_key(kf: list, kb: list, t: float, end: float) -> float | None:
    """t 之後第一個「前後鏡頭都有關鍵格」的時間."""
    for k in kf:
        if k < t - 0.01:
            continue
        if k >= end:
            return None
        if not kb or any(abs(k - x) < 0.04 for x in kb):
            return k
    return None


# ---------------------------------------------------------------- 狀態／動作
def listing(folder: str) -> dict:
    import clips as clips_mod
    if folder and folder != _S["folder"] and not _S["busy"]:
        _S.update(folder=folder, clips={})
    folder = _S["folder"]
    rows = []
    if folder and os.path.isdir(folder):
        try:
            cs = [c for c in clips_mod.scan(folder) if c.get("kind") == "video"]
        except Exception:
            cs = []
        for c in cs:
            r = _S["clips"].get(c["id"]) or {}
            rows.append({"id": c["id"], "name": c["name"], "num": c["num"], "complete": c["complete"],
                         "chapters": len(c["front"]), "state": r.get("state", ""), "msg": r.get("msg", ""),
                         "dur": r.get("dur", 0), "bad": r.get("bad", []), "good": r.get("good", []),
                         "out": r.get("out", "")})
    return {"folder": folder, "clips": rows, "busy": _S["busy"], "cur": _S["cur"], "frac": _S["frac"], "msg": _S["msg"],
            "out_dir": os.path.join(folder, OUT) if folder else ""}


def _clip(cid: str):
    import clips as clips_mod
    return next((c for c in clips_mod.scan(_S["folder"]) if c["id"] == cid), None)


def analyse_one(c: dict) -> dict:
    """前、後鏡頭各章節都解碼 → 整支的壞區塊／好區段（以整支的時間算）."""
    r = {"state": "analysing", "msg": "分析中…"}
    _S["clips"][c["id"]] = r
    off, bad_all, durs, errs, total = 0.0, [], [], 0, 0.0
    n = len(c["front"])
    for i in range(n):
        f, b = c["front"][i], c["back"][i]
        res = []
        for k, p in enumerate((f, b)):
            def prog(x, i=i, k=k):
                _S["frac"] = (i * 2 + k + x) / (n * 2)
            _S["cur"] = f"{c['name']}：第 {i + 1}/{n} 章 {'前' if k == 0 else '後'}鏡頭"
            res.append(scan_file(p, prog))
            if _S["stop"]:
                r.update(state="", msg="已停止")
                return r
        oe = res[0]["open_err"] or res[1]["open_err"]
        if oe:
            if i == 0:
                ref_ = _find_ref(c)
                if ref_:
                    r.update(state="rescue", msg=f"打不開（{oe}）：檔案結尾的索引不見了（多半是錄影中沒電／拔卡）。"
                                                 f"可以用同一台相機的 {os.path.basename(ref_[0])} 當參考，把影像撈回來（沒有聲音）→ 按「修復」")
                else:
                    r.update(state="cant", msg=f"打不開（{oe}）：檔案結尾的索引不見了（多半是錄影中沒電／拔卡）；"
                                               "同一個資料夾找不到可以當參考的好檔，修不了")
                return r
            bad_all.append((off, off + 1e9))           # 後面的章節打不開：從這裡之後都不要
            break
        d = min(res[0]["dur"], res[1]["dur"]) or max(res[0]["dur"], res[1]["dur"])
        for x in res:
            bad_all += [(off + a, off + bb) for a, bb in x["bad"]]
            errs += x["errs"]
        durs.append(d)
        off += d
    total = off
    bad = merge([(a, min(b_, total)) for a, b_ in bad_all], total)
    good = good_from(bad, total)
    lost = sum(b_ - a for a, b_ in bad)
    if not bad:
        msg = f"整支都好好的（{total:.0f} 秒），不用修"
        st = "ok"
    elif not good:
        msg = f"幾乎整支都壞了（壞 {lost:.0f} / {total:.0f} 秒），沒有可以留的"
        st = "bad"
    else:
        msg = (f"壞 {len(bad)} 段、共 {lost:.0f} 秒；留下 {len(good)} 段好的共 {sum(b_ - a for a, b_ in good):.0f} 秒"
               + (f"（解碼錯誤 {errs} 次）" if errs else ""))
        st = "fixable"
    r.update(state=st, msg=msg, dur=total, bad=[[round(a, 2), round(b_, 2)] for a, b_ in bad],
             good=[[round(a, 2), round(b_, 2)] for a, b_ in good], durs=durs)
    core.log(f"repair analyse GP{c['num']}: {msg} bad={r['bad']}", "job_log.txt")
    return r


def _cut(src: str, t0: float, t1: float, dst: str, video: bool) -> bool:
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".tmp" + os.path.splitext(dst)[1]
    maps = ["-map", "0:v:0", "-map", "0:a?"] if video else ["-map", "0:a:0"]
    cmd = [ff.FFMPEG, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-ss", f"{t0:.3f}", "-to", f"{t1:.3f}",
           "-i", src, *maps, "-c", "copy", "-map_metadata", "0", "-avoid_negative_ts", "make_zero"]
    if video:
        cmd += ["-movflags", "+faststart", "-f", "mp4"]
    else:
        cmd += ["-f", "wav"]
    import gentle
    r = gentle.run(cmd + [tmp], (src, tmp), timeout=3600)              # 🐢 慢慢讀寫
    if r.returncode != 0 or not os.path.exists(tmp) or os.path.getsize(tmp) < 1000:
        try:
            os.remove(tmp)
        except OSError:
            pass
        core.log(f"repair cut {src} {t0}-{t1}: {r.stderr.decode('utf-8', 'ignore')[-300:]}", "job_log.txt")
        return False
    os.replace(tmp, dst)
    return True


def fix_one(c: dict, base: str | None = None) -> dict:
    """好區段剪出來 → repaired\\100GFRNT\\GPFR<num>.MP4、GF01<num>.MP4…（後鏡頭、WAV 一樣）."""
    r = _S["clips"].get(c["id"]) or {}
    if r.get("state") == "rescue":
        return _rescue_then_fix(c, base)
    if r.get("state") != "fixable":
        r = analyse_one(c)
        if r.get("state") == "rescue":
            return _rescue_then_fix(c, base)
        if r.get("state") != "fixable":
            return r
    r.update(state="fixing", msg="剪接中…")
    durs = r.get("durs") or []
    base = base or os.path.join(_S["folder"], OUT)
    num = c["num"]
    import clips as clips_mod
    for sub in ("100GFRNT", "100GBACK"):                # 同一個編號以前修過的先清掉（不然舊的章節會被接進來）
        d_ = os.path.join(base, sub)
        try:
            for n_ in os.listdir(d_):
                m_ = clips_mod.VIDEO_RE.match(n_.upper())
                if m_ and m_.group(3) == num:
                    os.remove(os.path.join(d_, n_))
        except OSError:
            pass
    # 好區段（整支時間）→ 每一章裡的好區段
    pieces, off = [], 0.0
    for i, d in enumerate(durs):
        for a, b in r["good"]:
            s, e = max(a, off), min(b, off + d)
            if e - s >= MIN_GOOD:
                pieces.append((i, s - off, e - off))
        off += d
    kcache = {}
    k = 0
    made = []
    for n_, (i, s, e) in enumerate(pieces):
        _S["cur"] = f"{c['name']}：剪第 {n_ + 1}/{len(pieces)} 段"
        _S["frac"] = n_ / max(1, len(pieces))
        f, b = c["front"][i], c["back"][i]
        if i not in kcache:
            kcache[i] = (_keys(f), _keys(b))
        st = _start_key(*kcache[i], s, e - MIN_GOOD) if s > 0.05 else 0.0
        if st is None:
            continue
        fn = f"GPFR{num}.MP4" if k == 0 else f"GF{k:02d}{num}.MP4"
        bn = f"GPBK{num}.MP4" if k == 0 else f"GB{k:02d}{num}.MP4"
        df_ = os.path.join(base, "100GFRNT", fn)
        db_ = os.path.join(base, "100GBACK", bn)
        if not (_cut(f, st, e, df_, True) and _cut(b, st, e, db_, True)):
            for x in (df_, db_):
                try:
                    os.remove(x)
                except OSError:
                    pass
            continue
        wavs = c.get("wavs") or []
        if i < len(wavs) and wavs[i]:
            _cut(wavs[i], st, e, os.path.join(base, "100GBACK", bn[:-4] + ".WAV"), False)
        made.append((round(st, 1), round(e, 1)))
        k += 1
        if _S["stop"]:
            break
    if not made:
        r.update(state="bad", msg="剪不出可以用的段落（找不到前後鏡頭都能起剪的位置）")
        return r
    keep = sum(b_ - a for a, b_ in made)
    r.update(state="fixed", out=os.path.join(base), msg=f"✔ 修好了：{len(made)} 段、共 {keep:.0f} 秒（壞的 {r['dur'] - keep:.0f} 秒拿掉了）→ {base}")
    try:
        with open(os.path.join(base, "說明.txt"), "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M')}  GP{num}：留下 {made}（秒，以各章節自己的時間），"
                     f"拿掉 {r['bad']}（秒，整支的時間）\n")
    except OSError:
        pass
    core.log(f"repair fix GP{num}: {made} -> {base}", "job_log.txt")
    return r


def start(action: str, ids: list) -> dict:
    if _S["busy"]:
        return {"ok": False, "message": "上一個還在做，請等一下（或按停止）"}
    if not _S["folder"] or not os.path.isdir(_S["folder"]):
        return {"ok": False, "message": "先選資料夾"}
    if not ids:
        return {"ok": False, "message": "沒有勾選影片"}
    _S.update(busy=True, stop=False, frac=0.0, cur="", msg="")

    def run():
        try:
            for cid in ids:
                if _S["stop"]:
                    break
                c = _clip(cid)
                if not c:
                    continue
                if not c["complete"]:
                    _S["clips"][cid] = {"state": "cant", "msg": "前後鏡頭不完整（少一個鏡頭），修不了"}
                    continue
                (fix_one if action == "fix" else analyse_one)(c)
        except Exception as e:
            _S["msg"] = f"出錯：{e}"
            core.log(f"repair: {e}", "job_log.txt")
        finally:
            _S.update(busy=False, cur="", frac=0.0)
    threading.Thread(target=run, daemon=True, name="repair").start()
    return {"ok": True, "message": ("開始分析" if action != "fix" else "開始修復") + f" {len(ids)} 支（在電腦上做，可以離開這頁）"}


def stop() -> dict:
    _S["stop"] = True
    return {"ok": True, "message": "會在目前這個檔做完後停止"}


def auto(c: dict) -> dict | None:
    """轉檔失敗後的重試用：找出壞的地方、剪掉，回傳「修好的片段」（跟 clips.scan 一樣的格式）；修不了 → None.
    修好的檔放在素材資料夾裡的 repaired（跟修復專區一樣），原始檔不動."""
    import clips as clips_mod
    import srcrec
    top = srcrec.top_of_clip(c)
    if not top or not c.get("complete"):
        return None
    r = analyse_one(c)
    base = os.path.join(top, OUT)
    if r.get("state") == "rescue":
        r = _rescue_then_fix(c, base)              # 檔案索引不見：用參考檔撈影像再剪
    elif r.get("state") != "fixable":
        core.log(f"repair auto GP{c.get('num')}: {r.get('msg')}", "job_log.txt")
        return None
    else:
        r = fix_one(c, base)
    if r.get("state") != "fixed":
        return None
    cs = [x for x in clips_mod.scan(base) if x.get("kind") == "video" and x.get("num") == c.get("num")]
    if not cs or not cs[0].get("complete"):
        return None
    out = cs[0]
    out["repair_msg"] = r.get("msg", "")
    out["repair_cut"] = round(float(r.get("dur") or 0) - sum(b - a for a, b in r.get("good") or []), 1)
    return out


# ---------------------------------------------------------------- 打不開的檔（索引 moov 不見）：用參考檔救影像
def _boxes(f, start=0, end=None):
    """頂層 box：[(type, 開始, 內容開始, 結束)]（mdat 沒寫完的大小 0 → 到檔尾）."""
    out = []
    pos = start
    if end is None:
        f.seek(0, 2)
        end = f.tell()
    while pos + 8 <= end:
        f.seek(pos)
        h = f.read(16)
        size = int.from_bytes(h[:4], "big")
        typ = h[4:8].decode("latin-1", "replace")
        hdr = 8
        if size == 1:
            size = int.from_bytes(h[8:16], "big")
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr or not typ.isprintable():
            break
        out.append((typ, pos, pos + hdr, min(end, pos + size)))
        pos += size
    return out


def _ref_params(ref: str) -> dict:
    """參考檔：編碼（h264／hevc）、每秒格數、參數集（SPS／PPS／VPS，Annex B）."""
    r = subprocess.run([ff.FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=codec_name,r_frame_rate", "-of", "json", ref], capture_output=True, timeout=60,
                       creationflags=ff.NO_WINDOW)
    st = (json.loads(r.stdout.decode("utf-8", "ignore") or "{}").get("streams") or [{}])[0]
    codec = st.get("codec_name", "h264")
    rate = st.get("r_frame_rate", "30000/1001")
    bsf = "hevc_mp4toannexb" if codec == "hevc" else "h264_mp4toannexb"
    r = subprocess.run([ff.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", ref, "-map", "0:v:0", "-c", "copy",
                        "-bsf:v", bsf, "-frames:v", "1", "-f", codec, "-"], capture_output=True, timeout=120,
                       creationflags=ff.NO_WINDOW)
    data = r.stdout
    ps = b""
    for nal in data.split(b"\x00\x00\x00\x01")[1:]:
        t = ((nal[0] >> 1) & 0x3F) if codec == "hevc" else (nal[0] & 0x1F)
        if (codec == "hevc" and t in (32, 33, 34)) or (codec != "hevc" and t in (7, 8)):
            ps += b"\x00\x00\x00\x01" + nal.rstrip(b"\x00")
    return {"codec": codec, "rate": rate, "ps": ps}


def _nal_ok(b: bytes, o: int, codec: str, limit: int) -> int:
    """b[o:] 看起來是一個「長度＋NAL」嗎？是 → 回傳這一個 NAL 的總長；不是 → 0."""
    if o + 5 > len(b):
        return 0
    L = int.from_bytes(b[o:o + 4], "big")
    if L < 2 or L > limit:
        return 0
    h = b[o + 4]
    if h & 0x80:
        return 0
    if codec == "hevc":
        t = (h >> 1) & 0x3F
        if t > 40 or (b[o + 5] & 0x07) == 0 or b[o + 5] >> 3:
            return 0
        if (32 <= t <= 34 and L > 1024) or (t in (35, 39, 40) and L > 1 << 16) or (21 < t < 32):
            return 0
    else:
        t = h & 0x1F
        if t not in (1, 5, 6, 7, 8, 9):
            return 0
        if t == 5 and (h & 0x60) == 0:
            return 0
        if (t in (7, 8) and L > 1024) or (t == 6 and L > 1 << 16) or (t == 9 and L > 16):
            return 0
    return 4 + L


def _med(xs: list) -> float:
    return sorted(xs)[len(xs) // 2] if xs else 0.0


def _first_slice(b: bytes, o: int, codec: str) -> bool:
    """影像格而且是一張畫面的第一片（H.264 first_mb_in_slice＝0／HEVC first_slice_segment_in_pic_flag）."""
    if o + 7 > len(b) or not _vcl_end(b, o, codec):
        return False
    return bool(b[o + (6 if codec == "hevc" else 5)] & 0x80)


def _vcl_end(b: bytes, o: int, codec: str) -> bool:
    """o 是一個影像格（不是參數集）."""
    h = b[o + 4]
    t = ((h >> 1) & 0x3F) if codec == "hevc" else (h & 0x1F)
    return (codec == "hevc" and t < 32) or (codec != "hevc" and t in (1, 5))


def rescue(path: str, ref: str, out_mp4: str, progress=None) -> dict:
    """moov 不見的 GoPro 檔：從 mdat 裡把影像 NAL 一個一個撈出來（中間的聲音、陀螺儀資料跳過），
    接上參考檔的參數集，包成新的 MP4（只有影像，沒有聲音）. → {ok, frames, seconds, msg}."""
    rp = _ref_params(ref)
    codec = rp["codec"]
    if not rp["ps"]:
        return {"ok": False, "msg": "參考檔讀不到編碼參數"}
    limit = 6 << 20
    tmp = out_mp4 + ".es"
    n_vcl = 0
    sizes: list = []
    with open(path, "rb") as f:
        bx = _boxes(f)
        md = next((x for x in bx if x[0] == "mdat"), None)
        if md is None:
            return {"ok": False, "msg": "檔案裡找不到影像資料（mdat）"}
        start, end = md[2], md[3]
        total = max(1, end - start)
        with open(tmp, "wb") as o:
            o.write(rp["ps"])
            pos = start
            CH = 64 << 20
            carry = b""
            base = start
            while base < end:
                f.seek(base)
                b = carry + f.read(min(CH, end - base))
                bstart = base - len(carry)
                i = 0
                n = len(b)
                while i + 5 <= n:
                    k = _nal_ok(b, i, codec, limit)
                    if k:
                        nxt = i + k
                        if nxt + 5 > n and bstart + n < end:
                            break                                  # 這一個（或下一個的開頭）跨到下一區塊：下一輪再看
                        # 下一個也要像 NAL（或剛好到底），才相信這一個（聲音資料偶爾也會像）
                        k2 = _nal_ok(b, nxt, codec, limit) if bstart + nxt < end else 0
                        if k2 and nxt + k2 + 5 <= n and bstart + nxt + k2 < end:
                            # 再往下看一個：連續三個都像才相信（聲音資料偶爾會剛好像一個）；
                            # 下下一個不像也可以，只要下一個是影像格（一個區塊的最後一格後面接聲音）
                            k2 = _nal_ok(b, nxt + k2, codec, limit) or (k2 if _vcl_end(b, nxt, codec) else 0)
                        if not k2 and bstart + nxt < end and _first_slice(b, i, codec) and k <= max(256 << 10, 3 * _med(sizes)):
                            k2 = -1                     # 一格影像後面直接接聲音（每格交錯的檔）：開頭像、大小合理就收
                        cap_ = max(256 << 10, 3 * _med(sizes))
                        if bstart + nxt >= end and k > cap_:
                            k2 = 0                      # 一下子跳到檔尾之後：多半是假的（真的最後一格不會這麼大）
                        elif bstart + nxt >= end:
                            k2 = -1
                        if k2:
                            h = b[i + 4]
                            t = ((h >> 1) & 0x3F) if codec == "hevc" else (h & 0x1F)
                            if (codec == "hevc" and t < 32) or (codec != "hevc" and t in (1, 5)):
                                n_vcl += 1
                                sizes.append(k)
                                if len(sizes) > 200:
                                    del sizes[:100]
                            if not ((codec == "hevc" and t in (32, 33, 34)) or (codec != "hevc" and t in (7, 8))):
                                o.write(b"\x00\x00\x00\x01")
                                o.write(b[i + 4:i + k])
                            i = nxt
                            continue
                    i += 1
                carry = b[i:]
                base = bstart + n
                if len(carry) > limit + 8:                   # 一大段都不像：丟掉
                    carry = b""
                if progress:
                    progress(min(1.0, (base - start) / total))
                if _S.get("stop"):
                    break
    if n_vcl < 30:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return {"ok": False, "msg": f"只撈到 {n_vcl} 格，救不回來"}
    import gentle
    r = gentle.run([ff.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-r", rp["rate"], "-f", codec,
                        "-i", tmp, "-c", "copy", "-movflags", "+faststart", out_mp4], (tmp, out_mp4), timeout=3600)
    try:
        os.remove(tmp)
    except OSError:
        pass
    if r.returncode != 0 or not os.path.exists(out_mp4):
        return {"ok": False, "msg": "包成 MP4 失敗：" + r.stderr.decode("utf-8", "ignore")[-200:]}
    d = _probe_dur(out_mp4)
    return {"ok": True, "frames": n_vcl, "seconds": d, "msg": f"救回 {d:.0f} 秒影像（沒有聲音）"}



def _find_ref(c: dict):
    """同一個資料夾（或上一層）裡另一支打得開的完整影片：(前鏡頭檔, 後鏡頭檔)."""
    import clips as clips_mod
    import srcrec
    top = srcrec.top_of_clip(c)
    for folder in (top, os.path.dirname(top)):
        try:
            cs = [x for x in clips_mod.scan(folder) if x.get("kind") == "video" and x.get("complete") and x["num"] != c["num"]]
        except Exception:
            continue
        for x in cs[:12]:
            if not _open_err(x["front"][0]) and not _open_err(x["back"][0]):
                return x["front"][0], x["back"][0]
    return None


def _rescue_then_fix(c: dict, base: str | None = None) -> dict:
    """索引不見的章節：先用參考檔撈出影像，再照一般的方式找壞處、剪接."""
    r = _S["clips"].setdefault(c["id"], {})
    ref = _find_ref(c)
    if not ref:
        r.update(state="cant", msg="找不到可以當參考的好檔")
        return r
    base = base or os.path.join(_S["folder"], OUT)
    rdir = os.path.join(base, "_rescue")
    os.makedirs(rdir, exist_ok=True)
    nc = dict(c, front=list(c["front"]), back=list(c["back"]), wavs=list(c.get("wavs") or []))
    got = []
    for i in range(len(c["front"])):
        for key, refp in (("front", ref[0]), ("back", ref[1])):
            src = c[key][i]
            if not _open_err(src):
                continue
            r.update(state="fixing", msg=f"用參考檔撈第 {i + 1} 章{'前' if key == 'front' else '後'}鏡頭的影像…")
            _S["cur"] = f"{c['name']}：撈影像（第 {i + 1} 章 {'前' if key == 'front' else '後'}鏡頭）"
            out = os.path.join(rdir, os.path.basename(src))
            res = rescue(src, refp, out, progress=lambda x: _S.__setitem__("frac", x))
            if not res.get("ok"):
                r.update(state="cant", msg=f"撈不回來：{res.get('msg')}")
                return r
            nc[key][i] = out
            got.append(res)
    _S["clips"][c["id"]] = r = {"state": "", "msg": ""}
    r2 = analyse_one(nc)
    if r2.get("state") == "ok":                      # 撈回來的整支都好：整段當好的，照樣剪到 repaired
        r2.update(state="fixable", good=[[0.0, r2.get("dur", 0)]], bad=[])
    _S["clips"][nc["id"]] = r2
    if r2.get("state") != "fixable":
        return r2
    r3 = fix_one(nc, base)
    try:
        import shutil
        shutil.rmtree(rdir, ignore_errors=True)
    except Exception:
        pass
    if r3.get("state") == "fixed":
        r3["msg"] = "撈回影像（沒有聲音）＋" + r3.get("msg", "")
    return r3
