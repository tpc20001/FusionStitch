"""Chapter-aware decoding.

A Fusion recording is split into chapters per lens (GPFR0012, GF010012, ...).
Every read seeks *inside the chapter file that holds the wanted frame*
(fast keyframe seek) instead of seeking through an FFmpeg concat list, which
decodes from the very first chapter and was the cause of the CPU spikes and
"無法解碼影格" errors in the web version.
"""
from __future__ import annotations

import os
import queue
import struct
import subprocess
import time
import threading
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

import ffm as ff


@lru_cache(maxsize=8192)                 # (📂 一次加好幾個資料夾：先在背景讀好，加入佇列時不用再等)
def _probe_cached(path: str, mtime: float) -> dict:
    return ff.probe(path)


_MT: dict = {}           # 路徑 → (查的時間, 修改時間)：2 分鐘內不再去問硬碟（網路磁碟一問就慢）
_TLC: dict = {}          # 檔案清單 → (時間, Timeline)


def probe(path: str) -> dict:
    import time as _t
    c = _MT.get(path)
    now = _t.time()
    if c and now - c[0] < 120:
        mt = c[1]
    else:
        mt = os.path.getmtime(path)
        if len(_MT) > 20000:
            _MT.clear()
        _MT[path] = (now, mt)
    return _probe_cached(path, mt)


def timeline_nowait(files: list[str]) -> "Timeline":
    """畫面執行緒用：有現成的就回；沒有 → 背景去讀，這次丟 LookupError（呼叫的人用預設值）。其他執行緒照常讀."""
    import time as _t
    k = tuple(files)
    c = _TLC.get(k)
    if c and _t.time() - c[0] < 600:
        return c[1]
    import bgwork
    if bgwork.on_ui():
        if _t.time() - _TLF.get(k, 0) < 120:
            raise LookupError("讀不到（2 分鐘後再試）")    # 壞檔／不在的：不要每 3 秒叫背景再跑一次 ffprobe

        def _bg(fs=list(files), k=k):
            try:
                timeline(fs)
            except Exception:
                _TLF[k] = _t.time()
        bgwork.later(("tl", k), _bg)
        raise LookupError("背景讀取中")
    return timeline(files)


_TLF: dict = {}


@dataclass
class Timeline:
    files: list[str]
    fps: float
    fps_str: str
    width: int
    height: int
    frames: list[int] = field(default_factory=list)       # frames per chapter
    durations: list[float] = field(default_factory=list)
    color_range: str | None = None
    audio: dict | None = None

    @property
    def total_frames(self) -> int:
        return sum(self.frames)

    @property
    def duration(self) -> float:
        return sum(self.durations)

    @property
    def starts(self) -> list[int]:
        out, acc = [], 0
        for n in self.frames:
            out.append(acc)
            acc += n
        return out

    def locate(self, frame: int) -> tuple[int, int]:
        """Global frame -> (chapter index, frame inside chapter)."""
        frame = max(0, min(frame, self.total_frames - 1))
        for i, s in enumerate(self.starts):
            if frame < s + self.frames[i]:
                return i, frame - s
        return len(self.files) - 1, self.frames[-1] - 1


def timeline(files: list[str]) -> Timeline:
    import time as _t
    k = tuple(files)
    c = _TLC.get(k)
    if c and _t.time() - c[0] < 600:
        return c[1]
    tl = _timeline(files)
    if len(_TLC) > 5000:                             # 💾 只是快取：太多就重來
        _TLC.clear()
    _TLC[k] = (_t.time(), tl)
    return tl


def _timeline(files: list[str]) -> Timeline:
    infos = [probe(p) for p in files]
    i0 = infos[0]
    tl = Timeline(files=list(files), fps=i0["fps"], fps_str=i0["fps_str"], width=i0["width"],
                  height=i0["height"], color_range=i0.get("color_range"), audio=i0.get("audio"))
    for inf in infos:
        n = inf.get("nb_frames") or int(round(inf["duration"] * inf["fps"]))
        tl.frames.append(n)
        tl.durations.append(n / inf["fps"])
    return tl


