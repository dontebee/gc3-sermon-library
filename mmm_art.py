"""Monday Morning Manna episode art: branded, no photo.

PD, Dec 15 2026, after the photo thumbnails: "Let's do the branded art."
One look for every episode, in GC3's colours: a deep night-blue sky with a
warm orange-gold morning glow, the GC3 mark, MONDAY MORNING MANNA above, the
episode title huge and bold as the main thing, and the date small below.

Two sizes from the same design:
  wide    1280 x 720   episode pictures on mygc3.church/manna
  square  3000 x 3000  podcast show art (title "Monday Morning Manna") and
                       square episode art

Everything is drawn at twice the size and scaled down, so edges stay crisp.
Free and local: Pillow, plus cairosvg for the GC3 mark.

  python mmm_art.py --sample --out ./art           Dec 14 sample, both sizes
  python mmm_art.py --title "WHO'S REPORT WILL YOU BELIEVE" --date 2026-12-14 --out ./art
  python mmm_art.py --show --out ./art             the 3000 x 3000 show art
"""
import argparse
import datetime
import io
import os

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_TITLE = os.path.join(HERE, "assets", "fonts", "NHUnica-Black.otf")
FONT_LABEL = os.path.join(HERE, "assets", "fonts", "NHGDisplay-Bold.otf")
FONT_SMALL = os.path.join(HERE, "assets", "fonts", "NHUnica-Regular.otf")
MARK_SVG = os.path.join(HERE, "assets", "brand", "gc3-mark.svg")

NIGHT = (9, 13, 28)          # top of the sky
NAVY = (26, 36, 70)          # GC3 navy, darkened
ORANGE = (217, 70, 6)        # GC3 orange (#d94606)
GOLD = (240, 170, 70)        # morning gold
WHITE = (255, 255, 255)
MUTED = (196, 202, 220)


def _mark(size_px, colour):
    """The GC3 mark as a single-colour RGBA image."""
    import cairosvg
    png = cairosvg.svg2png(url=MARK_SVG, output_width=size_px, output_height=size_px)
    m = Image.open(io.BytesIO(png)).convert("RGBA")
    alpha = m.split()[-1]
    solid = Image.new("RGBA", m.size, colour + (255,))
    solid.putalpha(alpha)
    return solid


