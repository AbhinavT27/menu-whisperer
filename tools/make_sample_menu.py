#!/usr/bin/env python3
"""Draw samples/taco-comet-diner.png from samples/taco-comet-diner.txt: a made-up diner menu, like a phone photo
of the table menu, for the photo demo. The text file is the exact transcription. Needs Pillow."""
import re
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = "/usr/share/fonts/truetype/dejavu/"
f_title = ImageFont.truetype(FONT + "DejaVuSerif-Bold.ttf", 54)
f_tag = ImageFont.truetype(FONT + "DejaVuSerif.ttf", 22)
f_head = ImageFont.truetype(FONT + "DejaVuSans-Bold.ttf", 26)
f_note = ImageFont.truetype(FONT + "DejaVuSans.ttf", 16)
f_item = ImageFont.truetype(FONT + "DejaVuSans-Bold.ttf", 19)
f_desc = ImageFont.truetype(FONT + "DejaVuSans.ttf", 15)

PAPER, INK, RED, MUTED, TEAL = (252, 246, 232), (40, 30, 24), (176, 52, 36), (110, 96, 84), (24, 112, 110)


def parse(text):
    lines = [l.rstrip() for l in text.splitlines()]
    title, tagline = lines[0], lines[1]
    sections, fine, cur = [], [], None
    for l in lines[2:]:
        if not l.strip():
            continue
        if re.search(r"gratuity", l, re.I):
            fine.append(l)
            continue
        m = re.match(r"^([A-Z][A-Z &]+)(?:\s*\((.*)\))?$", l)
        if m:
            cur = {"name": m.group(1).strip(), "note": m.group(2), "items": []}
            sections.append(cur)
            continue
        m = re.match(r"^(.*?\S)\s{2,}(\S.*)$", l)
        if m:
            cur["items"].append({"name": m.group(1), "price": m.group(2), "desc": ""})
        else:
            cur["items"][-1]["desc"] = l
    return title, tagline, sections, fine


def wrap(d, text, font, width):
    words, out, line = text.split(), [], ""
    for w in words:
        t = (line + " " + w).strip()
        if d.textlength(t, font=font) <= width:
            line = t
        else:
            out.append(line)
            line = w
    if line:
        out.append(line)
    return out


def main():
    title, tagline, sections, fine = parse((ROOT / "samples" / "taco-comet-diner.txt").read_text())
    W, H, M, GAP = 1400, 1250, 60, 50
    colw = (W - 2 * M - GAP) // 2
    img = Image.new("RGB", (W, H), PAPER)
    d = ImageDraw.Draw(img)
    d.rectangle([18, 18, W - 18, H - 18], outline=RED, width=4)
    d.rectangle([28, 28, W - 28, H - 28], outline=RED, width=1)
    tw = d.textlength(title, font=f_title)
    d.text(((W - tw) / 2, 54), title, font=f_title, fill=RED)
    gw = d.textlength(tagline, font=f_tag)
    d.text(((W - gw) / 2, 124), tagline, font=f_tag, fill=TEAL)
    cols = [[sections[0], sections[1]], [sections[2], sections[3], sections[4]]]
    for ci, col in enumerate(cols):
        x, y = M + ci * (colw + GAP), 190
        for sec in col:
            d.text((x, y), sec["name"], font=f_head, fill=RED)
            y += 34
            if sec["note"]:
                d.text((x, y), sec["note"], font=f_note, fill=MUTED)
                y += 24
            d.line([x, y, x + colw, y], fill=RED, width=2)
            y += 12
            for it in sec["items"]:
                name = it["name"].replace("🌶", "").strip()
                d.text((x, y), name, font=f_item, fill=INK)
                nx = x + d.textlength(name, font=f_item)
                if "🌶" in it["name"]:
                    d.ellipse([nx + 8, y + 5, nx + 20, y + 17], fill=RED)
                    nx += 24
                pw = d.textlength(it["price"], font=f_item)
                px = x + colw - pw
                dot = nx + 10
                while dot < px - 10:
                    d.text((dot, y), ".", font=f_desc, fill=MUTED)
                    dot += 9
                d.text((px, y), it["price"], font=f_item, fill=INK)
                y += 26
                if it["desc"]:
                    for part in wrap(d, it["desc"], f_desc, colw - 20):
                        d.text((x + 10, y), part, font=f_desc, fill=MUTED)
                        y += 20
                y += 8
            y += 22
    fine = fine + ["● = spicy"]
    for i, l in enumerate(fine):
        fw = d.textlength(l, font=f_note)
        d.text(((W - fw) / 2, H - 90 + i * 24), l, font=f_note, fill=MUTED)
    img = img.rotate(-1.2, resample=Image.BICUBIC, expand=False, fillcolor=(222, 214, 198))
    out = ROOT / "samples" / "taco-comet-diner.png"
    img.save(out)
    print(out)


if __name__ == "__main__":
    main()
