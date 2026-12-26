r"""Paths, version, settings and logging shared by every module.

Layout (fixed folders, so updates never move data):
  <ROOT>\FusionStitch.exe   launcher (Python + PySide6 + libraries, rarely rebuilt)
  <ROOT>\app\*.py           program code (replaced by update packages, hot-reloadable)
  <ROOT>\UPDATE\*.zip       drop update packages here; applied on next launch
  <ROOT>\Package\           settings, calibration, queue (persistent)
  <ROOT>\LOG\               human-readable logs
  <ROOT>\app_backup\        automatic backup of app\ before every update
  <ROOT>\tools\ffmpeg\      ffmpeg.exe / ffprobe.exe
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

APP_NAME = "FusionStitch"
APP_VERSION = "2.96.0"
LAUNCHER_API = 1          # bump when an update needs a newer launcher (FusionStitch.exe)

APP_DIR = Path(__file__).resolve().parent
ROOT = APP_DIR.parent
# FUSIONSTITCH_PACKAGE=<folder> runs with separate settings/queue (used by the developer tests so a
# test window never picks up the real conversion queue)
PACKAGE_DIR = Path(os.environ["FUSIONSTITCH_PACKAGE"]) if os.environ.get("FUSIONSTITCH_PACKAGE") else ROOT / "Package"
LOG_DIR = ROOT / "LOG"
UPDATE_DIR = ROOT / "UPDATE"
BACKUP_DIR = ROOT / "app_backup"
for _d in (PACKAGE_DIR, LOG_DIR, UPDATE_DIR):
    _d.mkdir(parents=True, exist_ok=True)

SETTINGS_FILE = PACKAGE_DIR / "settings.json"
QUEUE_FILE = PACKAGE_DIR / "queue.json"

DEFAULTS = {
    "ui_guard": True, "ui_first": True, "gpu_low": True, "eco_when_active": True, "auto_restart_min": 5,      # 🖱 主程式優先（2026-12-06）
    "last_folder": "",
    "out_folder_mode": "beside",          # beside = <素材資料夾>\stitched ; custom = out_folder
    "out_folder": "",
    "name_pattern": "{date}_{time}_GP{num}_{preset}",
    "preset": "youtube",
    "projection": "equirect",
    "planet": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0, "fov": 270.0},
    "planet_size": "2160x2160",
    "flat": {"yaw": 0.0, "pitch": 0.0, "roll": 0.0, "fov": 90.0},
    "flat_size": "1920x1080",
    "engine": "auto",
    "segment_seconds": 30,
    "spatial_audio": False,               # 360 全景＋WAV：輸出 4 聲道 ambiX＋SA3D
    "parallel_segments": 2,               # 一支影片同時轉幾段（GPU 轉檔）
    "parallel_jobs": 2,                   # 同時處理幾支影片（準備／收尾和另一支的 GPU 轉檔錯開）
    "gpu_jobs": 1,                        # 同時用 GPU 轉檔的影片數
    "cache2_max_gb": 50,                  # 中繼 SSD 2（備援）最多先存多少素材
    "cloud_on": True,                     # ☁ 自動檢查雲端更新（只提示）
    "cloud_kbps": 0,                      # ☁ 下載更新的速度上限（KB/s）；0＝不限速
    "pace_mode": "full",                  # 轉檔速度：full 全速 / manual 固定降速 / smart 智慧降速
    "pace_pct": 60,                       # 降速時的比例（%）
    "pace_idle_min": 3,                   # 智慧降速：幾分鐘沒碰鍵盤滑鼠就回到全速
    "default_view": "back",               # 預設正面：back＝後鏡頭朝前（相機反裝）、front＝前鏡頭
    "auto_align": True,                   # 轉檔前自動對齊（鏡頭還是出廠值的素材）
    "color_mode": "gopro",                # gopro＝原廠色彩（LUT，內建一張 Fusion 的）、auto＝自動調色＋白平衡
    "gopro_lut_strength": 1.0,
    "gopro_denoise": 0.3,                 # 原廠色彩 also smooths like Fusion Studio (0 = off)
    "gopro_sharpen": 0.7,                 # 原廠色彩 also sharpens like Fusion Studio (0 = off)
    "gopro_wb": 0.8,                      # 原廠白平衡: strength of the white balance drift correction (0 = off)
    "gopro_lens_exposure": True,          # 原廠鏡頭曝光: brightness of each lens from its recorded exposure
    "gopro_exposure": True,               # 原廠亮度: brighter daylight scenes like Fusion Studio (ISO / shutter)
    "preview_quality": "half",             # half | full
    "preview_audio": True,
    "perf_float_start": False,      # 效能浮窗 shown at start (off unless the user turns it on)
    "perf_float_opacity": 0.92,
    "perf_float_pos": None,
    "minimize_to_tray": True,
    "after_queue": "none",                 # none | sleep | shutdown
    "calibration": {},
    "custom_presets": {},
    "window_geometry": None,
    "nav_row": 0,
}

_lock = threading.RLock()
_cache: dict | None = None


def settings() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            try:
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            _cache = {**json.loads(json.dumps(DEFAULTS)), **data}
        return _cache


BUILTIN_LUT = APP_DIR / "gopro_fusion.cube"     # learned from GoPro Fusion Studio's renders (V2.8.0)


def gopro_lut_path() -> str:
    """原廠色彩 LUT: the one computed on this computer (設定 → 計算原廠色彩), else the built-in one."""
    own = str(cfg("gopro_lut") or "")
    if own and os.path.exists(own):
        return own
    return str(BUILTIN_LUT) if BUILTIN_LUT.exists() else ""


def cfg(key, default=None):
    return settings().get(key, DEFAULTS.get(key, default))


def set_cfg(key, value, save=True):
    with _lock:
        settings()[key] = value
    if save:
        save_settings()


_SAVE_SET = threading.Lock()


_SETPEND = {"t": None}


def save_settings():
    """先在鎖裡拍一份，寫檔在鎖外面：別的執行緒（含畫面）讀設定不用等硬碟.
    🖱 畫面執行緒叫的：0.3 秒後交給背景寫（連續改好幾個設定只寫一次；防毒鎖住檔案重試時主程式不等）."""
    if threading.current_thread() is threading.main_thread():
        with _SETPEND_L:
            if _SETPEND["t"] is None:
                t = threading.Timer(0.3, settings_flush)
                t.daemon = True
                t.name = "settings-save"
                _SETPEND["t"] = t
                t.start()
                if not _SETPEND.get("atexit"):
                    import atexit
                    atexit.register(settings_flush)
                    _SETPEND["atexit"] = True
        return
    _save_settings_now()


_SETPEND_L = threading.Lock()


def settings_flush():
    """有排著沒寫的設定就馬上寫（背景計時到、結束、重開前）."""
    with _SETPEND_L:
        t, _SETPEND["t"] = _SETPEND["t"], None
    if t is not None:
        t.cancel()
        _save_settings_now()


def _save_settings_now():
    with _lock:
        txt = json.dumps(settings(), ensure_ascii=False, indent=1)
    with _SAVE_SET:
        tmp = SETTINGS_FILE.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(txt, encoding="utf-8")
        for i in range(10):
            try:
                os.replace(tmp, SETTINGS_FILE)
                return
            except PermissionError:          # Windows：防毒／備份正在讀
                time.sleep(0.05 * (i + 1))
        try:
            tmp.unlink()
        except OSError:
            pass


_LOGN = {"n": 0}
LOG_MAX = 40 << 20                 # 一個紀錄檔超過 40 MB：改名成 .old（只留一份舊的），重新開始


_LOGQ: list = []
_LOGL = threading.Lock()
_LOGT = {"th": None}


_LOGE = threading.Event()


def _log_writer():
    while True:                                  # 有東西才醒（以前每 0.2 秒醒一次）；醒來等 0.2 秒湊一批再寫
        _LOGE.wait()
        _LOGE.clear()
        time.sleep(0.2)
        log_flush()


def log_flush():
    """把畫面執行緒排著的紀錄寫進檔案（結束、重開前也叫一次）."""
    with _LOGL:
        items, _LOGQ[:] = list(_LOGQ), []
    for file, line in items:
        _log_write(file, line)


def log(msg: str, file: str = "app_log.txt"):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n"
    if threading.current_thread() is threading.main_thread():
        # 🖱 畫面執行緒不寫硬碟：排給背景那條寫（硬碟睡著、防毒在掃 LOG 時，主程式不跟著等）
        with _LOGL:
            _LOGQ.append((file, line))
            _LOGE.set()
            if _LOGT["th"] is None:
                _LOGT["th"] = threading.Thread(target=_log_writer, daemon=True, name="log-writer")
                _LOGT["th"].start()
                import atexit
                atexit.register(log_flush)
    else:
        _log_write(file, line)
    if sys.stdout and not getattr(sys, "frozen", False):
        try:
            sys.stdout.write(line)
        except Exception:
            pass


def _log_write(file: str, line: str):
    try:
        p = LOG_DIR / file
        _LOGN["n"] += 1
        if _LOGN["n"] % 500 == 1:
            try:
                if p.stat().st_size > LOG_MAX:
                    os.replace(p, p.with_suffix(p.suffix + ".old"))
            except OSError:
                pass
        with open(p, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def version_tuple(v) -> tuple:
    import re
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))) or (0,)


def fmt_dur(s) -> str:
    if s is None:
        return "—"
    s = max(0, int(s))
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60}:{s % 60:02d}"


def fmt_bytes(n) -> str:
    n = float(n or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}" if u != "B" else f"{int(n)} B"
        n /= 1024


def fsync_path(path) -> None:
    """Make sure a file's data is on the disk (a power cut right after must not leave it empty)."""
    try:
        fd = os.open(str(path), os.O_RDWR | getattr(os, "O_BINARY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def write_text_safe(path, text: str) -> None:
    """Write a small state file so that after a power cut it is either the old or the new one."""
    from pathlib import Path as _P
    p = _P(path)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def place_file(src: str, dest: str, log_file: str = "job_log.txt") -> str:
    """Move src to dest (overwriting like before). When dest is locked (open in a player,
    being backed up...) the file is saved under a free name instead: name_2.mp4, name_3.mp4...
    Returns the path actually used. Works across drives."""
    from pathlib import Path as _P
    d = _P(dest)
    d.parent.mkdir(parents=True, exist_ok=True)
    cands = [d] + [d.with_name(f"{d.stem}_{k}{d.suffix}") for k in range(2, 100)]
    last_err = None
    for c in cands:
        if c != d and c.exists():
            continue
        try:
            os.replace(src, c)
        except PermissionError as e:              # target open somewhere: try the next name
            last_err = e
            continue
        except OSError:                           # another drive: copy then swap in
            tmp = c.with_name(c.name + ".moving")
            import gentle
            with bg_io():                         # 💾 跨磁碟搬成品：硬碟 I/O 排在你在用的程式後面；🐢 慢慢搬
                a_, p_ = gentle._act_now()
                gentle.copy_file(src, str(tmp), a_ if a_ == "stitch" else "xfer", p_)
            fsync_path(tmp)
            if os.path.getsize(tmp) != os.path.getsize(src):      # never delete the original of a bad copy
                os.remove(tmp)
                raise OSError(f"複製不完整：{src}")
            try:
                os.replace(tmp, c)
            except PermissionError as e:
                os.remove(tmp)
                last_err = e
                continue
            os.remove(src)
        if c != d:
            log(f"{d.name} 正在被使用（例如播放器開著），改存成 {c.name}", log_file)
        return str(c)
    raise last_err or OSError(f"無法寫入 {dest}")



def low_thread_priority() -> None:
    """轉檔用的執行緒優先權調低一級（Windows）：CPU 滿的時候作業系統先讓主程式畫面、滑鼠鍵盤，
    主程式不會卡到按不動；沒人搶的時候轉檔速度一樣."""
    if sys.platform != "win32" or cfg("ui_first") is False:
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), -1)        # THREAD_PRIORITY_BELOW_NORMAL
    except Exception:
        pass


