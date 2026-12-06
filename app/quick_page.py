"""快速轉檔: the clean main page. Pick (or drag in) the footage folder, check where the videos go,
press 開始轉檔. Shows only what is converting / waiting now, with a steady 預計完成 time; the
history lives on the 成品 page.

The folder browser starts in the folder used last time and has 上一層 / 最近用過, because footage
is usually filed in the same place every time.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

import core
import folders
from core import cfg, fmt_bytes, fmt_dur, set_cfg

CSS = """
QFrame#qcard{background:#141a22;border:1px solid #232b36;border-radius:14px}
QLabel#qstep{color:#4dc9ff;font-weight:900;font-size:11pt}
QLabel#qbig{font-size:16pt;font-weight:900}
QLabel#qpath{color:#e8ecf2;font-size:10.5pt;font-weight:700}
QFrame#qdrop{border:2px dashed #2f3b4a;border-radius:12px;background:#10151c}
QFrame#qdrop[hot="true"]{border:2px dashed #4dc9ff;background:#13202c}
QListWidget#qdirs{background:#10151c;border:1px solid #232b36;border-radius:10px;padding:4px}
QListWidget#qdirs::item{padding:5px 6px;border-radius:6px}
QListWidget#qdirs::item:selected{background:#263342}
QTableWidget{background:#10151c;border:1px solid #232b36;border-radius:10px;gridline-color:transparent}
QPushButton#qgo{background:#e51e63;border:0;border-radius:10px;font-weight:900;font-size:12pt;min-height:40px;padding:6px 22px;color:#fff}
QPushButton#qgo:disabled{background:#4a2433;color:#b98a99}
QProgressBar{background:#1c232d;border:0;border-radius:5px;height:10px;text-align:center}
QProgressBar::chunk{background:#2b8ad8;border-radius:5px}
"""


def card(title: str) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame(); f.setObjectName("qcard")
    l = QVBoxLayout(f); l.setContentsMargins(16, 12, 16, 14); l.setSpacing(8)
    t = QLabel(title); t.setObjectName("qstep"); l.addWidget(t)
    return f, l


class Drop(QFrame):
    def __init__(self, page):
        super().__init__(); self.page = page
        self.setObjectName("qdrop"); self.setAcceptDrops(True)
        l = QVBoxLayout(self); l.setContentsMargins(12, 10, 12, 10)
        t = QLabel("把 GoPro Fusion 素材資料夾（或其中的檔案）拖到這裡")
        t.setAlignment(Qt.AlignCenter); t.setObjectName("sub"); l.addWidget(t)

    def _hot(self, on):
        self.setProperty("hot", "true" if on else "false"); self.style().unpolish(self); self.style().polish(self)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction(); self._hot(True)

    def dragLeaveEvent(self, e):
        self._hot(False)

    def dropEvent(self, e):
        self._hot(False)
        for u in e.mimeData().urls():
            p = u.toLocalFile()
            if p:
                self.page.open_folder(p)             # （是檔案還是資料夾，背景判斷：拖網路磁碟上的東西進來不卡）
                break


def advice(src: str) -> dict:
    """Where the output goes, as advice: {"tip", "level": ok / bad / info, "relay_on", "relay"}.
    Reading the footage from one HDD while writing the output to the same HDD is slow."""
    import disks
    import naming
    relay = cfg("cache_dir") or ""
    r = {"tip": "", "level": "info", "relay_on": bool(relay), "relay": "", "out": ""}
    if not src:
        return r
    out = str(naming.output_folder(src))
    r["out"] = out
    same, src_ssd = disks.same_disk(src, out), disks.kind(src) == "SSD"
    if same and not src_ssd:
        r["level"] = "bad"
        r["tip"] = (f"⚠ 成品和素材在同一顆硬碟（{disks.label(src)}），轉檔時同時讀寫會變慢。"
                    "建議改「固定的資料夾」，選另一顆硬碟。")
    elif same:
        r["tip"] = f"素材和成品都在 {disks.label(src)}：SSD 同時讀寫沒問題。"
    else:
        r["level"] = "ok"
        r["tip"] = f"✓ 素材 {disks.label(src)} → 成品 {disks.label(out)}：讀寫在不同硬碟，已錯開。"
    if relay:
        r["relay"] = f"中繼：{relay}" + ("" if disks.kind(relay) == "SSD" else "（⚠ 這個資料夾不在 SSD 上）")
    elif src_ssd:
        r["relay"] = "素材已經在 SSD 上，不需要開"
    else:
        ss = disks.ssd_drives()
        r["relay"] = "建議開啟（素材在傳統硬碟）：" + (f"可用 SSD {', '.join(ss)}" if ss else "需要一顆 SSD")
    return r


def set_relay(on: bool, path: str = "") -> str:
    """SSD 加速 on / off. Without a path: the last one, else a folder on the system SSD."""
    import disks
    if on:
        d = path or cfg("cache_dir_last") or ""
        if not d:
            ss = [x for x in disks.ssd_drives() if x.upper().startswith("C")] or disks.ssd_drives()
            d = os.path.join(ss[0], "FusionStitch中繼") if ss else ""
        if not d:
            return ""
        set_cfg("cache_dir", d); set_cfg("cache_dir_last", d)
    else:
        set_cfg("cache_dir", "")
    try:
        import staging
        staging.start()
    except Exception:
        pass
    return cfg("cache_dir") or ""


class QuickPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setStyleSheet(CSS)
        self.cur = ""
        self._eta_cache: dict = {}
        outer = QVBoxLayout(self); outer.setContentsMargins(18, 14, 18, 14); outer.setSpacing(12)
        head = QHBoxLayout()
        t = QLabel("快速轉檔"); t.setObjectName("qbig"); head.addWidget(t)
        s = QLabel("　選素材 → 確認輸出 → 開始轉檔"); s.setObjectName("sub"); head.addWidget(s, 1)
        b = QPushButton("歷史紀錄 / 成品 →"); b.clicked.connect(lambda: self.main.go(self.main.PAGE_OUTPUTS)); head.addWidget(b)
        outer.addLayout(head)

        split = QSplitter(Qt.Horizontal); split.setChildrenCollapsible(False)
        # ---- ① footage folder
        c1, l1 = card("① 素材資料夾")
        self.path = QLabel("—"); self.path.setObjectName("qpath"); self.path.setWordWrap(True); l1.addWidget(self.path)
        row = QHBoxLayout()
        self.b_up = QPushButton("⬆ 上一層"); self.b_up.clicked.connect(self.up); row.addWidget(self.b_up)
        b = QPushButton("選擇資料夾…"); b.clicked.connect(self.pick); row.addWidget(b)
        self.recent = QComboBox(); self.recent.setMinimumWidth(120); self.recent.activated.connect(self._recent_chosen)
        row.addWidget(self.recent, 1)
        l1.addLayout(row)
        self.dirs = QListWidget(); self.dirs.setObjectName("qdirs")
        self.dirs.itemDoubleClicked.connect(lambda it: self.open_folder(it.data(Qt.UserRole)))
        self.dirs.itemChanged.connect(lambda *_: self._multi_count())
        l1.addWidget(self.dirs, 1)
        mr = QHBoxLayout()
        self.b_mall = QPushButton("全選"); self.b_mall.clicked.connect(lambda: self._multi_all(True)); mr.addWidget(self.b_mall)
        self.b_mnone = QPushButton("全不選"); self.b_mnone.clicked.connect(lambda: self._multi_all(False)); mr.addWidget(self.b_mnone)
        self.b_multi = QPushButton("📂 勾選的資料夾全部加入佇列"); self.b_multi.setEnabled(False)
        self.b_multi.setToolTip("每個資料夾裡（含子資料夾）還沒轉過的影片，用下面 ③ 的成品位置和輸出格式加入佇列；每個資料夾自己一批")
        self.b_multi.clicked.connect(self.queue_multi); mr.addWidget(self.b_multi, 1)
        l1.addLayout(mr)
        self.b_mlist = QPushButton("📋 看勾選資料夾裡的每一支（只轉沒轉過的、移到 fail）")
        self.b_mlist.clicked.connect(self.multi_list); l1.addWidget(self.b_mlist)
        hint = QLabel("雙擊資料夾進入；勾選多個資料夾可以一次全部加入佇列"); hint.setObjectName("sub"); l1.addWidget(hint)
        l1.addWidget(Drop(self))
        split.addWidget(c1)

        right = QWidget(); rl = QVBoxLayout(right); rl.setContentsMargins(0, 0, 0, 0); rl.setSpacing(12)
        # ---- ② clips
        c2, l2 = card("② 這個資料夾裡的影片")
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", "影片", "拍攝時間", "長度 / 大小", "狀態"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        for i in (2, 3, 4):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        self.table.itemChanged.connect(lambda *_: self._count())
        from PySide6.QtCore import QSize
        self.table.setIconSize(QSize(150, 75))           # front | back frame at 5 s
        self.table.verticalHeader().setDefaultSectionSize(82)
        self.table.cellDoubleClicked.connect(self._big)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._row_menu)
        self._probs: dict = {}
        self._extra: dict = {"clips": {}, "basis": ""}
        self._pair_timer = QTimer(self); self._pair_timer.setInterval(1000); self._pair_timer.timeout.connect(self._pairs)
        l2.addWidget(self.table, 1)
        self.empty = QLabel("這裡沒有 GoPro Fusion 影片。請在左邊選擇放素材的資料夾。")
        self.empty.setObjectName("sub"); self.empty.setAlignment(Qt.AlignCenter); l2.addWidget(self.empty)
        row = QHBoxLayout()
        b = QPushButton("全選未轉的"); b.clicked.connect(lambda: self._check_all(True)); row.addWidget(b)
        b = QPushButton("全不選"); b.clicked.connect(lambda: self._check_all(False)); row.addWidget(b)
        row.addStretch(1)
        l2.addLayout(row)
        rl.addWidget(c2, 3)
        # ---- ③ output
        c3, l3 = card("③ 轉好的影片放在")
        row = QHBoxLayout()
        self.out_mode = QComboBox()
        self.out_mode.addItem("素材資料夾裡的 stitched 子資料夾", "beside")
        self.out_mode.addItem("固定的資料夾", "custom")
        self.out_mode.activated.connect(self._out_changed); row.addWidget(self.out_mode)
        self.out_path = QLabel(""); self.out_path.setObjectName("qpath"); self.out_path.setWordWrap(True); row.addWidget(self.out_path, 1)
        self.b_out = QPushButton("選擇…"); self.b_out.clicked.connect(self.pick_out); row.addWidget(self.b_out)
        b = QPushButton("開啟"); b.clicked.connect(self.open_out); row.addWidget(b)
        l3.addLayout(row)
        self.out_tip = QLabel(""); self.out_tip.setWordWrap(True); l3.addWidget(self.out_tip)
        row = QHBoxLayout()
        self.ssd = QPushButton("SSD 加速：關"); self.ssd.setCheckable(True); self.ssd.clicked.connect(self._ssd_toggled)
        self.ssd.setToolTip("素材先一個一個複製到 SSD，在 SSD 上轉檔（同時複製下一個），轉好再背景搬到成品資料夾。"
                            "HDD 只做連續讀取，不會同時讀寫，轉檔更順。")
        row.addWidget(self.ssd)
        self.ssd_path = QLabel(""); self.ssd_path.setObjectName("sub"); self.ssd_path.setWordWrap(True); row.addWidget(self.ssd_path, 1)
        self.b_ssd = QPushButton("中繼資料夾…"); self.b_ssd.clicked.connect(self.pick_ssd); row.addWidget(self.b_ssd)
        l3.addLayout(row)
        self.est_lab = QLabel(""); self.est_lab.setWordWrap(True); self.est_lab.setTextFormat(Qt.RichText)
        self.est_lab.setStyleSheet("background:#0f1a24;border:1px solid #1e3346;border-radius:10px;padding:8px")
        self.est_lab.setVisible(False); l3.addWidget(self.est_lab)
        row = QHBoxLayout()
        lab = QLabel("輸出格式"); lab.setObjectName("sub"); row.addWidget(lab)
        self.preset = QComboBox(); self.preset.activated.connect(lambda *_: set_cfg("preset", self.preset.currentData()))
        row.addWidget(self.preset, 1)
        self.go_btn = QPushButton("開始轉檔"); self.go_btn.setObjectName("qgo"); self.go_btn.clicked.connect(self.start)
        row.addWidget(self.go_btn)
        l3.addLayout(row)
        rl.addWidget(c3)
        # ---- 🎬 轉檔中：一行摘要（詳細在轉檔佇列），點一下過去
        self.sum_btn = QPushButton(""); self.sum_btn.setObjectName("qsum")
        self.sum_btn.setStyleSheet("QPushButton#qsum{text-align:left;padding:10px 14px;border:1.5px solid #2b8ad8;border-radius:12px;"
                                   "background:#0f2436;color:#cfe8ff;font-size:14px}")
        self.sum_btn.clicked.connect(lambda: self.main.go(2))           # PAGE_QUEUE
        rl.insertWidget(0, self.sum_btn)
        rl.addStretch(1)
        split.addWidget(right)
        split.setSizes([380, 900])
        outer.addWidget(split, 1)

        self._rows: dict = {}
        self.timer = QTimer(self); self.timer.timeout.connect(self._tick); self.timer.start(1000)
        self.main.bus.scanDone.connect(lambda *_: QTimer.singleShot(0, self.fill))
        self.main.bus.clipInfo.connect(lambda *_: self._meta_later())
        self._meta_timer = QTimer(self); self._meta_timer.setSingleShot(True); self._meta_timer.timeout.connect(self.fill)

    # ---------------------------------------------------------------- folder
    def showEvent(self, e):
        super().showEvent(e)
        self._fill_presets()
        self._fill_out()
        start = self.main.folder or folders.last("footage")
        if start and start != self.cur:
            self._browse(start)
        self.fill()

    def _fill_presets(self):
        import jobs
        self.preset.clear()
        cur = cfg("preset") or "youtube"
        for k, p in jobs.all_presets().items():
            self.preset.addItem(p.get("label", k), k)
            if k == cur:
                self.preset.setCurrentIndex(self.preset.count() - 1)

    def _fill_recent(self):
        self.recent.blockSignals(True)
        self.recent.clear()
        self.recent.addItem("最近用過的資料夾…", "")
        for r in folders.recent():
            self.recent.addItem(r, r)
        self.recent.blockSignals(False)

    def _recent_chosen(self, i):
        p = self.recent.itemData(i)
        if p:
            self.open_folder(p)

    def _browse(self, path):
        """Show path and its sub-folders (no scan)."""
        self.cur = path
        self.path.setText(path)
        self.b_up.setEnabled(bool(os.path.dirname(path.rstrip("\\/"))) and os.path.dirname(path.rstrip("\\/")) != path)
        self.dirs.clear()
        ph_ = QListWidgetItem("讀取中…"); ph_.setFlags(Qt.NoItemFlags); self.dirs.addItem(ph_)
        tok = self._browse_tok = object()

        def bg():                                         # 🖱 網路磁碟睡著時列資料夾要等很久：在背景列，主程式不等
            try:
                subs = sorted((e.path for e in os.scandir(path) if e.is_dir() and not e.name.startswith(("$", "."))
                               and e.name.lower() != "stitched"), key=str.lower)
            except OSError:
                subs = []
            try:
                self.main.bus.uiCall.emit(lambda: self._browse_done(tok, subs))
            except Exception:
                pass
        threading.Thread(target=bg, daemon=True, name="browse").start()
        self._fill_recent()

    def _browse_done(self, tok, subs):
        if tok is not getattr(self, "_browse_tok", None):
            return                                        # 已經換到別的資料夾了
        self.dirs.clear()
        self.dirs.blockSignals(True)
        for s in subs:
            it = QListWidgetItem("📁  " + os.path.basename(s)); it.setData(Qt.UserRole, s)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable); it.setCheckState(Qt.Unchecked); self.dirs.addItem(it)
        self.dirs.blockSignals(False)
        self._multi_count()

    # ---------------------------------------------------------------- 📂 複選資料夾
    def _multi_sel(self) -> list[str]:
        return [self.dirs.item(i).data(Qt.UserRole) for i in range(self.dirs.count())
                if self.dirs.item(i).checkState() == Qt.Checked]

    def _multi_count(self):
        n = len(self._multi_sel())
        self.b_multi.setEnabled(n > 0)
        self.b_multi.setText(f"📂 勾選的 {n} 個資料夾全部加入佇列" if n else "📂 勾選資料夾 → 一次加入佇列")

    def _multi_all(self, on):
        self.dirs.blockSignals(True)
        for i in range(self.dirs.count()):
            self.dirs.item(i).setCheckState(Qt.Checked if on else Qt.Unchecked)
        self.dirs.blockSignals(False)
        self._multi_count()

    def multi_list(self):
        sel = self._multi_sel()
        if not sel:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "📋 勾選資料夾", "先在左邊勾選資料夾")
            return
        MultiDialog(self, sel).show()

    def queue_multi(self):
        sel = self._multi_sel()
        if not sel:
            return
        from PySide6.QtWidgets import QApplication, QMessageBox
        preset = self.preset.currentData()
        self.b_multi.setEnabled(False)
        # 1) 背景先讀好每支影片的資訊（畫面不卡、按鈕上看得到進度）
        st = {"txt": "準備中…", "done": False, "plan": None}

        def bg():
            try:
                st["plan"] = self.main.plan_folders(sel, lambda t: st.update(txt=t))
            finally:
                st["done"] = True
        threading.Thread(target=bg, daemon=True, name="plan-folders").start()

        def poll():                                     # 🖱 用計時器等背景讀完（以前是迴圈 sleep＋processEvents，畫面一頓一頓的）
            if not st["done"]:
                self.b_multi.setText("讀取中… " + st["txt"])
                QTimer.singleShot(100, poll)
                return
            self._queue_multi_done(sel, preset, st)
        QTimer.singleShot(100, poll)

    def _queue_multi_done(self, sel, preset, st):
        from PySide6.QtWidgets import QMessageBox
        try:                                            # 2) 加入佇列（掃描、判斷、資訊都在背景做好了，很快）
            res = self.main.queue_planned(st["plan"] or {}, preset)
        finally:
            self._multi_all(False)
        add = sum(a for a, _ in res.values())
        lines = [f"{os.path.basename(f)}：加入 {a} 支" + (f"（略過 {k} 支：已轉過／在佇列／不完整）" if k else "") for f, (a, k) in res.items()]
        try:
            self.main.library.refresh_status()
        except Exception:
            pass
        self.main.statusBar().showMessage(f"📂 {len(sel)} 個資料夾，共加入 {add} 個轉檔工作", 8000)
        QMessageBox.information(self, "📂 加入佇列", f"共加入 {add} 個轉檔工作\n\n" + "\n".join(lines))
        QTimer.singleShot(300, self.fill)

    def open_folder(self, path):
        """🖱 「在不在、這一層有沒有影片」要讀網路磁碟：在背景問，問完再回主程式顯示."""
        path = os.path.normpath(path)
        tok = self._open_tok = object()

        def bg():
            import clips as clips_mod
            nonlocal path
            if os.path.isfile(path):                 # 拖進來的是檔案：用它所在的資料夾
                path = os.path.dirname(path)
            ok = os.path.isdir(path)
            has = ok and clips_mod.has_clips(path)
            try:
                self.main.bus.uiCall.emit(lambda: self._open_done(tok, path, ok, has))
            except Exception:
                pass
        threading.Thread(target=bg, daemon=True, name="open-folder").start()

    def _open_done(self, tok, path, ok, has):
        if tok is not getattr(self, "_open_tok", None) or not ok:
            return
        self._browse(path)
        if not has:                              # 上層資料夾（例 DASHCAM）：只列出子資料夾，不讀全部影片（會卡）
            self._bo = path
            self.table.setRowCount(0); self._rows = {}
            self.empty.setText("這一層沒有直接放影片：雙擊進入有影片的資料夾，\n或在左邊勾選資料夾，按「📂 勾選的資料夾全部加入佇列」（勾了才會讀）")
            self.empty.setVisible(True); self.table.setVisible(False)
            try:
                self._count()
            except Exception:
                pass
            return
        self._bo = None
        self.empty.setText("這裡沒有 GoPro Fusion 影片。請在左邊選擇放素材的資料夾。")
        folders.remember("footage", path)
        self.main.library.scan(path)            # sets the program's folder (成品, 素材庫 follow)
        self._fill_out()

    def up(self):
        p = os.path.dirname(self.cur.rstrip("\\/"))
        if p and p != self.cur:
            self.open_folder(p if not p.endswith(":") else p + "\\")

    def pick(self):
        d = folders.pick_dir(self, "選擇素材資料夾", "footage", self.cur)
        if d:
            self.open_folder(d)

    # ---------------------------------------------------------------- clips
    def _meta_later(self):
        self._meta_timer.start(400)

    def fill(self):
        if getattr(self, "_bo", None) and os.path.normcase(self._bo) == os.path.normcase(self.cur or ""):
            return                                # 只在瀏覽上層資料夾：不顯示舊資料夾的影片
        if self.main.folder and os.path.normcase(self.main.folder) != os.path.normcase(self.cur or ""):
            self._browse(self.main.folder)
        clips = [c for c in (self.main.clips or {}).values() if c.get("kind") == "video"]
        clips.sort(key=lambda c: c.get("num", ""))
        checked = {cid for cid, r in self._rows.items() if self.table.item(r, 0) and
                   self.table.item(r, 0).checkState() == Qt.Checked}
        first = not self._rows or set(self._rows) != {c["id"] for c in clips}
        import problems
        try:
            import webpc
            self._extra = webpc.clip_extras([c["id"] for c in clips], cfg("preset"))
        except Exception as e:
            core.log(f"quick extras: {e}")
            self._extra = {"clips": {}, "basis": ""}
        self._probs = {}
        for c in clips:
            pr = problems.check(c, (self.main.meta or {}).get(c["id"]) or {})
            if pr:
                self._probs[c["id"]] = pr
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self._rows = {}
        for c in clips:
            r = self.table.rowCount(); self.table.insertRow(r)
            self._rows[c["id"]] = r
            meta = (self.main.meta or {}).get(c["id"]) or {}
            try:
                st = self.main.library.clip_status(c)
            except Exception:
                st = ""
            dn = (self._extra["clips"].get(c["id"]) or {}).get("done")
            if not st and dn:
                st = "✓ 已轉過"
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
            pr = self._probs.get(c["id"])
            on = (st == "" and c["complete"] and not pr) if first else (c["id"] in checked and not pr)
            chk.setCheckState(Qt.Checked if on else Qt.Unchecked)
            self.table.setItem(r, 0, chk)
            ni = QTableWidgetItem(c.get("name", ""))
            ni.setToolTip("左：前鏡頭　右：後鏡頭（第 5 秒）・雙擊放大")
            self.table.setItem(r, 1, ni)
            from naming import created_parts
            d, t = created_parts(meta)
            self.table.setItem(r, 2, QTableWidgetItem(f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:4]}" if d != "00000000" else "…"))
            dur = meta.get("duration")
            est = (self._extra["clips"].get(c["id"]) or {}).get("est") or 0
            self.table.setItem(r, 3, QTableWidgetItem((f"{fmt_dur(dur)}　{fmt_bytes(meta.get('size') or 0)}"
                                                       + (f" → 約 {fmt_bytes(est)}" if est else "")) if dur else "讀取中…"))
            if pr:
                si = QTableWidgetItem(f"⚠ {pr['label']}")
                si.setToolTip(f"{pr['label']}：{pr.get('detail', '')}\n右鍵 →「移回清單」或「重新讀取」")
                si.setForeground(QColor("#ffb347"))
                self.table.item(r, 1).setForeground(QColor("#ffb347"))
            else:
                si = QTableWidgetItem(st or ("未轉檔" if c["complete"] else "檔案不完整"))
                if dn and st == "✓ 已轉過":
                    si.setToolTip(f"以前轉過（{dn['how']}）：{dn['path']}\n預設不勾；要再轉一次就自己勾")
                si.setForeground(Qt.green if st in ("已轉檔", "✓ 已轉過") else (Qt.yellow if st else Qt.white))
            self.table.setItem(r, 4, si)
        self.table.blockSignals(False)
        self._pairs(request=True)
        self.empty.setVisible(not clips)
        self.table.setVisible(bool(clips))
        self._count()
        self._fill_out()

    # ---------------------------------------------------------------- front/back frame per clip
    def _pair_clip(self, cid):
        c = (self.main.clips or {}).get(cid)
        if not c:
            return None
        meta = (self.main.meta or {}).get(cid) or {}
        return dict(c, duration=meta.get("duration"))

    def _pairs(self, request=False):
        import framepair
        missing = 0
        for cid, r in self._rows.items():
            it = self.table.item(r, 1)
            if it is None or it.data(Qt.UserRole + 5):
                continue
            c = self._pair_clip(cid)
            if not c:
                continue
            p = framepair.ready(c)
            if p:
                self._pair_load(cid, str(p))         # 🖱 解 JPG 交給背景（以前一秒解十幾張 → 主程式頓一下）
                continue
            if framepair.failed(c):
                continue
            missing += 1
            if request:
                framepair.request(c)
        if missing and not self._pair_timer.isActive():
            self._pair_timer.start()
        elif not missing:
            self._pair_timer.stop()

    def _pair_load(self, cid, p):
        if not hasattr(self, "_pair_pend"):
            self._pair_pend = set()
        pend = self._pair_pend
        if p in pend:
            return
        pend.add(p)
        if not hasattr(self, "_pair_pool"):
            from concurrent.futures import ThreadPoolExecutor
            self._pair_pool = ThreadPoolExecutor(2, thread_name_prefix="pairimg")

        def work():
            img = None
            try:
                import core
                core.low_thread_priority()
                from PySide6.QtGui import QImage
                from PySide6.QtCore import QSize as _QS
                im = QImage(p)
                if not im.isNull():
                    img = im.scaled(_QS(150, 75), Qt.KeepAspectRatio, Qt.SmoothTransformation)
            except Exception:
                img = None
            self.main.bus.uiCall.emit(lambda: self._pair_set(cid, p, img))
        self._pair_pool.submit(work)

    def _pair_set(self, cid, p, img):
        from PySide6.QtGui import QIcon, QPixmap
        self._pair_pend.discard(p)
        r = self._rows.get(cid)
        it = self.table.item(r, 1) if r is not None else None
        if it is None or img is None or it.data(Qt.UserRole + 5):
            return
        it.setIcon(QIcon(QPixmap.fromImage(img)))
        it.setData(Qt.UserRole + 5, p)

    def _big(self, r, col):
        it = self.table.item(r, 1)
        p = it.data(Qt.UserRole + 5) if it else None
        if not p:
            return
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QDialog, QVBoxLayout as VB
        d = QDialog(self); d.setWindowTitle(f"{it.text()}　左：前鏡頭　右：後鏡頭（第 5 秒）")
        d.setAttribute(Qt.WA_DeleteOnClose)
        lab = QLabel(); lab.setPixmap(QPixmap(p))
        lab.mousePressEvent = lambda e: d.close()
        v = VB(d); v.setContentsMargins(6, 6, 6, 6); v.addWidget(lab)
        d.show()

    def _check_all(self, on):
        self.table.blockSignals(True)
        for cid, r in self._rows.items():
            c = self.main.clips.get(cid) or {}
            st = self.table.item(r, 4).text() if self.table.item(r, 4) else ""
            self.table.item(r, 0).setCheckState(Qt.Checked if (on and c.get("complete") and st == "未轉檔"
                                                               and cid not in self._probs) else Qt.Unchecked)
        self.table.blockSignals(False)
        self._count()

    def _selected(self):
        return [cid for cid, r in self._rows.items() if self.table.item(r, 0).checkState() == Qt.Checked]

    def _count(self):
        n = len(self._selected())
        self.go_btn.setText(f"開始轉檔（{n} 個）" if n else "開始轉檔")
        self.go_btn.setEnabled(n > 0)
        self._estimate()

    def _estimate(self):
        ids = self._selected()
        ex = self._extra.get("clips", {})
        rows = [ex.get(i) or {} for i in ids]
        if not rows:
            self.est_lab.setVisible(False)
            return
        src = sum(r.get("src") or 0 for r in rows)
        mid = sum(r.get("est") or 0 for r in rows)
        lo = sum(r.get("est_lo") or 0 for r in rows)
        hi = sum(r.get("est_hi") or 0 for r in rows)
        need = hi * 1.1 + 2e9
        html = (f"<b>這批 {len(rows)} 支</b>：原檔 {fmt_bytes(src)} → 預估約 <b>{fmt_bytes(mid)}</b>"
                + (f"（約 {mid / src * 100:.0f}%）" if src else "")
                + f"<br>安全範圍 {fmt_bytes(lo)} – {fmt_bytes(hi)}，建議成品資料夾至少準備 <b>{fmt_bytes(need)}</b>"
                + f"<br><span style='color:#8994a4'>{self._extra.get('basis', '')}</span>")
        try:
            import disks
            import naming
            out = str(naming.output_folder(self.main.folder or "")) if (self.main.folder or cfg("out_folder_mode") == "custom") else ""
            d = disks.info(out) if out else None
        except Exception:
            d = None
        if d and d.get("total"):
            ok, tight = d["free"] >= need, d["free"] >= hi
            col = "#45d483" if ok else ("#ffb347" if tight else "#ff6577")
            kind = f"（{d['kind']}）" if d.get("kind") else ""
            html += (f"<br><span style='color:{col}'>{'✓' if ok else '⚠'} 成品位置 {d['drive']} {d.get('label') or ''}{kind}："
                     f"剩 {fmt_bytes(d['free'])}／共 {fmt_bytes(d['total'])}，"
                     + ("夠用" if ok else ("剛好夠，建議多留一點" if tight else "不夠，請換一顆硬碟或先清出空間")) + "</span>")
        self.est_lab.setText(html)
        self.est_lab.setVisible(True)

    def _row_menu(self, pt):
        from PySide6.QtWidgets import QMenu
        it = self.table.itemAt(pt)
        if it is None:
            return
        cid = next((k for k, r in self._rows.items() if r == it.row()), None)
        c = (self.main.clips or {}).get(cid)
        if not c:
            return
        import problems
        meta = (self.main.meta or {}).get(cid) or {}
        m = QMenu(self)
        if cid in self._probs:
            m.addAction("↩ 移回清單（當作沒問題）", lambda: (problems.release(c), self.fill()))
            m.addAction("↻ 重新讀取", lambda: (problems.recheck(dict(c, duration=meta.get("duration"))),
                                              QTimer.singleShot(2500, self.fill)))
        else:
            m.addAction("⚠ 移到問題檔案（先不轉）", lambda: (problems.mark(c), self.fill()))
        if self.table.item(it.row(), 1) and self.table.item(it.row(), 1).data(Qt.UserRole + 5):
            m.addAction("🔍 放大畫面", lambda: self._big(it.row(), 1))
        m.exec(self.table.viewport().mapToGlobal(pt))

    def start(self):
        ids = self._selected()

        def done(n):
            self.main.statusBar().showMessage(f"已加入 {n} 個轉檔工作（全部進來了，3 秒後開始轉）", 8000)
            QTimer.singleShot(300, self.fill)
        self.main.queue_many(ids, self.preset.currentData(), done, "快速轉檔")

    # ---------------------------------------------------------------- output
    def _fill_out(self):
        mode = cfg("out_folder_mode") or "beside"
        self.out_mode.setCurrentIndex(1 if mode == "custom" else 0)
        self.b_out.setEnabled(mode == "custom")
        if mode == "custom":
            self.out_path.setText(cfg("out_folder") or "（請選擇資料夾）")
        else:
            self.out_path.setText(str(Path(self.main.folder) / "stitched") if self.main.folder else "（先選素材資料夾）")
        self._advice()

    def _advice(self):
        ad = advice(self.main.folder or self.cur)
        self.out_tip.setText(ad["tip"])
        self.out_tip.setStyleSheet({"bad": "color:#ff6577;font-weight:800", "ok": "color:#45d483"}.get(ad["level"], "color:#8994a4"))
        on = ad["relay_on"]
        self.ssd.setChecked(on)
        self.ssd.setText("SSD 加速：開" if on else "SSD 加速：關")
        self.ssd.setStyleSheet("background:#1d5c3a;border:0;font-weight:800;color:#fff" if on else "")
        self.ssd_path.setText(ad["relay"])

    def _ssd_toggled(self, on):
        if on and not set_relay(True):
            d = folders.pick_dir(self, "選擇 SSD 中繼資料夾", "cache")
            if d:
                set_relay(True, d)
        elif not on:
            set_relay(False)
        self._advice()

    def pick_ssd(self):
        d = folders.pick_dir(self, "選擇 SSD 中繼資料夾", "cache", cfg("cache_dir") or cfg("cache_dir_last") or "")
        if d:
            set_relay(True, d)
            self._advice()

    def _out_changed(self, *_):
        mode = self.out_mode.currentData()
        if mode == "custom" and not cfg("out_folder"):
            d = folders.pick_dir(self, "選擇成品資料夾", "output")
            if not d:
                self.out_mode.setCurrentIndex(0)
                return
            set_cfg("out_folder", d)
        set_cfg("out_folder_mode", mode)
        self.main._out_cache = (0, None, [])
        self._fill_out()

    def pick_out(self):
        d = folders.pick_dir(self, "選擇成品資料夾", "output", cfg("out_folder") or "")
        if d:
            set_cfg("out_folder", d)
            set_cfg("out_folder_mode", "custom")
            self.main._out_cache = (0, None, [])
            self._fill_out()

    def open_out(self):
        import naming
        if not self.main.folder and cfg("out_folder_mode") != "custom":
            return
        p = naming.output_folder(self.main.folder or "")
        p.mkdir(parents=True, exist_ok=True)
        os.startfile(str(p))

    # ---------------------------------------------------------------- jobs
    def _tick(self):
        """🎬 一行摘要：只改文字，不再每秒重建一堆元件."""
        if not self.isVisible():
            return
        from PySide6.QtWidgets import QApplication
        q = getattr(QApplication.instance(), "_fs_queue", None)
        js = list(q.jobs if q else [])
        run = [j for j in js if j.status == "running"]
        wait = [j for j in js if j.status == "queued"]
        if not run and not wait:
            self.sum_btn.setText("🎬 目前沒有轉檔工作　　　轉檔佇列 ›")
            return
        txt = f"🎬 正在轉 {len(run)} 支" + (f" · 排隊 {len(wait)} 支" if wait else "")
        if run:
            j = run[0]
            txt += f"　　{j.title} {j.progress * 100:.1f}% · {j.fps:.1f} 格/秒"
        try:
            import history
            ts = [t for t in history.schedule(run + wait).values() if t]
            if ts:
                txt += f"　　⏱ 預計 {datetime.fromtimestamp(max(ts)).strftime('%H:%M')} 全部完成"
        except Exception:
            pass
        self.sum_btn.setText(txt + "　　轉檔佇列 ›")



class MultiDialog(QWidget):
    """📋 勾選的資料夾裡每一支影片（跟手機快速轉檔的清單同一套）：只勾還沒轉的、開始轉檔、移到 fail."""

    def __init__(self, page, dirs):
        from PySide6.QtWidgets import QTreeWidget, QTreeWidgetItem, QVBoxLayout, QPushButton, QLabel, QHBoxLayout
        super().__init__(page, Qt.Window)
        self.page, self.dirs, self._QTI = page, list(dirs), QTreeWidgetItem
        self.setWindowTitle(f"📋 勾選的 {len(dirs)} 個資料夾")
        self.resize(900, 640)
        v = QVBoxLayout(self)
        self.info = QLabel("讀取中…"); v.addWidget(self.info)
        h = QHBoxLayout()
        for t, k in (("只勾還沒轉的", "fresh"), ("全部勾", "all"), ("全不勾", "none")):
            b = QPushButton(t); b.clicked.connect(lambda _, k=k: self._pick(k)); h.addWidget(b)
        h.addStretch(1); v.addLayout(h)
        self.tree = QTreeWidget(); self.tree.setHeaderLabels(["影片", "拍攝時間", "長度", "大小", "狀態"])
        self.tree.setColumnWidth(0, 240); self.tree.setColumnWidth(1, 150); v.addWidget(self.tree, 1)
        h2 = QHBoxLayout()
        self.b_go = QPushButton("開始轉檔（勾的）"); self.b_go.clicked.connect(self._go); h2.addWidget(self.b_go, 1)
        self.b_fail = QPushButton("📦 勾的移到 fail"); self.b_fail.clicked.connect(self._fail); h2.addWidget(self.b_fail)
        v.addLayout(h2)
        self._items = {}
        self._first = True
        self._t = QTimer(self); self._t.timeout.connect(self._poll); self._t.start(2000)
        self._poll(force=True)

    def _poll(self, force=False):
        import webpc
        d = webpc.quick_multi(self.dirs, force)
        try:
            import json as _js
            sig = hash(_js.dumps(d, sort_keys=True, default=str))
        except Exception:
            sig = None
        if sig is None or sig != getattr(self, "_sig", None) or force:   # 🖱 沒變就不整棵重建（幾百支時每 6 秒重建會頓、捲動位置也會跳）
            self._sig = sig
            self._fill(d)
        if not d.get("loading"):
            self._t.setInterval(6000)

    @staticmethod
    def _fresh(c):
        return c["complete"] and not c.get("done") and not c.get("status")

    def _fill(self, d):
        keep = {m for m, it in self._items.items() if it.checkState(0) == Qt.Checked}
        self.tree.clear(); self._items = {}
        n = nd = nf = 0
        for g in d.get("groups") or []:
            top = self._QTI([f"📁 {g['name']}"]); self.tree.addTopLevelItem(top)
            cs = g.get("clips")
            if cs is None:
                top.setText(4, "讀取中…")
                continue
            for c in cs:
                n += 1
                done = c.get("done")
                st = c.get("status") or ("✓ 已轉過" + (f"（{done.get('pc')}）" if done and done.get("pc") else "") if done else
                                         ("未轉檔" if c["complete"] else "不完整"))
                if c.get("err"):
                    st += f"：{c['err'][:60]}"
                nd += bool(done or c.get("status") == "已轉檔")
                nf += self._fresh(c)
                it = self._QTI([c["name"], c.get("time") or "", f"{int(c.get('duration') or 0) // 60}:{int(c.get('duration') or 0) % 60:02d}",
                                f"{(c.get('size') or 0) / 1e9:.2f} GB", st])
                on = (c["mid"] in keep) if not self._first else self._fresh(c)
                it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)
                if done:
                    it.setForeground(4, QColor("#45d483"))
                top.addChild(it)
                self._items[c["mid"]] = it
            top.setText(4, f"{len(cs)} 支")
            top.setExpanded(True)
        if n:
            self._first = False
        self.info.setText(f"共 {n} 支 · ✓ 已轉過 {nd} · 還沒轉 {nf}" + ("　（讀取中…）" if d.get("loading") else ""))

    def _pick(self, k):
        import webpc
        cs = {c["mid"]: c for g in (webpc._MS.get("groups") or []) for c in (g.get("clips") or [])}
        for m, it in self._items.items():
            c = cs.get(m) or {}
            on = k == "all" or (k == "fresh" and self._fresh(c)) if c else False
            it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)

    def _sel(self):
        return [m for m, it in self._items.items() if it.checkState(0) == Qt.Checked]

    def _go(self):
        import webpc
        from PySide6.QtWidgets import QMessageBox
        r = webpc.multi_queue(self._sel(), self.page.preset.currentData() if hasattr(self.page, "preset") else None)
        QMessageBox.information(self, "開始轉檔", r.get("message", ""))
        self._poll(force=True)

    def _fail(self):
        import webpc
        from PySide6.QtWidgets import QMessageBox
        sel = self._sel()
        if not sel or QMessageBox.question(self, "移到 fail", f"把勾的 {len(sel)} 支所有原始檔（前後鏡頭、聲音…）搬到各自資料夾裡的「fail」？\n只搬不刪。") != QMessageBox.Yes:
            return
        r = webpc.multi_fail(sel)
        QMessageBox.information(self, "移到 fail", r.get("message", ""))
        self._poll(force=True)
