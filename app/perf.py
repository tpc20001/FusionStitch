"""Computer performance sampler (CPU, RAM, NVIDIA GPU engines, disks per drive letter).

One sampler per program (kept on the QApplication so hot updates share it).
GPU numbers come straight from the driver (nvml.py); only when that fails from a
long-running `nvidia-smi -lms` process; disk throughput is mapped from physical disks to drive letters with
IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS, so a RAID volume sums its members.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import shutil
import string
import subprocess
import sys
import threading
import time
from collections import deque

import psutil

HISTORY = 180      # seconds kept for the charts
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

GPU_FIELDS = ["utilization.gpu", "utilization.encoder", "utilization.decoder", "temperature.gpu",
              "power.draw", "power.limit", "memory.used", "memory.total", "fan.speed", "clocks.gr", "name"]
# 降頻原因（筆電渦輪模式把電給 CPU、過熱、功耗上限）：舊驅動可能不認得 → 先試，不行就不問
GPU_EXTRA = ["clocks_throttle_reasons.active", "clocks.max.gr", "pstate"]
THROTTLE = {0x4: "功耗上限", 0x8: "硬體降速", 0x20: "溫度（軟體）", 0x40: "過熱", 0x80: "電源煞車", 0x2: "應用程式鎖頻"}


def throttle_text(mask) -> str:
    try:
        m = int(mask)
    except (TypeError, ValueError):
        return ""
    return "、".join(t for b, t in THROTTLE.items() if m & b)


def _volume_disks(letter: str) -> list[int]:
    """Physical disk numbers backing a drive letter (RAID volumes return several)."""
    if sys.platform != "win32":
        return []
    k32 = ctypes.windll.kernel32
    k32.CreateFileW.restype = wt.HANDLE
    h = k32.CreateFileW(f"\\\\.\\{letter}:", 0, 3, None, 3, 0, None)
    if h in (None, wt.HANDLE(-1).value):
        return []
    try:
        buf = ctypes.create_string_buffer(8 + 24 * 32)
        ret = wt.DWORD()
        ok = k32.DeviceIoControl(wt.HANDLE(h), 0x00560000, None, 0, buf, len(buf), ctypes.byref(ret), None)
        if not ok:
            return []
        n = int.from_bytes(buf.raw[0:4], "little")
        return [int.from_bytes(buf.raw[8 + i * 24:12 + i * 24], "little") for i in range(n)]
    finally:
        k32.CloseHandle(wt.HANDLE(h))


def fixed_drives() -> list[str]:
    out = []
    for p in psutil.disk_partitions(all=False):
        letter = p.device[:1].upper()
        if letter in string.ascii_uppercase and "cdrom" not in p.opts:
            out.append(letter)
    return sorted(set(out))


def _machine() -> str:
    """這台的代號（3060…）：有兩張卡時看哪一張用的."""
    try:
        import dispatch
        return str(getattr(dispatch._S.get("d"), "machine", "") or "")
    except Exception:
        return ""


class PerfSampler:
    VER = 2

    def __init__(self):
        self.lock = threading.Lock()
        self.data: dict = {"t": 0}
        self.hist: dict[str, deque] = {}
        self.gpu: dict = {}
        self.gpu_name = ""
        self._gpu_proc = None
        self.drives = fixed_drives()
        self.drive_disks = {d: _volume_disks(d) for d in self.drives}
        self._last_io = None
        self.job_info: dict = {}
        self.stop = False
        psutil.cpu_percent(None)
        threading.Thread(target=self._gpu_loop, daemon=True, name="perf-gpu").start()
        threading.Thread(target=self._loop, daemon=True, name="perf").start()

    # ---- GPU：直接問驅動（nvml.dll），不用開別的程式；問不到才用 nvidia-smi（streams one line per second)
    def _nvml_loop(self) -> bool:
        """一直讀到程式結束回 True；這台用不了回 False."""
        import nvml
        bad = 0
        while not self.stop:
            t = time.time()
            try:
                g = nvml.read(_machine())
            except Exception:
                g = None
            if g is None:
                bad += 1
                if bad >= 5:                       # 驅動剛更新、顯示卡重設：先等幾次
                    return False
                time.sleep(0 if bad == 1 and not self.gpu else 3)
                continue
            bad = 0
            self.gpu_name = g.pop("name") or self.gpu_name
            tr = g.pop("tr")
            g.update(throttle=throttle_text(tr), t=time.time())
            with self.lock:
                self.gpu = g
            time.sleep(max(0.2, 1.0 - (time.time() - t)))
        return True

    def _gpu_loop(self):
        try:
            import nvml
            ns = nvml.names()
            if len(ns) > 1:
                nm = nvml.pin(_machine() or nvml.which_machine())
                if nm:
                    import core
                    core.log(f"🎮 這台有 {len(ns)} 張顯示卡：轉檔固定用 {nm}")
            if ns and self._nvml_loop():
                return
        except Exception:
            pass
        exe = shutil.which("nvidia-smi")
        if not exe or self.stop:
            return
        fields = list(GPU_FIELDS)
        try:
            r = subprocess.run([exe, "--query-gpu=" + ",".join(GPU_FIELDS + GPU_EXTRA), "--format=csv,noheader,nounits"],
                               capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
            if r.returncode == 0 and len(r.stdout.splitlines()[0].split(",")) >= len(GPU_FIELDS + GPU_EXTRA):
                fields = GPU_FIELDS + GPU_EXTRA
        except Exception:
            pass
        while not self.stop:
            try:
                self._gpu_proc = subprocess.Popen(
                    [exe, "--query-gpu=" + ",".join(fields), "--format=csv,noheader,nounits", "-lms", "1000"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                    creationflags=NO_WINDOW, text=True)
                for line in self._gpu_proc.stdout:
                    parts = [p.strip() for p in line.split(",")]
                    if len(parts) < len(fields):
                        continue
                    def num(s):
                        try:
                            return float(s)
                        except ValueError:
                            return None
                    g = dict(zip(fields, parts))
                    self.gpu_name = g["name"]
                    with self.lock:
                        self.gpu = {"gpu": num(g["utilization.gpu"]), "enc": num(g["utilization.encoder"]),
                                    "dec": num(g["utilization.decoder"]), "temp": num(g["temperature.gpu"]),
                                    "power": num(g["power.draw"]), "power_limit": num(g["power.limit"]),
                                    "mem_used": num(g["memory.used"]), "mem_total": num(g["memory.total"]),
                                    "fan": num(g["fan.speed"]), "clock": num(g["clocks.gr"]), "t": time.time()}
                        if "pstate" in g:
                            tr = g["clocks_throttle_reasons.active"]
                            self.gpu.update(clock_max=num(g["clocks.max.gr"]), pstate=g["pstate"],
                                            throttle=throttle_text(int(tr, 16) if tr.lower().startswith("0x") else tr))
                    if self.stop:
                        break
            except Exception:
                pass
            time.sleep(3)

    def _push(self, key, value):
        d = self.hist.get(key)
        if d is None:
            d = self.hist[key] = deque(maxlen=HISTORY)
        d.append(value)

    def _loop(self):
        while not self.stop:
            t = time.time()
            cpu = psutil.cpu_percent(None)
            vm = psutil.virtual_memory()
            try:
                io = psutil.disk_io_counters(perdisk=True)
            except Exception:
                io = {}
            disks = {}
            if self._last_io is not None:
                dt = max(1e-3, t - self._last_io[0])
                prev = self._last_io[1]
                for letter, nums in self.drive_disks.items():
                    rd = wr = busy = 0.0
                    for n in nums:
                        a, b = io.get(f"PhysicalDrive{n}"), prev.get(f"PhysicalDrive{n}")
                        if a and b:
                            rd += (a.read_bytes - b.read_bytes) / dt
                            wr += (a.write_bytes - b.write_bytes) / dt
                            bt = getattr(a, "busy_time", 0) - getattr(b, "busy_time", 0)
                            busy = max(busy, min(100.0, bt / (dt * 10)))
                    disks[letter] = {"read": rd, "write": wr, "busy": busy}
            self._last_io = (t, io)
            with self.lock:
                g = dict(self.gpu) if self.gpu and t - self.gpu.get("t", 0) < 5 else {}
                self.data = {"t": t, "cpu": cpu, "ram_used": vm.used, "ram_total": vm.total, "ram_pct": vm.percent,
                             "gpu": g, "disks": disks, "cores": psutil.cpu_count()}
                self._push("cpu", cpu)
                self._push("ram", vm.percent)
                for k in ("gpu", "enc", "dec", "temp"):
                    self._push(k, g.get(k) or 0)
                for letter, d in disks.items():
                    self._push("disk_" + letter, (d["read"] + d["write"]) / 1048576)
                self._push("fps", float(self.job_info.get("fps") or 0))
                try:                                    # 🖱 主程式延遲（最近 1 秒最慢晚幾毫秒）
                    import freezewatch
                    ui_ = float(freezewatch.ui_lag(1.0))
                except Exception:
                    ui_ = 0.0
                self.data["ui"] = ui_
                self._push("ui", ui_)
            time.sleep(max(0.2, 1.0 - (time.time() - t)))

    def snapshot(self) -> dict:
        with self.lock:
            return dict(self.data), {k: list(v) for k, v in self.hist.items()}

    def shutdown(self):
        self.stop = True
        try:
            if self._gpu_proc:
                self._gpu_proc.kill()
        except Exception:
            pass