FAST_PIPE = os.environ.get("FS_FAST_PIPE", "1") != "0"
BIG_PIPE = os.environ.get("FS_BIG_PIPE", "1") != "0"


_PK: dict = {}


def _peeker(proc):
    """Windows 大管線：回傳「管線裡現在有幾個位元組」的函式；其他情況 None."""
    if os.name != "nt" or not getattr(proc, "_bigpipe", False) or _safe():
        return None
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes as W
        k32 = _PK.get("k")
        if k32 is None:                           # 自己的一份、型別寫清楚（64 位元 handle 不截斷）
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.PeekNamedPipe.argtypes = [W.HANDLE, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, ctypes.POINTER(W.DWORD),
                                          ctypes.c_void_p]
            k32.PeekNamedPipe.restype = W.BOOL
            _PK["k"] = k32
        h = msvcrt.get_osfhandle(proc.stdout.fileno())
        av = W.DWORD()

        def peek() -> int:
            if not k32.PeekNamedPipe(h, None, 0, None, ctypes.byref(av), None):
                return 1 << 30                    # 問不到（例如寫的那端關了）：直接去讀
            return av.value
        return peek
    except Exception:
        return None


def _safe() -> bool:
    """🛟 安全模式（連續失敗後自動打開）：這一輪的加速新做法先不用."""
    try:
        import core
        return bool(core.cfg("safe_mode"))
    except Exception:
        return False


def _tie(p):
    """轉檔的 FFmpeg 一開就綁在主程式上：主程式不在了它也結束."""
    try:
        import cpucap
        cpucap.tie(p.pid)
    except Exception:
        pass
    return p


def popen_bigpipe_in(cmd: list, creationflags=0) -> subprocess.Popen:
    """Windows：送給壓縮器的 stdin 用 64 MB 的管線：寫一張畫面（4K 10-bit 約 50 MB）可以一口氣放進去，
    不用一小塊一小塊等 ffmpeg 讀；壓縮器偶爾慢一下也不會馬上卡住拼接. 其他系統／失敗 → 一般的管線."""
    if os.name == "nt" and BIG_PIPE and not _safe():
        try:
            import _winapi
            import msvcrt
            r, w = _winapi.CreatePipe(None, 1 << 26)
            rfd = msvcrt.open_osfhandle(r, os.O_RDONLY)
            try:
                p = subprocess.Popen(cmd, stdin=rfd, stderr=subprocess.PIPE, creationflags=creationflags)
            except Exception:
                _winapi.CloseHandle(w)            # 開不起來：另一頭也關掉（不漏 handle）
                raise
            finally:
                os.close(rfd)
            p.stdin = open(msvcrt.open_osfhandle(w, 0), "wb")
            return _tie(p)
        except Exception:
            pass
    return _tie(subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creationflags))


def popen_bigpipe(cmd: list, creationflags=0) -> subprocess.Popen:
    """Windows：stdout 用 32 MB 的管線（預設只有 4 KB），一張 4K 畫面一兩次就讀完，
    讀的執行緒不用為了一張畫面醒來幾百次、搶幾百次 Python 的鎖。其他系統／失敗 → 一般的管線."""
    if os.name == "nt" and BIG_PIPE and not _safe():
        try:
            import _winapi
            import msvcrt
            r, w = _winapi.CreatePipe(None, 1 << 25)
            wfd = msvcrt.open_osfhandle(w, 0)
            try:
                p = subprocess.Popen(cmd, stdout=wfd, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                     creationflags=creationflags, bufsize=0)
            except Exception:
                _winapi.CloseHandle(r)            # 開不起來：另一頭也關掉（不漏 handle）
                raise
            finally:
                os.close(wfd)
            p.stdout = open(msvcrt.open_osfhandle(r, os.O_RDONLY), "rb", buffering=0)
            p._bigpipe = True
            return _tie(p)
        except Exception:
            pass
    return _tie(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            creationflags=creationflags, bufsize=0))


