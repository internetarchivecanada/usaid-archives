"""Tile covers (1200x630) for the USAID rebuilds, in the same layout as the DEC and ECD covers.

    python3 tools/make_covers.py <shots dir> <ddl pdf-thumbs dir> <out dir>

Images: screenshots of the rebuilt sites (headless Chrome, 1280 wide) and first pages of saved DDL files.
"""
import os, sys
from PIL import Image, ImageDraw, ImageFont

NAVY, BAND, BG, INK, GREY, RED = (2, 41, 108), (242, 239, 230), (253, 252, 247), (30, 30, 30), (87, 86, 84), (168, 18, 48)
SERIF = "/System/Library/Fonts/Supplemental/Georgia Bold.ttf"
SANS = "/System/Library/Fonts/Helvetica.ttc"


def font(path, size, index=0):
    return ImageFont.truetype(path, size, index=index)


def wrap(d, text, f, width):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + [cur]


def frame(im, w, h, top=0):
    """Fit an image to w x h: scale to width, crop from `top` (a fraction of the height), grey border."""
    im = im.convert("RGB")
    s = max(w / im.width, h / im.height)  # cover the frame without stretching
    im = im.resize((max(w, round(im.width * s)), max(h, round(im.height * s))), Image.LANCZOS)
    x = (im.width - w) // 2
    y = min(int(top * im.height), im.height - h)
    im = im.crop((x, y, x + w, y + h))
    out = Image.new("RGB", (w + 2, h + 2), (200, 200, 200))
    out.paste(im, (1, 1))
    return out


def cover(path, kicker, headline, sub, tiles, cols, footer_left, footer_red):
    W, H = 1200, 630
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, 14), fill=NAVY)
    d.rectangle((0, 14, W, 44), fill=BAND)
    d.line((0, 44, W, 44), fill=(225, 222, 212))
    fk, fh, fs, ff = font(SANS, 16, 1), font(SERIF, 42), font(SANS, 19), font(SANS, 16, 1)
    y = 82
    for line in wrap(d, kicker.upper(), fk, 330):
        d.text((56, y), line, font=fk, fill=GREY)
        y += 22
    y += 22
    for line in wrap(d, headline, fh, 340):
        d.text((56, y), line, font=fh, fill=INK)
        y += 54
    y += 10
    for line in wrap(d, sub, fs, 330):
        d.text((56, y), line, font=fs, fill=GREY)
        y += 30
    # image grid, right side: x 531..1152, y 83..524
    gx0, gx1, gy0, gy1, gap = 531, 1152, 83, 524, 8
    rows = (len(tiles) + cols - 1) // cols
    tw = (gx1 - gx0 - gap * (cols - 1)) // cols - 2
    th = (gy1 - gy0 - gap * (rows - 1)) // rows - 2
    for k, (img, top) in enumerate(tiles):
        x = gx0 + (k % cols) * (tw + 2 + gap)
        yy = gy0 + (k // cols) * (th + 2 + gap)
        im.paste(frame(Image.open(img), tw, th, top), (x, yy))
    d.rectangle((56, 555, 1152, 557), fill=NAVY)
    d.text((56, 577), footer_left, font=ff, fill=GREY)
    d.text((56 + d.textlength(footer_left, font=ff), 577), footer_red, font=ff, fill=RED)
    t = "INTERNET ARCHIVE"
    d.text((1152 - d.textlength(t, font=ff), 577), t, font=ff, fill=GREY)
    im.save(path, quality=88)


def main(shots, ddl, out):
    s = lambda n: os.path.join(shots, n)
    cover(os.path.join(out, "usaid-archives-cover.jpg"), "USAID archive editions",
          "USAID’s archived websites, rebuilt",
          "The 2012–2017 and 2017–2020 copies of usaid.gov that USAID kept online, offline since March 2025: every saved page and PDF",
          [(s("usaid-archives_2012-2017_.png"), 0.0), (s("usaid-archives_2017-2020_.png"), 0.0),
           (s("usaid-archives_2012-2017_ethiopia_malaria.png"), 0.0), (s("usaid-archives_2017-2020_news-information.png"), 0.0)],
          2, "2012-2017.USAID.GOV · 2017-2020.USAID.GOV · ", "OFFLINE SINCE MARCH 2025")
    picks = [l.strip() for l in open(os.path.join(ddl, "picks.txt")) if l.strip()]
    cover(os.path.join(out, "usaid-ddl-cover.jpg"), "Development Data Library",
          "USAID’s open data, rebuilt",
          "2,040 datasets from data.usaid.gov: 1,152 data tables and 2,652 files, with what was and was not saved",
          [(p, 0.0) for p in picks[:12]], 4, "DATA.USAID.GOV · ", "BEHIND A SIGN-IN PAGE SINCE FEB 1, 2025")
    cover(os.path.join(out, "usaid-www-cover.jpg"), "www.usaid.gov",
          "USAID’s website, rebuilt",
          "www.usaid.gov as it stood on January 19, 2025: every page, PDF and document the Wayback Machine saved",
          [(s("usaid-www_2025_.png"), 0.02), (s("usaid-www_2025_global-health.png"), 0.065),
           (s("usaid-www_2025_news-information_press-releases.png"), 0.065), (s("usaid-www_2025_where-we-work_africa.png"), 0.03)],
          2, "WWW.USAID.GOV · ", "HOMEPAGE REPLACED BY A STAFF NOTICE, FEB 2025")


if __name__ == "__main__":
    main(*sys.argv[1:4])
