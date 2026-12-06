"""CI：電腦版主視窗真的建得起來、每一頁都打得開（不能開就不發）。在雲端 Windows 跑，不碰使用者電腦."""
import faulthandler
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

faulthandler.enable()                           # 程式直接掛掉（C 層）時也印出每條執行緒在哪


def _exit_trace(kind):
    def w(*a, **k):
        try:
            sys.__stdout__.write(f"\nEXITCALL {kind}{a}\n" + "".join(traceback.format_stack()) + "\n")
            sys.__stdout__.flush()
            faulthandler.dump_traceback(all_threads=True)
        except Exception:
            pass
        return _orig_exit[kind](*a, **k)
    return w


_orig_exit = {"os._exit": os._exit, "sys.exit": sys.exit}
os._exit = _exit_trace("os._exit")
sys.exit = _exit_trace("sys.exit")
import atexit  # noqa: E402
atexit.register(lambda: (sys.__stdout__.write("\nATEXIT（程式正常結束流程）\n"), sys.__stdout__.flush(),
                         faulthandler.dump_traceback(all_threads=True)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from PySide6.QtCore import qInstallMessageHandler  # noqa: E402


def _qt_msg(mode, ctx, msg):                   # Qt 自己的訊息（含當掉前的 qFatal）馬上印出來，不被緩衝吃掉
    try:
        sys.__stdout__.write(f"QTMSG {int(mode)} {msg}\n")
        sys.__stdout__.flush()
    except Exception:
        pass


qInstallMessageHandler(_qt_msg)
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
app = QApplication(sys.argv)
errors = []
_hook = sys.excepthook


def _exc(t, v, tb):                     # Qt 事件裡的例外（計時器、訊號）也要算
    errors.append("".join(traceback.format_exception(t, v, tb)))
    _hook(t, v, tb)


sys.excepthook = _exc


def pump(sec):
    t = time.time()
    while time.time() - t < sec:
        app.processEvents()
        time.sleep(0.02)


# 🖱 畫面執行緒碰了哪些硬碟／子程式（只列出來，不擋發布）：主程式不准卡，這些都應該在背景
import collections  # noqa: E402
import subprocess as _sp  # noqa: E402
import threading as _th  # noqa: E402
_MAINIO = collections.Counter()
_IN = [False]


def _spy(mod, name):
    orig = getattr(mod, name)

    def w(*a, **k):
        if _th.current_thread() is _th.main_thread() and not _IN[0]:
            _IN[0] = True
            try:
                f = sys._getframe(1)              # 自己走堆疊，不用 traceback（它會讀原始檔又呼叫 os.stat → 無限遞迴）
                hit = None
                while f is not None:
                    fn = f.f_code.co_filename
                    if "importlib" in fn or fn.startswith("<frozen") or "linecache" in fn:
                        hit = None                # import 模組本身（開程式一次）不算
                        break
                    if hit is None and (os.sep + "app" + os.sep in fn or "/app/" in fn) and f.f_code.co_name != "<module>" \
                            and not fn.endswith(("fscache.py", "bgwork.py", "ffm.py", "media.py")):
                        hit = f"{name} ← {os.path.basename(fn)}:{f.f_lineno} {f.f_code.co_name}"
                    f = f.f_back
                if hit:
                    _MAINIO[hit] += 1
                    time.sleep(0.03)              # 假裝是網路磁碟：每問一次 30 ms（主程式在這裡等，就會頓）
            finally:
                _IN[0] = False
        return orig(*a, **k)
    setattr(mod, name, w)


# 假的素材資料夾（20 支 GoPro Fusion 檔名）和成品資料夾（30 個 mp4），讓頁面真的去讀「網路磁碟」
_FAKE = Path(tempfile.mkdtemp(prefix="fs_fake_")) / "20261206"
(_FAKE / "100GFRNT").mkdir(parents=True)
(_FAKE / "100GBACK").mkdir(parents=True)
for _i in range(200):
    (_FAKE / "100GFRNT" / f"GPFR{1000 + _i:04d}.MP4").write_bytes(b"\0" * 64)
    (_FAKE / "100GBACK" / f"GPBK{1000 + _i:04d}.MP4").write_bytes(b"\0" * 64)
(_FAKE / "stitched").mkdir()
for _i in range(30):
    (_FAKE / "stitched" / f"20261206_1200{_i:02d}_GP{1000 + _i:04d}_youtube.mp4").write_bytes(b"\0" * 2048)
import core as _core0  # noqa: E402
_core0.set_cfg("last_folder", str(_FAKE))
_SLOW = [False]
import builtins as _bi  # noqa: E402
import io as _io  # noqa: E402
_SPIES = [(os, "stat"), (os, "listdir"), (os, "scandir"), (_sp, "Popen"), (_sp, "run")]
if not os.environ.get("FS_NOSPY_OPEN"):        # （FS_NOSPY_OPEN=1：不攔 open，用來比對偶發掛掉跟這個有沒有關係）
    _SPIES += [(_bi, "open"), (_io, "open")]
for _m, _n in _SPIES:
    _spy(_m, _n)
try:
    import app as A
    _t_st = time.perf_counter()
    _io0 = sum(_MAINIO.values())
    win = A.MainWindow()
    print(f"STARTUP 建主視窗 {(time.perf_counter() - _t_st) * 1000:.0f} ms（其中碰硬碟 {sum(_MAINIO.values()) - _io0} 次 × 30 ms 假網路）", flush=True)
    app._fs_window = win
    win.resize(1400, 900)
    win.show()
    pump(2)
    import freezewatch as _fw0
    for page in list(getattr(win, "nav_items", {}).keys()) + [0]:
        win.go(page)
        pump(0.8)
        print("page ok", page, f"（主程式最慢 {_fw0.ui_lag(1.0):.0f} ms）", flush=True)
except Exception:
    errors.append(traceback.format_exc())
# 手機網頁的資料（在背景執行緒問，跟手機一樣）
import threading  # noqa: E402
import webpc  # noqa: E402
for name, fn in (("settings", webpc.settings), ("perf_data", webpc.perf_data), ("outputs", lambda: webpc.outputs("")),
                 ("logx_list", webpc.logx_list), ("changelog", webpc.changelog_full)):
    res = {}

    def run(fn=fn, res=res):
        try:
            res["v"] = fn()
        except Exception:
            res["e"] = traceback.format_exc()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    t0 = time.time()
    while th.is_alive() and time.time() - t0 < 40:
        pump(0.05)
    if "e" in res:
        errors.append(f"webpc.{name}:\n{res['e']}")
    else:
        print("api ok", name, "（逾時）" if th.is_alive() else "", flush=True)
try:                                           # 佇列頁：300 支（完成／暫停），再一支一支加 80 支，量每次重畫要多久
    import jobs as _jobs
    _q = A.job_queue()
    _c0 = {"id": "V1000", "num": "1000", "kind": "video", "front": [str(_FAKE / "100GFRNT" / "GPFR1000.MP4")],
           "back": [str(_FAKE / "100GBACK" / "GPBK1000.MP4")], "complete": True, "folder": str(_FAKE)}
    with _q.lock:
        for _i in range(300):
            _j = _jobs.Job(900000 + _i, dict(_c0), {"output": str(_FAKE / "stitched" / f"x{_i}.mp4")},
                           "done" if _i % 2 else "paused")
            _q.jobs.append(_j)
    win.go(A.PAGE_QUEUE)
    pump(0.5)
    _t = time.perf_counter(); win.queue_page.refresh(); _t1 = (time.perf_counter() - _t) * 1000
    _ts = []
    for _i in range(80):
        with _q.lock:
            _q.jobs.append(_jobs.Job(990000 + _i, dict(_c0), {"output": str(_FAKE / "stitched" / f"y{_i}.mp4")}, "paused"))
        _t = time.perf_counter(); win.queue_page.refresh(); _ts.append((time.perf_counter() - _t) * 1000)
    _ts.sort()
    print(f"QUEUEPAGE 380 列：重畫一次 {_t1:.0f} ms；每加一支後重畫 中位 {_ts[len(_ts) // 2]:.0f} ms、最慢 {_ts[-1]:.0f} ms", flush=True)
    try:                                       # 📸 截一張佇列頁（雲端打包的 Artifacts 下載得到，看畫面有沒有怪）
        os.makedirs(ROOT / "shots", exist_ok=True)
        win.queue_page.refresh(); pump(0.3)
        win.grab().save(str(ROOT / "shots" / "queue.png"))
    except Exception:
        pass
    try:                                       # 進度條真的有畫出來：佇列表格裡要看得到進度條的藍色（完成的列是滿格）
        _img = win.queue_page.table.viewport().grab().toImage()
        _blue = 0
        for _y in range(0, _img.height(), 3):
            for _x in range(0, _img.width(), 3):
                _c = _img.pixelColor(_x, _y)
                if abs(_c.red() - 0x2b) < 12 and abs(_c.green() - 0x8a) < 12 and abs(_c.blue() - 0xd8) < 12:
                    _blue += 1
        print(f"QUEUEBAR 佇列頁進度條藍色點數 {_blue}（取樣）", flush=True)
        if _blue == 0:
            errors.append("佇列頁的進度條沒有畫出來（一個藍色點都沒有）")
    except Exception:
        print("QUEUEBAR error\n" + traceback.format_exc(), flush=True)
    with _q.lock:
        _q.jobs[:] = [x for x in _q.jobs if x.id < 900000]
    win.queue_page.refresh()
    win.go(0)
except Exception:
    print("QUEUEPAGE error\n" + traceback.format_exc(), flush=True)
try:                                           # 📱 三支手機一直在問（佇列、效能、成品），主程式順不順
    import webpc as _wp
    _stop = [False]
    _api_t = collections.defaultdict(list)

    def _phone():
        while not _stop[0]:
            for _nm, _fn in (("queue", _wp.queue_state), ("perf", _wp.perf_data), ("outputs", lambda: _wp.outputs(""))):
                _t0 = time.perf_counter()
                try:
                    _fn()
                except Exception:
                    pass
                _api_t[_nm].append((time.perf_counter() - _t0) * 1000)
            time.sleep(0.3)
    _ths = [_th.Thread(target=_phone, daemon=True) for _ in range(3)]
    for _t_ in _ths:
        _t_.start()
    _pl = []
    _t_end = time.time() + 6
    while time.time() < _t_end:
        pump(0.5)
        _pl.append(_fw0.ui_lag(0.5))
    _stop[0] = True
    _pl.sort()
    print(f"PHONELAG 三支手機一直問：主程式延遲 中位 {_pl[len(_pl) // 2]:.0f} ms、最慢 {_pl[-1]:.0f} ms｜" + "、".join(
        f"{k} 中位 {sorted(v)[len(v) // 2]:.0f} ms" for k, v in _api_t.items() if v), flush=True)
except Exception:
    print("PHONELAG error\n" + traceback.format_exc(), flush=True)
try:                                           # 什麼都不做、停在快速轉檔頁 6 秒：主程式應該一直很順
    _idle = []
    _t_end = time.time() + 6
    while time.time() < _t_end:
        pump(0.5)
        _idle.append(_fw0.ui_lag(0.5))
    _idle.sort()
    print(f"IDLELAG 停在快速轉檔頁：主程式延遲 中位 {_idle[len(_idle) // 2]:.0f} ms、最慢 {_idle[-1]:.0f} ms", flush=True)
except Exception:
    print("IDLELAG error\n" + traceback.format_exc(), flush=True)
try:                                           # 素材庫每 3 秒的狀態更新（200 支 × 佇列 380 個工作）要多久
    win.go(A.PAGE_LIBRARY)
    pump(1.0)
    _ls = []
    for _i in range(5):
        _t = time.perf_counter(); win.library.refresh_status(); _ls.append((time.perf_counter() - _t) * 1000)
        pump(0.1)
    _ls.sort()
    print(f"LIBSTATUS 素材庫 {len(getattr(win.library, 'rows', {}))} 支更新狀態一次：中位 {_ls[2]:.0f} ms、最慢 {_ls[-1]:.0f} ms", flush=True)
except Exception:
    print("LIBSTATUS error\n" + traceback.format_exc(), flush=True)
# 🖱 模擬轉檔把 Python 吃滿（純 Python 運算＋每「格」呼叫 pace），量主程式畫面延遲：讓路開／關各 6 秒（只列出來）
try:
    import core as _core
    import freezewatch as _fw
    import pace as _pace

    import random as _rnd
    _DATA = [_rnd.random() for _ in range(400_000)]

    def _burn(stop, kind):
        while not stop[0]:
            if kind == "py":                      # 純 Python：每 2 ms 會換手
                t0 = time.perf_counter()
                x = 0
                while time.perf_counter() - t0 < 0.05:
                    for i in range(2000):
                        x += i * i
            else:                                 # 一次 C 呼叫握著 Python 鎖幾十 ms（像 GL 呼叫、大陣列整理）
                sorted(_DATA)
            _pace.pace()

    for kind, guard in (("py", False), ("py", True), ("c", False), ("c", True)):
        _core.set_cfg("ui_guard", guard)
        _pace._cache["t"] = 0.0
        _pace._ui.update(lv=1.0, t=0.0)
        stop = [False]
        ths = [_th.Thread(target=_burn, args=(stop, kind), daemon=True) for _ in range(3)]
        for t_ in ths:
            t_.start()
        lags = []
        t_end = time.time() + 6
        while time.time() < t_end:
            pump(0.5)
            lags.append(_fw.ui_lag(0.5))
        stop[0] = True
        for t_ in ths:
            t_.join(2)
        lags.sort()
        print(f"UILAG {'純Python' if kind == 'py' else '長C呼叫'} 讓路{'開' if guard else '關'}：主程式延遲 中位 {lags[len(lags) // 2]:.0f} ms、最慢 {lags[-1]:.0f} ms、"
              f"轉檔速度剩 {_pace._ui['lv'] * 100:.0f}%", flush=True)
    _core.set_cfg("ui_guard", True)
except Exception:
    print("UILAG error\n" + traceback.format_exc(), flush=True)
print("MAINIO 畫面執行緒碰硬碟／子程式最多的地方：", flush=True)
for k_, v_ in _MAINIO.most_common(25):
    print(f"MAINIO {v_:5d}  {k_}", flush=True)
if errors:
    print("UICHECK FAILED:\n" + "\n".join(errors), flush=True)
    _orig_exit["os._exit"](1)
print("UICHECK OK", flush=True)
# 🆙 熱更新放在 UICHECK OK 之後（只列出來）：CI 沒有顯示卡（offscreen），熱更新時偶爾整個掛掉，不應該擋發布
try:                                           # 🆙 熱更新：把目前的程式當新版重新載入一次，新視窗要接得起來（只列出來）
    _hw = []
    A.QMessageBox.warning = staticmethod(lambda *a, **k: _hw.append(str(a[-1])[:300]))
    _old = app._fs_window
    _t = time.perf_counter()
    _old.hot_reload()
    pump(2)
    _new = getattr(app, "_fs_window", None)
    print(f"HOTRELOAD {'OK 新視窗接上了' if _new is not _old and not _hw else '失敗：' + ' / '.join(_hw)}"
          f"（{(time.perf_counter() - _t) * 1000:.0f} ms，主程式最慢 {_fw0.ui_lag(2.0):.0f} ms）", flush=True)
except Exception:
    print("HOTRELOAD error\n" + traceback.format_exc(), flush=True)
faulthandler.disable()                          # 測完直接結束時 Qt 還開著，偶爾在結束那一下出錯：不算、不印
_orig_exit["os._exit"](0)