class FrameReader(threading.Thread):
    """Decodes `count` frames starting at global frame `start` across chapters.

    raw=True: NV12 bytes straight from NVDEC (GPU paths); otherwise (Y, U, V)
    numpy planes. scale=(w, h) decodes resized on the GPU (preview).
    Frames before the timeline start (negative start, used for the back-lens
    offset) repeat the first frame so both lenses stay frame-locked.
    """

    def __init__(self, tl: Timeline, start: int, count: int | None = None, raw=True,
                 scale: tuple[int, int] | None = None, gpu=True, qsize=4, step: int = 1, ring: bool = False,
                 threads: int | None = None):
        super().__init__(daemon=True, name="fs-reader")
        self.tl, self.start_frame, self.raw, self.scale, self.gpu = tl, start, raw, scale, gpu
        self.step = max(1, int(step))
        self.threads = threads                     # 解碼器執行緒數（None＝FFmpeg 自己決定；自動調校會比 1）
        # count = frames delivered (every `step`-th source frame)
        self.count = count if count is not None else -(-(tl.total_frames - max(0, start)) // self.step)
        self.w, self.h = scale or (tl.width, tl.height)
        self.size = self.w * self.h * 3 // 2
        self.q: queue.Queue = queue.Queue(maxsize=qsize)
        # 畫面緩衝輪流用（不用每張都配 12 MB 新記憶體再清成 0）：佇列裡最多 qsize 張＋拿走在用的＋正在讀的
        self._ring = [bytearray(self.size) for _ in range(qsize + 3)] if ring and FAST_PIPE and self.raw else None
        self._ri = 0
        self.n_reads = 0
        self.n_frames = 0
        self.stop_flag = False
        self.proc: subprocess.Popen | None = None
        self.error: str | None = None
        self.delivered = 0

    def _cmd(self, path, local_frame, frames):
        cmd = [ff.FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin"]
        on_gpu = self.gpu and (self.scale or self.step > 1)       # keep frames on the GPU until selected
        if self.gpu:
            cmd += ["-hwaccel", "cuda"]
            if on_gpu:
                cmd += ["-hwaccel_output_format", "cuda"]
        if local_frame > 0:
            cmd += ["-ss", f"{local_frame / self.tl.fps:.6f}"]
        if getattr(self, "threads", None):
            cmd += ["-threads", str(int(self.threads))]
        cmd += ["-i", path, "-map", "0:v:0", "-frames:v", str(frames)]
        vf = []
        if self.step > 1:
            vf.append(f"select=not(mod(n\\,{self.step}))")
        if self.scale:
            vf.append(f"scale_cuda={self.w}:{self.h}:format=nv12" if self.gpu else f"scale={self.w}:{self.h}")
        if on_gpu:
            vf.append("hwdownload,format=nv12")
        if vf:
            cmd += ["-vf", ",".join(vf)]
        if self.step > 1:
            cmd += ["-fps_mode", "passthrough"]
        if FAST_PIPE:
            # 一張畫面一次寫進管線（不是每 32 KB 寫一次）：Python 這邊讀一張只要醒來幾次，
            # 不用為了一張 4K 畫面搶幾百次 GIL（讀原檔的執行緒和拼接、畫面搶同一把鎖）
            cmd += ["-avioflags", "direct"]
        cmd += ["-f", "rawvideo", "-pix_fmt", "nv12" if self.raw else "yuv420p", "-"]
        return cmd

    def _emit(self, buf):
        if self.raw:
            item = buf
        else:
            a = np.frombuffer(buf, np.uint8)
            w, h = self.w, self.h
            item = (a[:w * h].reshape(h, w), a[w * h:w * h * 5 // 4].reshape(h // 2, w // 2),
                    a[w * h * 5 // 4:].reshape(h // 2, w // 2))
        while not self.stop_flag:
            try:
                self.q.put(item, timeout=0.5)
                self.delivered += 1
                return True
            except queue.Full:
                continue
        return False

    def run(self):
        st = self.step
        try:
            remaining = self.count
            frame = self.start_frame
            pad = 0
            if frame < 0:                      # back-lens offset before the start: repeat the first frame
                pad = -(-(-frame) // st)
                frame += pad * st
            first = None
            while remaining > 0 and not self.stop_flag and frame < self.tl.total_frames:
                ci, local = self.tl.locate(frame)
                avail = self.tl.frames[ci] - local
                take = min(remaining, -(-avail // st))           # selected frames in this chapter
                self.proc = popen_bigpipe(self._cmd(self.tl.files[ci], local, take), ff.NO_WINDOW)
                got_chapter = 0
                while got_chapter < take and not self.stop_flag:
                    if self._ring is not None:
                        buf = self._ring[self._ri % len(self._ring)]
                        self._ri += 1
                    else:
                        buf = bytearray(self.size)
                    view, got = memoryview(buf), 0
                    peek = getattr(self.proc, "_peek", 0)
                    if peek == 0:
                        peek = _peeker(self.proc)
                        try:
                            self.proc._peek = peek
                        except Exception:
                            pass
                    while got < self.size:
                        if peek is not None:
                            # 等管線裡有一整張再讀（Windows CI 實測：每張醒來 3～4 次，原本 300 次），
                            # 讀的執行緒不用一直搶 Python 的鎖；ffmpeg 結束了就照有多少讀多少
                            av = peek()
                            if av < self.size - got and self.proc.poll() is None and not self.stop_flag:
                                time.sleep(0.002)
                                continue
                        n = self.proc.stdout.readinto(view[got:])
                        if not n:
                            break
                        got += n
                        self.n_reads += 1
                    self.n_frames += 1
                    if got < self.size:
                        break
                    if first is None:
                        first = buf
                        for _ in range(pad):
                            if not self._emit(bytearray(buf)):
                                break
                            remaining -= 1
                    if remaining <= 0 or not self._emit(buf):
                        break
                    got_chapter += 1
                    remaining -= 1
                err = b""
                try:
                    self.proc.stdout.close()
                    err = self.proc.stderr.read()
                except Exception:
                    pass
                rc = self.proc.wait()
                if self.stop_flag:
                    break
                if got_chapter == 0 and take > 0:
                    if rc != 0 and self.gpu:
                        self.gpu = False                 # e.g. a codec NVDEC cannot do: retry on the CPU
                        continue
                    self.error = err.decode(errors="replace").strip()[-600:] or "解碼器沒有輸出影格"
                    break
                if got_chapter < take:
                    # chapter shorter than its header says: continue at the next selected frame
                    # at or after the next chapter's start (keeps the step phase)
                    nxt = self.tl.starts[ci] + self.tl.frames[ci]
                    frame += -(-(nxt - frame) // st) * st
                else:
                    frame += take * st
        except Exception as e:
            self.error = str(e)
        finally:
            self.q.put(None)

    def close(self):
        self.stop_flag = True
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.kill()
        except Exception:
            pass
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass


def read_frame(tl: Timeline, frame: int, raw=False, scale=None, gpu=True):
    """One frame at a global frame index (fast, seeks inside the right chapter)."""
    r = FrameReader(tl, frame, 1, raw=raw, scale=scale, gpu=gpu, qsize=2)
    r.start()
    item = r.q.get(timeout=60)
    r.close()
    if item is None:
        raise RuntimeError("無法解碼影格：" + (r.error or ""))
    return item


@lru_cache(maxsize=64)
def wav_layout(path: str) -> tuple[int, str, int, int, int] | None:
    """(data offset, raw format, rate, channels, data bytes) of a PCM WAV.

    Fusion WAVs carry a wrong byte rate in the header (128000 instead of
    768000 for 4 x 32-bit x 48 kHz), so FFmpeg's -ss lands at 1/6 of the
    wanted time. We seek by byte offset into the raw PCM instead."""
    try:
        with open(path, "rb") as f:
            head = f.read(12)
            if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
                return None
            fmt = None
            while True:
                h = f.read(8)
                if len(h) < 8:
                    return None
                cid, n = struct.unpack("<4sI", h)
                if cid == b"fmt ":
                    fmt = f.read(n)
                    if n & 1:
                        f.read(1)
                elif cid == b"data":
                    if not fmt:
                        return None
                    tag, ch, rate = struct.unpack("<HHI", fmt[:8])
                    bits = struct.unpack("<H", fmt[14:16])[0]
                    if tag == 0xFFFE and len(fmt) >= 26:   # WAVE_FORMAT_EXTENSIBLE
                        tag = struct.unpack("<H", fmt[24:26])[0]
                    raw = {(1, 16): "s16le", (1, 24): "s24le", (1, 32): "s32le",
                           (3, 32): "f32le", (3, 64): "f64le"}.get((tag, bits))
                    if not raw:
                        return None
                    size = min(n, os.path.getsize(path) - f.tell())
                    return f.tell(), raw, rate, ch, size
                else:
                    f.seek(n + (n & 1), 1)
    except (OSError, struct.error):
        return None


# Measured on real footage: the WAV runs 1270 samples behind the camera's own
# AAC track (same in every chapter and clip), so skip that much for A/V sync.
WAV_LAG_S = 1270 / 48000


def _audio_input(path: str, ss: float, t: float) -> list[str]:
    lay = wav_layout(path) if path.lower().endswith(".wav") else None
    if not lay:
        return ["-ss", f"{ss:.6f}", "-t", f"{t:.6f}", "-i", path]
    off, raw, rate, ch, _ = lay
    block = ch * int(raw[1:3]) // 8
    ss += WAV_LAG_S
    return ["-f", raw, "-ar", str(rate), "-ac", str(ch),
            "-skip_initial_bytes", str(off + int(round(ss * rate)) * block),
            "-t", f"{t:.6f}", "-i", path]


def build_audio(tl: Timeline, start_frame: int, count: int, out_path: str,
                wav_files: list[str] | None = None) -> str | None:
    """Cut the audio of [start, start+count) frames across chapters into one file."""
    if not tl.audio and not wav_files:
        return None
    a = start_frame / tl.fps
    b = (start_frame + count) / tl.fps
    inputs, lens, t0 = [], [], 0.0
    srcs = wav_files or tl.files
    for i, path in enumerate(srcs):
        d = tl.durations[i] if i < len(tl.durations) else probe(path)["duration"]
        s, e = max(a, t0), min(b, t0 + d)
        if e > s:
            inputs += _audio_input(path, s - t0, e - s)
            lens.append(e - s)
        t0 += d
    n = len(lens)
    if n == 0:
        return None
    if wav_files:
        # a chapter WAV can end a few ms before its video chapter: pad each piece
        # to its exact length so the next chapter stays in sync
        filt = "".join(f"[{i}:a:0]apad=whole_dur={L:.6f}[p{i}];" for i, L in enumerate(lens))
        filt += "".join(f"[p{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]"
    else:
        filt = "".join(f"[{i}:a:0]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]"
    codec = ["-c:a", "pcm_s24le"] if wav_files else ["-c:a", "aac", "-b:a", "320k"]
    cmd = [ff.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin", *inputs,
           "-filter_complex", filt, "-map", "[a]", *codec, out_path]
    import gentle
    r = gentle.run(cmd, [x for x in inputs if os.path.isabs(str(x))] + [out_path])      # 🐢 聲音要從整支素材讀出來
    if r.returncode:
        raise RuntimeError("聲音處理失敗：" + r.stderr.decode(errors="replace")[-400:])
    return out_path


def peak_db(path: str) -> float:
    """Max volume of the first audio stream in dB (-inf / -200 when silent or unreadable)."""
    cmd = [ff.FFMPEG, "-hide_banner", "-nostdin", "-i", path, "-map", "0:a:0", "-af", "volumedetect", "-f", "null", "-"]
    r = ff.run(cmd)
    for line in r.stderr.decode(errors="replace").splitlines():
        if "max_volume:" in line:
            try:
                return float(line.split("max_volume:")[1].split("dB")[0])
            except ValueError:
                return -200.0
    return -200.0


SILENT_DB = -60.0


def build_stereo_audio(tf: Timeline, tb: Timeline, start_frame: int, count: int, out_path: str,
                       wav_files: list[str] | None = None) -> tuple[str | None, str]:
    """Stereo AAC for the output. Tries the front MP4, the back MP4, then the 4-channel WAVs
    (mixed down), and keeps the first source that is not silent. Returns (path, description)."""
    tried = []
    for label, tl in (("前鏡頭", tf), ("後鏡頭", tb)):
        if not tl.audio:
            tried.append(f"{label}沒有聲軌")
            continue
        try:
            if build_audio(tl, start_frame, count, out_path):
                pk = peak_db(out_path)
                if pk > SILENT_DB:
                    return out_path, f"立體聲（{label}，最大 {pk:.0f} dB）"
                tried.append(f"{label}是靜音（{pk:.0f} dB）")
        except RuntimeError as e:
            tried.append(f"{label}失敗：{e}")
    if wav_files:
        pcm = out_path + ".pcm.wav"
        try:
            if build_audio(tf, start_frame, count, pcm, wav_files):
                mix = "+".join(f"0.25*c{i}" for i in range(4))
                cmd = [ff.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin", "-i", pcm,
                       "-af", f"pan=stereo|c0={mix}|c1={mix},loudnorm=I=-18:TP=-1.5", "-ar", "48000",
                       "-c:a", "aac", "-b:a", "320k", "-f", "mp4", out_path]
                r = ff.run(cmd)
                if not r.returncode:
                    pk = peak_db(out_path)
                    if pk > SILENT_DB:
                        return out_path, f"立體聲（360 WAV 混音，最大 {pk:.0f} dB）"
                    tried.append(f"WAV 是靜音（{pk:.0f} dB）")
                else:
                    tried.append("WAV 混音失敗")
        except RuntimeError as e:
            tried.append(f"WAV 失敗：{e}")
        finally:
            try:
                os.remove(pcm)
            except OSError:
                pass
    try:
        os.remove(out_path)
    except OSError:
        pass
    return None, "⚠ 無聲音：" + "；".join(tried or ["找不到聲音來源"])


# ---------------------------------------------------------------- 360 spatial audio
# The Fusion back card writes one 4-channel WAV per chapter (pcm_s32le, 48 kHz).
# Measured on real footage (V1.1.0): it is NOT ambiX B-format. The four channels
# are in phase and highly coherent below 1 kHz with near-equal levels (closely
# spaced capsules), and the third channel often runs 6-20 dB above the first,
# which no B-format component can do relative to W (|Y|,|Z|,|X| <= W).
# So the WAV holds raw capsule signals; GoPro does not document their
# placement. We level-match the capsules and apply the standard tetrahedral
# A->B matrix assuming the order FLU, FRD, BLD, BRU. The output is physically
# valid first-order ambiX (ACN W,Y,Z,X, SN3D), but the directions are an
# assumption: the feature is marked experimental in the UI.
_SQ3 = 3 ** 0.5 / 4
TETRA_TO_AMBIX = (            # rows W, Y, Z, X; columns capsule FLU, FRD, BLD, BRU
    (0.25, 0.25, 0.25, 0.25),
    (_SQ3, -_SQ3, _SQ3, -_SQ3),
    (_SQ3, -_SQ3, -_SQ3, _SQ3),
    (_SQ3, _SQ3, -_SQ3, -_SQ3),
)


def channel_rms_db(path: str) -> list[float]:
    cmd = [ff.FFMPEG, "-hide_banner", "-nostdin", "-i", path, "-map", "0:a:0",
           "-af", "astats=measure_perchannel=RMS_level:measure_overall=none", "-f", "null", "-"]
    r = ff.run(cmd)
    out = []
    for line in r.stderr.decode(errors="replace").splitlines():
        if "RMS level dB:" in line:
            v = line.rsplit(":", 1)[1].strip()
            try:
                out.append(float(v))
            except ValueError:   # "-inf" on a silent channel
                out.append(float("-inf"))
    return out


def build_spatial_audio(tl: Timeline, start_frame: int, count: int, out_path: str,
                        wav_files: list[str]) -> str | None:
    """Fusion WAVs of [start, start+count) -> 4-channel ambiX AAC (out_path, .m4a)."""
    pcm = out_path + ".pcm.wav"
    try:
        if not build_audio(tl, start_frame, count, pcm, wav_files):
            return None
        levels = channel_rms_db(pcm)
        if len(levels) != 4:
            raise RuntimeError("WAV 不是 4 聲道")
        live = sorted(v for v in levels if v > -120)
        ref = (live[len(live) // 2] if live else 0.0)
        gains = [10 ** (max(-24.0, min(24.0, ref - v)) / 20) if v > -120 else 1.0 for v in levels]
        rows = ["".join(f"{'-' if m < 0 else '+'}{abs(m) * g:.6f}*c{i}"
                        for i, (m, g) in enumerate(zip(row, gains))).lstrip("+")
                for row in TETRA_TO_AMBIX]
        pan = "pan=4.0|" + "|".join(f"c{k}={expr}" for k, expr in enumerate(rows))
        cmd = [ff.FFMPEG, "-hide_banner", "-loglevel", "error", "-y", "-nostdin", "-i", pcm,
               "-af", pan, "-c:a", "aac", "-b:a", "512k", "-f", "mp4", out_path]
        r = ff.run(cmd)
        if r.returncode:
            raise RuntimeError("空間音訊處理失敗：" + r.stderr.decode(errors="replace")[-400:])
        return out_path
    finally:
        try:
            os.remove(pcm)
        except OSError:
            pass


_ASC = {"done": False}


def check_conversion(reader) -> None:
    """🔎 一次（每次開程式）：用跟轉檔一樣的解碼指令解 3 張，看 FFmpeg 有沒有偷偷在 CPU 上多做格式轉換（auto_scale），寫進 LOG."""
    if _ASC["done"]:
        return
    _ASC["done"] = True

    def go():
        try:
            import core
            cmd = reader._cmd(reader.tl.files[0], 0, 3)
            i = cmd.index("-loglevel")
            cmd[i + 1] = "debug"
            out = cmd.index("-f", len(cmd) - 6)
            cmd[out + 1] = "null"                    # 一樣要 nv12（-pix_fmt 留著），只是不寫出來
            r = subprocess.run(cmd, capture_output=True, timeout=60, creationflags=ff.NO_WINDOW)
            err = r.stderr.decode(errors="replace")
            conv = [ln.strip()[-160:] for ln in err.splitlines() if "auto_scale" in ln and "->" in ln]
            src = next((ln.strip()[-160:] for ln in err.splitlines() if "Stream #0:0" in ln and "Video" in ln), "")
            core.log("🔎 解碼格式檢查：" + (f"有多做一次 CPU 轉換 {conv[0]}" if conv else "沒有多做轉換 ✓")
                     + (f"｜來源 {src}" if src else ""), "job_log.txt")
        except Exception as e:
            try:
                import core
                core.log(f"🔎 解碼格式檢查失敗：{e}", "job_log.txt")
            except Exception:
                pass
    threading.Thread(target=go, daemon=True, name="fs-convcheck").start()
