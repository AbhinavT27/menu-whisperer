#!/usr/bin/env python3
"""Build assets/demo.gif from the real demo run (samples/taco-comet-diner.png -> tests/runs/demo.md). Needs Pillow."""
import re
import textwrap
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
W, H, PAD = 900, 560, 26
BG, INK, HEAD, RED, GREEN, MUTED = (252, 247, 238), (36, 30, 26), (176, 52, 36), (176, 52, 36), (24, 112, 90), (118, 108, 100)
SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
f, fb, fh, fs = (ImageFont.truetype(SANS, 18), ImageFont.truetype(BOLD, 18), ImageFont.truetype(BOLD, 24), ImageFont.truetype(SANS, 14))
PILL = "Menu Whisperer  |  menu photo in, the right order out"
MESSAGE = "\"$25, vegetarian, what should I get?\""


def clean(s):
    s = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]", "", s)
    return s.replace("**", "").replace("*", "").replace("`", "").strip()


def base(title):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 46], fill=HEAD)
    d.text((PAD, 12), PILL, font=fb, fill=(255, 255, 255))
    if title:
        d.text((PAD, 60), title, font=fh, fill=HEAD)
    return im, d


def text_frame(title, lines, foot="Made-up sample data. Real run of the skill."):
    im, d = base(title)
    y = 104
    for color, bold, text in lines:
        for i, part in enumerate(textwrap.wrap(clean(text), 78) or [""]):
            if y > H - 50:
                break
            d.text((PAD, y), part, font=fb if bold and i == 0 else f, fill=color)
            y += 24
        y += 6
    d.text((PAD, H - 28), foot, font=fs, fill=MUTED)
    return im


def section(run, emoji):
    m = re.search(rf"^[#>*_\s]*{emoji}[^\n]*\n(.*?)(?=^[#>*_\s]*(?:🍽|💸|🪤|🙋|🔁)|\Z)", run, re.S | re.M)
    return [l for l in (m.group(1).strip().splitlines() if m else []) if l.strip()]


def main():
    run = (ROOT / "tests" / "runs" / "demo.md").read_text()
    im, d = base(None)
    photo = Image.open(ROOT / "samples" / "taco-comet-diner.png").convert("RGB")
    photo.thumbnail((W - 2 * PAD, H - 110))
    im.paste(photo, ((W - photo.width) // 2, 54))
    d.text((PAD, H - 36), MESSAGE, font=fb, fill=INK)
    frames, dur = [im], [3800]
    order, math = section(run, "🍽"), section(run, "💸")
    frames.append(text_frame("Order this", [(INK, False, l) for l in order] + [(GREEN, True, l) for l in math]))
    dur.append(7000)
    frames.append(text_frame("Traps", [(RED if i == 0 else INK, False, l) for i, l in enumerate(section(run, "🪤"))]))
    dur.append(6500)
    frames.append(text_frame("Ask your server, and two backups",
                             [(INK, False, l) for l in section(run, "🙋")] + [(MUTED, False, "")] + [(INK, False, l) for l in section(run, "🔁")]))
    dur.append(7000)
    out = ROOT / "assets" / "demo.gif"
    out.parent.mkdir(exist_ok=True)
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=dur, loop=0, optimize=True)
    frames[1].save(ROOT / "assets" / "demo-order-frame.png")
    print(out, out.stat().st_size)


if __name__ == "__main__":
    main()
