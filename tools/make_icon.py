"""畫 FusionStitch 電腦版圖示（043「FS 字母・玻璃」＋ 下面「MAIN」），輸出 app/appicon.py 和 app/FusionStitch.ico.

跑法：python tools/make_icon.py [--preview out.png] [--no-main]
（只用 Pillow；手機版圖示 webicons.py 不動）
"""
from __future__ import annotations

import base64
import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
S = 1024                                   # 先畫大張再縮
FONT_FS = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
FONT_MAIN = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"


def _lerp(a, b, t):
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(len(a)))


def render(main: bool = True) -> Image.Image:
    m = int(S * 0.02)                      # 外邊留一點
    r = int(S * 0.19)                      # 圓角
    box = (m, m, S - m, S - m)

    # 底：左上暗、右下亮的藍色斜向漸層
    bg = Image.new("RGBA", (S, S))
    px = bg.load()
    c0, c1 = (14, 44, 70), (20, 78, 110)
    for y in range(S):
        for x in range(0, S, 4):
            c = _lerp(c0, c1, min(1.0, max(0.0, (x * 0.45 + y * 0.55) / S)))
            for k in range(4):
                px[x + k, y] = c + (255,)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, r, fill=255)

    # 玻璃反光：上半部一大片淡白（下緣是往下彎的弧）
    gl = Image.new("L", (S, S), 0)
    ImageDraw.Draw(gl).ellipse((-int(S * 0.55), -int(S * 1.05), int(S * 1.55), int(S * 0.45)), fill=40)
    gl = gl.filter(ImageFilter.GaussianBlur(S * 0.004))
    white = Image.new("RGBA", (S, S), (255, 255, 255, 255))
    bg = Image.composite(white, bg, gl)

    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(bg, (0, 0), mask)

    # FS 兩個字（F 淺藍、S 亮藍），帶一點陰影
    fs_size = int(S * (0.36 if main else 0.42))
    font = ImageFont.truetype(FONT_FS, fs_size)
    d0 = ImageDraw.Draw(out)
    wF = d0.textlength("F", font=font)
    wS = d0.textlength("S", font=font)
    gap = -fs_size * 0.07                  # S 稍微壓到 F（跟原本 043 一樣）
    tw = wF + gap + wS
    asc, desc = font.getmetrics()
    bb = font.getbbox("FS")
    th = bb[3] - bb[1]
    cy = S * (0.39 if main else 0.50)
    x0 = (S - tw) / 2
    y0 = cy - th / 2 - bb[1]

    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ds = ImageDraw.Draw(sh)
    off = S * 0.012
    ds.text((x0 + off, y0 + off * 1.4), "F", font=font, fill=(4, 18, 30, 150))
    ds.text((x0 + wF + gap + off, y0 + off * 1.4), "S", font=font, fill=(4, 18, 30, 150))
    sh = sh.filter(ImageFilter.GaussianBlur(S * 0.012))
    out = Image.alpha_composite(out, sh)
    d = ImageDraw.Draw(out)
    d.text((x0, y0), "F", font=font, fill=(191, 233, 255, 255))
    d.text((x0 + wF + gap, y0), "S", font=font, fill=(104, 208, 255, 255))

    if main:                               # 「MAIN」：學另一個程式的主程式圖示（白色粗體、在下面）
        mf = ImageFont.truetype(FONT_MAIN, int(S * 0.20))
        mb = mf.getbbox("MAIN")
        mw, mh = mb[2] - mb[0], mb[3] - mb[1]
        mx = (S - mw) / 2 - mb[0]
        my = S * 0.77 - mh / 2 - mb[1]
        sh2 = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(sh2).text((mx + off * 0.6, my + off), "MAIN", font=mf, fill=(4, 18, 30, 140))
        out = Image.alpha_composite(out, sh2.filter(ImageFilter.GaussianBlur(S * 0.008)))
        ImageDraw.Draw(out).text((mx, my), "MAIN", font=mf, fill=(236, 241, 248, 255))
    return out


SIZES = [16, 24, 32, 48, 64, 128, 256, 512]


def main():
    args = sys.argv[1:]
    with_main = "--no-main" not in args
    big = render(with_main)
    if "--preview" in args:
        big.resize((512, 512), Image.LANCZOS).save(args[args.index("--preview") + 1])
        return
    pngs = {}
    for s in SIZES:
        im = big.resize((s, s), Image.LANCZOS)
        if s <= 32:                         # 小尺寸補一點銳利度
            im = im.filter(ImageFilter.UnsharpMask(radius=0.6, percent=60, threshold=0))
        b = io.BytesIO()
        im.save(b, "PNG", optimize=True)
        pngs[s] = base64.b64encode(b.getvalue()).decode()
    src = ['"""FusionStitch app icon (design 043「FS 字母・玻璃」＋MAIN, 主程式), PNG at every size, base64.',
           '由 tools/make_icon.py 產生；手機版圖示在 webicons.py（不一樣、不要改）."""', "PNG = {"]
    src += [f'    {s}: "{pngs[s]}",' for s in SIZES]
    src += ["}", ""]
    (ROOT / "app" / "appicon.py").write_text("\n".join(src), encoding="utf-8")
    big.resize((256, 256), Image.LANCZOS).save(ROOT / "app" / "FusionStitch.ico",
                                               sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
    print("icon written")


if __name__ == "__main__":
    main()
