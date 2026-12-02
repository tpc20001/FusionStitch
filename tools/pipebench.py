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
