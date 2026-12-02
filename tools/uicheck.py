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
if errors:
    print("UICHECK FAILED:\n" + "\n".join(errors), flush=True)
    os._exit(1)
print("UICHECK OK", flush=True)
os._exit(0)