def ui_thread_priority() -> None:
    """畫面執行緒（呼叫的那條）優先權調高一級（Windows）：CPU 滿的時候畫面先拿到 CPU."""
    if sys.platform != "win32" or cfg("ui_first") is False:
        return
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), 1)         # THREAD_PRIORITY_ABOVE_NORMAL
    except Exception:
        pass


import contextlib as _ctx


@_ctx.contextmanager
def bg_io():
    """這段時間這條執行緒用「背景模式」（Windows：硬碟 I/O、記憶體優先權調低）：搬大檔時不搶你在用的硬碟.
    設定 ui_first=False 就不用."""
    on = False
    if sys.platform == "win32" and cfg("ui_first") is not False:
        try:
            import ctypes
            k = ctypes.windll.kernel32
            on = bool(k.SetThreadPriority(k.GetCurrentThread(), 0x00010000))      # THREAD_MODE_BACKGROUND_BEGIN
        except Exception:
            on = False
    try:
        yield
    finally:
        if on:
            try:
                import ctypes
                k = ctypes.windll.kernel32
                k.SetThreadPriority(k.GetCurrentThread(), 0x00020000)             # THREAD_MODE_BACKGROUND_END
            except Exception:
                pass


_KIDS = {"t": 0.0, "v": [], "lock": threading.Lock()}


def children(max_age: float = 2.0) -> list:
    """這個程式開的子程式（psutil.Process，含孫子）：幾個地方每秒都要問，Windows 上每問一次要列出整台電腦的程式
    （握著 Python 鎖十幾毫秒，主程式會頓一下）→ 大家共用 max_age 秒內的同一份."""
    now = time.time()
    with _KIDS["lock"]:
        if now - _KIDS["t"] < max_age:
            return list(_KIDS["v"])
        try:
            import psutil
            v = psutil.Process().children(recursive=True)
        except Exception:
            v = []
        _KIDS.update(t=time.time(), v=v)
        return list(v)