def _sky(w, h, glow_xy, glow_r):
    """Night blue fading down to navy, with a warm morning glow."""
    top = Image.new("RGB", (1, h))
    for y in range(h):
        t = y / max(1, h - 1)
        top.putpixel((0, y), tuple(int(NIGHT[i] + (NAVY[i] - NIGHT[i]) * t) for i in range(3)))
    img = top.resize((w, h)).convert("RGBA")
    # Glow: orange core, gold halo, very soft.
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    cx, cy = glow_xy
    for r, col, a in ((glow_r * 1.0, ORANGE, 210), (glow_r * 0.58, (245, 120, 30), 200), (glow_r * 0.32, GOLD, 200), (glow_r * 0.14, (255, 225, 170), 190)):
        g.ellipse((cx - r, cy - r, cx + r, cy + r), fill=col + (a,))
    glow = glow.filter(ImageFilter.GaussianBlur(glow_r * 0.38))
    img = Image.alpha_composite(img, glow)
    # A fine grain so the gradient never bands.
    noise = Image.effect_noise((w // 2, h // 2), 18).resize((w, h)).convert("L")
    grain = Image.merge("RGBA", (noise, noise, noise, Image.new("L", (w, h), 10)))
    return Image.alpha_composite(img, grain)


def _fit_title(draw, words, max_w, max_h, max_lines, top_size):
    """Biggest size, fewest lines, that fits the box. Returns (lines, font)."""
    parts = words.split()
    best = None
    for n in range(1, min(max_lines, len(parts)) + 1):
        # Every way to cut the words into n lines, keeping order.
        def cuts(i, k):
            if k == 1:
                yield [" ".join(parts[i:])]
                return
            for j in range(i + 1, len(parts) - k + 2):
                for rest in cuts(j, k - 1):
                    yield [" ".join(parts[i:j])] + rest
        for lines in cuts(0, n):
            lo, hi = 20, top_size
            while lo < hi:  # largest size where these lines fit
                mid = (lo + hi + 1) // 2
                f = ImageFont.truetype(FONT_TITLE, mid)
                wmax = max(draw.textbbox((0, 0), ln, font=f)[2] for ln in lines)
                hsum = int(mid * 0.92) * len(lines)
                if wmax <= max_w and hsum <= max_h:
                    lo = mid
                else:
                    hi = mid - 1
            if not best or lo > best[1] * 1.08 or (lo >= best[1] * 0.97 and len(lines) < len(best[0])):
                best = (lines, lo)
    lines, size = best
    return lines, ImageFont.truetype(FONT_TITLE, size)


def _spaced(draw, xy, text, font, fill, tracking):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textbbox((0, 0), ch, font=font)[2] + tracking
    return x


def render(title, date=None, square=False, show=False):
    """One picture. square: 3000 x 3000, else 1280 x 720. Drawn at 2x, then scaled."""
    out_w, out_h = (3000, 3000) if square else (1280, 720)
    S = 2 if not square else 1          # 3000 is already plenty; 1280 x 720 is drawn at 2560 x 1440
    w, h = out_w * S, out_h * S
    u = w / 1280 if not square else w / 1000   # one design unit

    glow = (int(w * 0.90), int(h * 1.08)) if not square else (int(w * 0.82), int(h * 1.02))
    img = _sky(w, h, glow, int((h if not square else w) * 0.80))

    # The GC3 mark, large and faint, off the right edge: texture, not a logo.
    big = _mark(int(h * 1.15) if not square else int(w * 0.95), (255, 236, 210))
    big.putalpha(big.split()[-1].point(lambda v: int(v * 0.10)))
    img.alpha_composite(big, (int(w - big.width * 0.78), int((h - big.height) * 0.5)))

    d = ImageDraw.Draw(img)
    pad = int(72 * u) if not square else int(80 * u)

    # Top: the mark and the show name.
    mark_px = int(64 * u) if not square else int(70 * u)
    img.alpha_composite(_mark(mark_px, ORANGE), (pad, pad))
    label = ImageFont.truetype(FONT_LABEL, int(26 * u) if not square else int(30 * u))
    lx = pad + mark_px + int(20 * u)
    ly = pad + (mark_px - label.size) // 2 - int(2 * u)
    _spaced(d, (lx, ly), "A PODCAST FOR LEADERS" if show else "MONDAY MORNING MANNA", label, WHITE, int(5 * u))

    # Middle: the title, huge, left aligned.
    words = title.upper().strip()
    if square:
        box_w, box_h = w - 2 * pad, int(h * 0.50)
        lines, font = _fit_title(d, words, box_w, box_h, 4, int(260 * u))
    else:
        box_w, box_h = int(w * 0.84), int(h * 0.50)
        lines, font = _fit_title(d, words, box_w, box_h, 3, int(210 * u))
    lead = int(font.size * 0.90)
    block = lead * len(lines)
    top = int(h * 0.52 - block / 2) if not square else int(h * 0.50 - block / 2)
    # Orange rule above the title.
    d.rectangle((pad, top - int(34 * u), pad + int(120 * u), top - int(24 * u)), fill=ORANGE)
    y = top
    for ln in lines:
        bb = d.textbbox((0, 0), ln, font=font)
        d.text((pad - bb[0], y - bb[1]), ln, font=font, fill=WHITE)
        y += lead

    # Bottom: who and when, small.
    small = ImageFont.truetype(FONT_SMALL, int(24 * u) if not square else int(30 * u))
    by = h - pad - small.size
    who = "with Pastor Donte Banks"
    d.text((pad, by), who, font=small, fill=MUTED)
    if date:
        dt = date if isinstance(date, datetime.date) else datetime.date.fromisoformat(str(date))
        when = dt.strftime("%B %-d, %Y") if os.name != "nt" else dt.strftime("%B %#d, %Y")
        ww = d.textbbox((0, 0), when, font=small)[2]
        d.text((w - pad - ww, by), when, font=small, fill=MUTED)
    elif show:
        tag = "GODCHASERS CHURCH"
        tw = d.textbbox((0, 0), tag, font=small)[2]
        d.text((w - pad - tw, by), tag, font=small, fill=MUTED)

    out = img.convert("RGB")
    if S != 1:
        out = out.resize((out_w, out_h), Image.LANCZOS)
    return out


def render_show():
    """The 3000 x 3000 show art, drawn to read as a tiny tile.

    PD, Dec 15 2026, looking at Apple Podcasts: "even the thumbnails don't show
    up". In Apple and Spotify the square show art is what people see, often at
    the size of a thumbnail. So it carries three things only: the GC3 mark, the
    show name filling the square, and PD's name big enough to read small.
    """
    w = h = 3000
    img = _sky(w, h, (int(w * 0.80), int(h * 1.00)), int(w * 0.86))
    big = _mark(int(w * 0.95), (255, 236, 210))
    big.putalpha(big.split()[-1].point(lambda v: int(v * 0.08)))
    img.alpha_composite(big, (int(w - big.width * 0.70), int((h - big.height) * 0.42)))
    d = ImageDraw.Draw(img)
    pad = int(w * 0.075)

    mark_px = int(w * 0.13)
    img.alpha_composite(_mark(mark_px, ORANGE), (pad, pad))

    # One size for all three lines, set by the widest word, so the name fills the square.
    lines = ["MONDAY", "MORNING", "MANNA"]
    lo, hi = 100, 1200
    while lo < hi:
        mid = (lo + hi + 1) // 2
        f = ImageFont.truetype(FONT_TITLE, mid)
        if max(d.textbbox((0, 0), ln, font=f)[2] - d.textbbox((0, 0), ln, font=f)[0] for ln in lines) <= w - 2 * pad:
            lo = mid
        else:
            hi = mid - 1
    font = ImageFont.truetype(FONT_TITLE, lo)
    cap = d.textbbox((0, 0), "M", font=font)
    cap_h = cap[3] - cap[1]
    gap = int(cap_h * 0.20)
    block = cap_h * 3 + gap * 2
    y = int(h * 0.53 - block / 2)
    for i, ln in enumerate(lines):
        bb = d.textbbox((0, 0), ln, font=font)
        d.text((pad - bb[0], y - bb[1]), ln, font=font, fill=GOLD if ln == "MANNA" else WHITE)
        y += cap_h + gap

    # PD's name, letter-spaced, big enough to read on a phone's list.
    name = ImageFont.truetype(FONT_LABEL, int(h * 0.058))
    ny = h - pad - name.size
    d.rectangle((pad, ny - int(h * 0.035), pad + int(w * 0.10), ny - int(h * 0.024)), fill=ORANGE)
    _spaced(d, (pad, ny), "PASTOR DONTE BANKS", name, WHITE, int(w * 0.006))
    return img.convert("RGB")


def save(img, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if path.lower().endswith(".png"):
        img.save(path, optimize=True)
    else:
        img.save(path, "JPEG", quality=95, subsampling=0, optimize=True, progressive=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--title")
    ap.add_argument("--date")
    ap.add_argument("--out", default=".")
    ap.add_argument("--sample", action="store_true", help="the Dec 14 sample, wide and square")
    ap.add_argument("--show", action="store_true", help="the 3000 x 3000 show art")
    a = ap.parse_args()
    if a.sample:
        a.title, a.date = "WHO'S REPORT WILL YOU BELIEVE", "2026-12-14"
    if a.show:
        save(render_show(), os.path.join(a.out, "mmm-show-art-3000.png"))
        print("saved", os.path.join(a.out, "mmm-show-art-3000.png"))
    if a.title:
        stem = f"{a.date or 'undated'}-art"
        save(render(a.title, a.date), os.path.join(a.out, f"{stem}-wide.jpg"))
        save(render(a.title, a.date, square=True), os.path.join(a.out, f"{stem}-square.jpg"))
        print("saved", stem, "wide and square in", a.out)


if __name__ == "__main__":
    main()
