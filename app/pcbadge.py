"""🖥 電腦標記：每台電腦的手機 App 圖示＝同一個 FS 圖示＋右下角一個彩色圓＋數字.

試算表「我和 Claude 專用」→「共用規則」規則 1（2026-12-14，做法照 TikLive）：
  3060（the-tower-3060）＝ 橘色「3」、1060（desktop-797chjd）＝ 綠色「1」、4080（筆電 laptop-actdrp6n）＝ 紫色「4」。
  圖示、網頁標題、桌面捷徑（PWA 名稱）都帶這個顏色數字。這三台一律照規則（設定裡舊的自訂不管）。
其他新電腦 → 名字第一個字母，顏色從色盤自動挑；設定 → 手機網頁 → 電腦徽章 可以自己指定（cfg pc_badge = {"letter", "color"}）。
圖示用 QImage 畫（可以在網頁伺服器的執行緒裡畫），同一組字母／顏色只畫一次。
"""
from __future__ import annotations

import hashlib
import os
import socket
import threading

import core

GRAY, ORANGE = "#8a8f98", "#f97316"
GREEN, PURPLE = "#22c55e", "#a855f7"          # 跟 TikLive 同一組顏色
# 共用規則 1：電腦名字裡有這幾個字 → 固定的數字和顏色
RULE1 = [("tower", "3", ORANGE), ("3060", "3", ORANGE), ("797chjd", "1", GREEN), ("1060", "1", GREEN),
         ("actdrp6n", "4", PURPLE), ("4080", "4", PURPLE)]
# 自動挑的色盤（名字, 色碼）；灰、橘不在裡面
PALETTE = [("藍", "#2f7bff"), ("綠", "#22b45a"), ("紫", "#9b5cff"), ("紅", "#e5394a"),
           ("青", "#14b8c4"), ("粉", "#ff5fa2"), ("黃", "#e8b400"), ("棕", "#9a6a3a")]
CHOICES = [("灰", GRAY), ("橘", ORANGE)] + PALETTE
_CACHE: dict = {}
_LOCK = threading.Lock()


def host() -> str:
    return (os.environ.get("COMPUTERNAME") or socket.gethostname() or "PC").strip()


def rule1() -> tuple[str, str] | None:
    """共用規則 1 的三台電腦：(數字, 顏色)；不是這三台回 None."""
    lo = host().lower()
    for k, d, c in RULE1:
        if k in lo:
            return d, c
    return None


def digit() -> str:
    """網頁標題、App 名稱前面帶的數字（共用規則 1 的三台才有）."""
    r = rule1()
    return r[0] if r else ""


def auto() -> tuple[str, str]:
    r = rule1()
    if r:
        return r
    h = host()
    lo = h.lower()
    if "desktop" in lo:
        return "D", GRAY
    letter = next((c for c in h if c.isalnum()), "P").upper()
    i = int(hashlib.md5(lo.encode("utf-8")).hexdigest(), 16) % len(PALETTE)
    return letter, PALETTE[i][1]


def badge() -> tuple[str, str]:
    """(字母, 顏色)：設定裡有指定就用指定的."""
    a_l, a_c = auto()
    if rule1():
        return a_l, a_c                         # 共用規則 1 的電腦：一律照規則
    o = core.cfg("pc_badge") or {}
    letter = str(o.get("letter") or "").strip()[:2].upper() or a_l
    color = str(o.get("color") or "").strip() or a_c
    if not (color.startswith("#") and len(color) in (4, 7)):
        color = a_c
    return letter, color


def key() -> str:
    l, c = badge()
    return l + c.lstrip("#")


def label() -> str:
    d = digit()
    return f"{d} FusionStitch" if d else f"FS {badge()[0]}"


def title() -> str:
    """網頁標題：共用規則 1 →「3｜FusionStitch」（跟 TikLive 一樣）."""
    d = digit()
    return f"{d}｜FusionStitch" if d else "FusionStitch"


def manifest(base: dict) -> dict:
    d = dict(base)
    k = key()
    dg = digit()
    d["name"] = f"{dg + ' ' if dg else ''}FusionStitch（{host()}）"
    d["short_name"] = label()
    d["icons"] = [dict(i, src=i["src"] + "?b=" + k) for i in base.get("icons", [])]
    return d


def personalize(page: str) -> str:
    """網頁裡的圖示網址加上 ?b=（換徽章後手機會重抓）、App 名字加上電腦字母、標題列的徽章."""
    k, (l, c) = key(), badge()
    for p in ("/icon-192.png", "/apple-touch-icon.png"):
        page = page.replace(f'href="{p}"', f'href="{p}?b={k}"').replace(f'src="{p}"', f'src="{p}?b={k}"')
    page = page.replace('<meta name="apple-mobile-web-app-title" content="FusionStitch">',
                        f'<meta name="apple-mobile-web-app-title" content="{label()}">')
    page = page.replace("<title>FusionStitch</title>", f"<title>{title()}</title>")
    page = page.replace('<meta name="application-name" content="FusionStitch">', f'<meta name="application-name" content="{label()}">')
    import html as _h
    page = page.replace("<!--PCB-->", f'<i class="pcb" style="background:{c}" title="{_h.escape(host())}">{_h.escape(l)}</i>')
    page = page.replace("<!--PCN-->", _h.escape(host()))
    return page


def icon_png(base_png: bytes, maskable: bool = False) -> bytes:
    """在原本的圖示上畫右下角的徽章；畫不出來就回原圖."""
    l, c = badge()
    ck = (len(base_png), l, c, maskable)
    with _LOCK:
        if ck in _CACHE:
            return _CACHE[ck]
    try:
        out = _draw(base_png, l, c, maskable)
    except Exception as e:
        core.log(f"pcbadge: {e}")
        out = base_png
    with _LOCK:
        _CACHE[ck] = out
    return out


def _draw(base_png: bytes, letter: str, color: str, maskable: bool) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen
    img = QImage.fromData(base_png, "PNG").convertToFormat(QImage.Format_ARGB32)
    if img.isNull():
        return base_png
    s = min(img.width(), img.height())
    # maskable 圖示外圈會被手機切掉（安全區是中間 80%），徽章要往內縮
    d = s * (0.30 if maskable else 0.40)
    m = s * (0.12 if maskable else 0.0)
    r = QRectF(s - d - m, s - d - m, d, d)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.TextAntialiasing)
    p.setPen(QPen(QColor("#0e1116"), max(2.0, s * 0.025)))
    p.setBrush(QColor(color))
    p.drawEllipse(r)
    f = QFont("Arial")
    f.setBold(True)
    f.setPixelSize(max(8, int(d * (0.62 if len(letter) == 1 else 0.46))))
    p.setFont(f)
    p.setPen(QColor("#ffffff"))
    p.drawText(r, int(Qt.AlignCenter), letter)
    p.end()
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    buf.close()
    return bytes(ba.data())
