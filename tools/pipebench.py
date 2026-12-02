"""CI：量讀解碼畫面的管線（一般 vs 32 MB 大管線）每張要讀幾次、多快。只印結果，不影響發布."""
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import media  # noqa: E402

FF = sys.argv[1] if len(sys.argv) > 1 else "ffmpeg"
W, H, N = 3008, 3008, 60
size = W * H * 3 // 2
cmd = [FF, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate=30",
       "-frames:v", str(N), "-avioflags", "direct", "-f", "rawvideo", "-pix_fmt", "nv12", "-"]


def run(p):
    buf = bytearray(size)
    reads = frames = 0
    t = time.time()
    while True:
        v, got = memoryview(buf), 0
        while got < size:
            n = p.stdout.readinto(v[got:])
            if not n:
                break
            got += n
            reads += 1
        if got < size:
            break
        frames += 1
    p.wait()
    return frames, reads / max(1, frames), time.time() - t


a = run(subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0))
b = run(media.popen_bigpipe(cmd))
print(f"PIPEBENCH normal : {a[0]} frames, {a[1]:.1f} reads/frame, {a[2]:.2f}s")
print(f"PIPEBENCH bigpipe: {b[0]} frames, {b[1]:.1f} reads/frame, {b[2]:.2f}s")

# 送給壓縮器（stdin）：一般 vs 64 MB 大管線
OW, OH, NN = 5760, 2880, 40
fb = bytes(OW * OH * 3)                       # p010le 一張
ecmd = [FF, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "rawvideo", "-pix_fmt", "p010le", "-s", f"{OW}x{OH}",
        "-r", "30", "-i", "-", "-f", "null", "-"]
for name, mk in (("normal ", lambda: subprocess.Popen(ecmd, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)),
                 ("bigpipe", lambda: media.popen_bigpipe_in(ecmd))):
    p = mk()
    t = time.time()
    for _ in range(NN):
        p.stdin.write(fb)
    p.stdin.close()
    p.wait()
    print(f"PIPEBENCH stdin {name}: {NN} frames x {len(fb) >> 20} MB, {time.time() - t:.2f}s")

# 不同寫法比較（只用大管線）
base = [FF, "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate=30",
        "-frames:v", str(N)]
for label, extra in (("direct", ["-avioflags", "direct"]),
                     ("direct+blocksize", ["-avioflags", "direct", "-blocksize", str(1 << 25)]),
                     ("plain", []),
                     ("blocksize", ["-blocksize", str(1 << 25)]),
                     ("direct+pkt", ["-avioflags", "direct", "-flush_packets", "1"])):
    c = base + extra + ["-f", "rawvideo", "-pix_fmt", "nv12", "pipe:1"]
    try:
        r = run(media.popen_bigpipe(c))
        print(f"PIPEBENCH variant {label}: {r[0]} frames, {r[1]:.1f} reads/frame, {r[2]:.2f}s")
    except Exception as e:
        print(f"PIPEBENCH variant {label}: error {e}")

# 等管線裡有一大塊再讀（PeekNamedPipe）：Python 醒來的次數
if os.name == "nt":
    import ctypes
    import msvcrt
    k32 = ctypes.windll.kernel32
    for want in (1 << 20, 4 << 20, size):
        p = media.popen_bigpipe(cmd)
        h = msvcrt.get_osfhandle(p.stdout.fileno())
        av = ctypes.c_ulong()
        buf = bytearray(size)
        wakes = frames = 0
        t = time.time()
        while True:
            v, got = memoryview(buf), 0
            while got < size:
                wakes += 1
                k32.PeekNamedPipe(h, None, 0, None, ctypes.byref(av), None)
                need = min(want, size - got)
                if av.value < need and p.poll() is None:
                    time.sleep(0.002)
                    continue
                n = p.stdout.readinto(v[got:got + max(av.value, 1)] if av.value else v[got:])
                if not n:
                    break
                got += n
            if got < size:
                break
            frames += 1
        p.wait()
        print(f"PIPEBENCH peek {want >> 10} KB: {frames} frames, {wakes / max(1, frames):.1f} wakes/frame, {time.time() - t:.2f}s")

