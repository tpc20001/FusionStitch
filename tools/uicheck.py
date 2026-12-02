"""CI：電腦版主視窗真的建得起來、每一頁都打得開（不能開就不發）。在雲端 Windows 跑，不碰使用者電腦."""
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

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


try:
    import app as A
    win = A.MainWindow()
    app._fs_window = win
    win.resize(1400, 900)
    win.show()
    pump(2)
    for page in list(getattr(win, "nav_items", {}).keys()):
        win.go(page)
        pump(0.8)
        print("page ok", page, flush=True)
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
if errors:
    print("UICHECK FAILED:\n" + "\n".join(errors), flush=True)
    os._exit(1)
print("UICHECK OK", flush=True)
os._exit(0)
