"""Which physical disk a folder is on, and whether it is an SSD (Windows, asked once, cached).
Used to advise where to put the 中繼 (SSD relay) and the output: reading the footage from one
HDD while writing the output to the same HDD makes its head jump back and forth."""
from __future__ import annotations

import os
import threading

_info: dict | None = None
_lock = threading.Lock()


_bg = {"started": False}


def _load() -> dict:
    """畫面的執行緒不等：第一次要問 Windows（硬碟睡著要等幾秒），在背景問，先回空的（SSD／HDD 暫時不知道）."""
    if _info is None and threading.current_thread() is threading.main_thread():
        if not _bg["started"]:
            _bg["started"] = True
            threading.Thread(target=_load_now, daemon=True, name="disks-load").start()
        return {}
    return _load_now()


def _ioctl(h, code: int, inp: bytes, n: int) -> bytes:
    import ctypes
    import ctypes.wintypes as W
    k = ctypes.WinDLL("kernel32")
    k.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p]
    buf, ret = ctypes.create_string_buffer(n), W.DWORD()
    ok = k.DeviceIoControl(h, code, inp or None, len(inp), buf, n, ctypes.byref(ret), None)
    return buf.raw[:ret.value] if ok else b""


def kind_from(seek: bytes, trim: bytes, bus: int) -> str:
    """硬碟自己說的：讀寫頭要移動＝HDD；不用移動、而且會 TRIM 或是 NVMe＝SSD；其他（有些 USB 盒會亂報）＝不知道（照最慢的速度搬）."""
    if len(seek) < 9:
        return ""
    if seek[8]:
        return "HDD"
    return "SSD" if bus == 17 or (len(trim) >= 9 and trim[8]) else ""


def _ask(dev: str) -> dict | None:
    """直接問 Windows 這個磁碟機（不用開 PowerShell，也不用系統管理員）：第幾顆、SSD／HDD、型號."""
    import ctypes
    import ctypes.wintypes as W
    k = ctypes.WinDLL("kernel32")
    k.CreateFileW.argtypes = [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k.CreateFileW.restype = W.HANDLE
    k.CloseHandle.argtypes = [W.HANDLE]
    h = k.CreateFileW(dev, 0, 3, None, 3, 0, None)
    if h in (None, W.HANDLE(-1).value):
        return None
    try:
        num = _ioctl(h, 0x2D1080, b"", 12)                          # IOCTL_STORAGE_GET_DEVICE_NUMBER
        if len(num) < 12 or int.from_bytes(num[0:4], "little") != 7:      # 7＝FILE_DEVICE_DISK
            return None
        q = lambda p, n: _ioctl(h, 0x2D1400, p.to_bytes(4, "little") + bytes(8), n)      # IOCTL_STORAGE_QUERY_PROPERTY
        d = q(0, 1024)

        def text(at):
            o = int.from_bytes(d[at:at + 4], "little") if len(d) >= at + 4 else 0
            return d[o:].split(b"\0")[0].decode("ascii", "ignore").strip() if 0 < o < len(d) else ""
        bus = int.from_bytes(d[28:32], "little") if len(d) >= 32 else 0
        return {"disk": str(int.from_bytes(num[4:8], "little")), "kind": kind_from(q(7, 12), q(8, 12), bus),
                "name": " ".join(x for x in (text(12), text(16)) if x)}
    finally:
        k.CloseHandle(h)


def _load_now() -> dict:
    global _info
    with _lock:
        if _info is not None:
            return _info
        info = {}
        if os.name == "nt":
            import ctypes
            mask = ctypes.WinDLL("kernel32").GetLogicalDrives()
            for i in range(26):
                if mask >> i & 1:
                    L = chr(65 + i)
                    try:
                        if ctypes.WinDLL("kernel32").GetDriveTypeW(ctypes.c_wchar_p(L + ":\\")) in (2, 3):   # 隨身碟、硬碟（不碰網路磁碟、光碟）
                            r = _ask("\\\\.\\" + L + ":")
                            if r:
                                info[L] = r
                    except Exception:
                        pass
        _info = info                                     # (只在問完之後才設，別的執行緒不會拿到一半的)
        return _info


def drive(path: str) -> str:
    d = os.path.splitdrive(os.path.abspath(path or ""))[0]
    return d[:1].upper() if d and d[0].isalpha() else ""


def disk_of(path: str) -> str:
    """Physical disk id of a folder ('' = unknown; a network path counts by itself)."""
    L = drive(path)
    if not L:
        return path[:2] if path else ""
    return (_load().get(L) or {}).get("disk", L)


def kind(path: str) -> str:
    """'SSD', 'HDD' or ''."""
    return ((_load().get(drive(path)) or {}).get("kind") or "").upper().replace("UNSPECIFIED", "")


def same_disk(a: str, b: str) -> bool:
    return bool(a and b) and disk_of(a) == disk_of(b)


def ssd_drives() -> list[str]:
    return [L + ":\\" for L, v in sorted(_load().items()) if (v.get("kind") or "").upper() == "SSD"]


def label(path: str) -> str:
    L = drive(path)
    v = _load().get(L) or {}
    k = (v.get("kind") or "").upper()
    return f"{L}: {'SSD' if k == 'SSD' else ('硬碟 HDD' if k == 'HDD' else '磁碟')}" if L else ""


def volume_label(root: str) -> str:
    if os.name != "nt":
        return ""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(261)
        if ctypes.windll.kernel32.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0):
            return buf.value
    except Exception:
        pass
    return ""


_INFO: dict = {}


def info(path: str) -> dict:
    """Drive facts (5 秒內同一顆硬碟重用：手機、電腦每幾秒都在問)."""
    import time
    k = drive(path) or path
    hit = _INFO.get(k)
    if hit and time.time() - hit[0] < 5:
        return dict(hit[1])
    import bgwork
    if bgwork.on_ui():                          # 畫面執行緒不等硬碟：先回舊的，背景去讀
        def _bg(path=path, k=k):
            _INFO[k] = (time.time(), _info_now(path))
        bgwork.later(("disk", k), _bg)
        if hit:
            return dict(hit[1])
        return {"drive": path, "kind": "", "model": "", "label": "", "total": 0, "free": 0}
    out = _info_now(path)
    _INFO[k] = (time.time(), out)
    return dict(out)


def _info_now(path: str) -> dict:
    """Drive facts for the folder pickers: {"drive", "kind", "model", "label", "total", "free"}."""
    import shutil
    L = drive(path)
    root = f"{L}:\\" if L else (path or "/")
    v = _load().get(L) or {}
    k = (v.get("kind") or "").upper()
    out = {"drive": root, "kind": k if k in ("SSD", "HDD") else "", "model": v.get("name") or "",
           "label": volume_label(root), "total": 0, "free": 0}
    try:
        du = shutil.disk_usage(root)
        out.update(total=du.total, free=du.free)
    except OSError:
        pass
    return out