# 真的 FrameReader（CPU 解碼一個測試檔）
tmpd = os.path.join(os.environ.get("TEMP", "/tmp"), "fs_pb")
os.makedirs(tmpd, exist_ok=True)
mp = os.path.join(tmpd, "GPFR0001.MP4")
subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=3008x3008:rate=30",
                "-t", "4", "-c:v", "libx264", "-preset", "ultrafast", mp])
tl = media.timeline([mp])
t = time.time()
r = media.FrameReader(tl, 0, 100, raw=True, gpu=False, ring=True)
r.start()
k = 0
while True:
    it = r.q.get(timeout=60)
    if it is None:
        break
    k += 1
print(f"PIPEBENCH FrameReader: {k} frames, {r.n_reads / max(1, r.n_frames):.1f} reads/frame, {time.time() - t:.2f}s, error={r.error}")

# 壓縮器那邊讀 stdin：一般 vs -avioflags direct（量 ffmpeg 自己用了多少 CPU）
try:
    import psutil
except Exception:
    psutil = None
for label, pre in (("plain", []), ("direct", ["-avioflags", "direct"]), ("direct+bs", ["-avioflags", "direct", "-blocksize", str(1 << 26)])):
    c = [FF, "-hide_banner", "-loglevel", "error", "-nostdin", *pre, "-f", "rawvideo", "-pix_fmt", "p010le", "-s", f"{OW}x{OH}",
         "-r", "30", "-i", "-", "-f", "null", "-"]
    p = media.popen_bigpipe_in(c)
    t = time.time()
    try:
        pp = psutil.Process(p.pid) if psutil else None
        cpu = 0.0
        for _ in range(NN):
            p.stdin.write(fb)
            if pp:
                try:
                    ct = pp.cpu_times()
                    cpu = ct.user + ct.system
                except Exception:
                    pass
        p.stdin.close()
        p.wait()
        print(f"PIPEBENCH encin {label}: {time.time() - t:.2f}s, ffmpeg cpu ~{cpu:.2f}s, rc={p.returncode}")
    except Exception as e:
        print(f"PIPEBENCH encin {label}: error {e}")

# 輸出加色彩標記（-colorspace bt709 …）時，新版 ffmpeg 會不會偷偷插一個 CPU 轉換（auto_scale）？
# 壓縮器輸出 p010le 給 NVENC：用 rawvideo 代替 NVENC（雲端沒有 NVIDIA），看濾鏡圖
TAGS = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
for label, pre, post in (("no tags", [], []), ("out tags", [], TAGS), ("in+out tags", TAGS, TAGS)):
    c = [FF, "-hide_banner", "-v", "debug", "-nostdin", "-avioflags", "direct", *pre, "-f", "rawvideo", "-pix_fmt", "p010le",
         "-s", f"{OW}x{OH}", "-r", "30", "-i", "-", "-c:v", "rawvideo", "-pix_fmt", "p010le", *post, "-f", "null", "-"]
    try:
        p = subprocess.Popen(c, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        t = time.time()
        pp = psutil.Process(p.pid) if psutil else None
        cpu = 0.0
        import threading as _th
        errb = []
        _th.Thread(target=lambda: errb.append(p.stderr.read()), daemon=True).start()
        for _ in range(NN):
            p.stdin.write(fb)
            if pp:
                try:
                    ct = pp.cpu_times()
                    cpu = ct.user + ct.system
                except Exception:
                    pass
        p.stdin.close()
        p.wait()
        time.sleep(0.3)
        err = (errb[0] if errb else b"").decode(errors="replace")
        conv = [ln.strip()[-140:] for ln in err.splitlines() if "auto_scale" in ln and "->" in ln]
        print(f"PIPEBENCH colortags {label}: {time.time() - t:.2f}s, ffmpeg cpu ~{cpu:.2f}s, rc={p.returncode}, "
              f"auto_scale={'YES ' + conv[0] if conv else 'no'}")
    except Exception as e:
        print(f"PIPEBENCH colortags {label}: error {e}")
