"""Render a demo transcript (output of scripts/demo.sh) as a terminal-style GIF.

    python scripts/render_gif.py demo.txt docs/demo.gif

The GIF is a replay of real output, typed out line by line; nothing is mocked.
"""
import sys
import textwrap

from PIL import Image, ImageDraw, ImageFont

COLS, ROWS, SIZE = 110, 30, 15
BG, FG, CMD, NOTE, ERR = "#0d1117", "#c9d1d9", "#7ee787", "#8b949e", "#ff7b72"


def font():
    for name in ("DejaVuSansMono.ttf", "consola.ttf", "Menlo.ttc"):
        try:
            return ImageFont.truetype(name, SIZE)
        except OSError:
            pass
    return ImageFont.load_default()


def main(src, dst):
    lines = []
    for raw in open(src, encoding="utf-8").read().splitlines():
        lines += textwrap.wrap(raw, COLS, subsequent_indent="    ") or [""]
    f = font()
    cw, ch = f.getbbox("M")[2], SIZE + 5
    frames, durations = [], []
    for n in range(1, len(lines) + 1):
        img = Image.new("RGB", (cw * COLS + 30, ch * ROWS + 30), BG)
        d = ImageDraw.Draw(img)
        for row, text in enumerate(lines[max(0, n - ROWS):n]):  # scroll like a terminal
            color = CMD if text.startswith("$") else NOTE if text.startswith("#") else ERR if "ERROR" in text else FG
            d.text((15, 15 + row * ch), text, font=f, fill=color)
        frames.append(img)
        last = lines[n - 1]
        durations.append(1400 if last.startswith("#") else 900 if last.startswith("$") else 220)
    durations[-1] = 5000
    frames[0].save(dst, save_all=True, append_images=frames[1:], duration=durations, loop=0, optimize=True)
    print(f"{dst}: {len(frames)} frames, {sum(durations) / 1000:.0f}s")


if __name__ == "__main__":
    main(*sys.argv[1:3])
