"""CI：CPU 路徑完整轉一支小的假 Fusion 影片（建素材 → run_video → 檢查成品長度），抓 jobs.py 的錯."""
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FF = sys.argv[1] if len(sys.argv) > 1 else "ffmpeg"
tmp = Path(tempfile.mkdtemp(prefix="fs_e2e_"))
os.environ["FUSIONSTITCH_PACKAGE"] = str(tmp / "pkg")
sys.path.insert(0, str(ROOT / "app"))
src = tmp / "20261203" / "100GFRNT"
srcb = tmp / "20261203" / "100GBACK"
src.mkdir(parents=True)
srcb.mkdir(parents=True)
W, SEC = 320, 1
for d, name, pat in ((src, "GPFR0001.MP4", "testsrc2"), (srcb, "GPBK0001.MP4", "smptehdbars")):
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"{pat}=size={W}x{W}:rate=30", "-f", "lavfi",
                    "-i", "sine=f=440:r=48000", "-t", str(SEC), "-pix_fmt", "yuvj420p", "-c:v", "libx264", "-g", "15",
                    "-c:a", "aac", "-shortest", str(d / name)], check=True)
import core  # noqa: E402
import ffm  # noqa: E402
if os.path.exists(FF):
    ffm.FFMPEG = FF
    ffm.FFPROBE = str(Path(FF).with_name("ffprobe" + Path(FF).suffix))
import clips  # noqa: E402
import jobs  # noqa: E402

ok = True
try:
    cs = [c for c in clips.scan(str(tmp / "20261203")) if c["kind"] == "video"]
    assert cs, "scan found nothing"
    c = cs[0]
    c["folder"] = str(tmp / "20261203")
    out = tmp / "out" / "e2e_GP0001_test.mp4"
    out.parent.mkdir()
    core.set_cfg("auto_tone_all", False)
    core.set_cfg("auto_align", False)
    core.set_cfg("parallel_segments", 2)
    j = jobs.Job(1, c, {"engine": "cpu", "preset": "youtube", "audio": True, "output": str(out)}, status="running")
    t = time.time()
    jobs.run_video(j)
    info = ffm.probe(j.output)
    print(f"E2E output {j.output} {info.get('width')}x{info.get('height')} {float(info.get('duration') or 0):.2f}s "
          f"in {time.time() - t:.1f}s", flush=True)
    if abs(float(info.get("duration") or 0) - SEC) > 0.6:
        ok = False
        print("E2E duration mismatch", flush=True)
except Exception:
    ok = False
    traceback.print_exc()
log = Path(core.LOG_DIR) / "job_log.txt"
if log.exists():
    print("".join(log.read_text(encoding="utf-8", errors="replace").splitlines(True)[-15:]))
print("E2E", "OK" if ok else "FAILED", flush=True)
os._exit(0 if ok else 1)
