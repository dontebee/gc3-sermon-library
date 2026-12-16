"""Monday Morning Manna art in the MMM Graphics Pack theme.

PD, Dec 15 2026: "We made Monday Manna labels together. That's what the
original theme is." The theme is the "Monday Morning Manna Graphics Pack"
canvas PD made with Claude: a sunrise sky (night blue to plum to ember), a
glowing sun, PD's cut-out photo, "Manna" in gold italic Fraunces and
MONDAY MORNING in condensed black Archivo. No grain: PD, Dec 16 2026, "I want that gone."

PD also asked that "the primary mana artwork with me on it should be the
show artwork", so the show art is the pack's square post rebuilt at
3000 x 3000, and tuned to read as a small tile in Apple and Spotify: the
three things that survive at thumbnail size are "Manna", MONDAY MORNING
and his face. Episode art follows the pack's replay thumbnail.

Text sits behind PD, never over his face.

  python mmm_pack_art.py --show --out ./art
  python mmm_pack_art.py --show --upload        the cover into podcast/mmm/show-art-3000.jpg
  python mmm_pack_art.py --title "Who's Report Will You Believe" --date 2026-12-14 --out ./art
  python mmm_pack_art.py --episodes --out ./art     every MMM's art, saved for a look
  python mmm_pack_art.py --episodes --upload        every MMM's art into podcast/mmm/art/

PD, Dec 16 2026: "Yes, make all 24". Every MMM gets two pictures: a 3000 x 3000
square (the feed's episode art, which Apple and Spotify show) and a 1280 x 720
wide one (the pack's replay thumbnail). The Monday pull makes them for each
new MMM. podcast_art records what was made, and the feed reads it.
"""
import re
import argparse
import datetime
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
PACK = os.path.join(HERE, "assets", "pack")
ARCHIVO = os.path.join(PACK, "Archivo-wdth.ttf")
FRAUNCES_IT = os.path.join(PACK, "Fraunces-Italic-opsz.ttf")
PD = os.path.join(PACK, "pd-cutout.png")
GRAIN = os.path.join(PACK, "grain.png")

CREAM = (255, 246, 234)          # #FFF6EA
ACCENT = (242, 162, 74)          # #F2A24A
GOLD = [(0.0, (255, 244, 221)), (0.52, (247, 200, 120)), (1.0, (232, 137, 62))]


def hexrgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def archivo(size, weight=900, width=75):
    f = ImageFont.truetype(ARCHIVO, int(size))
    f.set_variation_by_axes([weight, width])
    return f


def fraunces_it(size, weight=300, opsz=144):
    f = ImageFont.truetype(FRAUNCES_IT, int(size))
    f.set_variation_by_axes([opsz, weight])
    return f


def _ramp(stops, t):
    """Colour at t on a list of (pos, rgb) stops; t is an array."""
    out = np.zeros(t.shape + (3,), np.float32)
    for (p0, c0), (p1, c1) in zip(stops, stops[1:]):
        m = (t >= p0) & (t <= p1)
        k = ((t - p0) / max(p1 - p0, 1e-6))[m][:, None]
        out[m] = np.array(c0) * (1 - k) + np.array(c1) * k
    out[t < stops[0][0]] = stops[0][1]
    out[t > stops[-1][0]] = stops[-1][1]
    return out


def linear_bg(w, h, stops, angle_deg):
    """CSS linear-gradient(angle, ...)."""
    a = np.deg2rad(angle_deg)
    dx, dy = np.sin(a), -np.cos(a)
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = (w - 1) / 2, (h - 1) / 2
    half = abs(w / 2 * dx) + abs(h / 2 * dy)
    t = ((xs - cx) * dx + (ys - cy) * dy) / (2 * half) + 0.5
    return _ramp(stops, np.clip(t, 0, 1))


def radial(base, cx, cy, r, stops, alpha_stops):
    """Paint a radial gradient circle (colour stops + alpha stops) over base (float HxWx3)."""
    h, w = base.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2) / r
    col = _ramp(stops, np.clip(d, 0, 1))
    al = _ramp([(p, (a, a, a)) for p, a in alpha_stops], np.clip(d, 0, 1))[..., :1]
    al[d > 1] = 0
    return base * (1 - al) + col * al


def sun(base, cx, cy, r, accent):
    """The pack's sun: radial-gradient(circle at 50% 30%, #FFF1CF, accent 45%, #C8502A) + glow."""
    h, w = base.shape[:2]
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    # glow (box-shadow 0 0 120px rgba(242,162,74,.45)), scaled with r
    d = np.sqrt((xs - cx) ** 2 + (ys - cy) ** 2)
    g = np.clip(1 - (d - r) / (r * 0.55), 0, 1) ** 2 * 0.45
    g[d < r] = 0
    base = base * (1 - g[..., None]) + np.array(accent, np.float32) * g[..., None]
    # disc, gradient centred at 30% from the top of the circle
    fx, fy = cx, cy - r + 0.6 * r
    far = np.sqrt((xs - fx) ** 2 + (ys - fy) ** 2) / (r * 1.4)
    col = _ramp([(0, hexrgb("FFF1CF")), (0.45, accent), (1, hexrgb("C8502A"))], np.clip(far, 0, 1))
    inside = (d <= r)[..., None].astype(np.float32)
    edge = np.clip(r - d + 1, 0, 1)[..., None]  # 1px antialias
    m = inside * edge + (1 - inside) * 0
    m = np.clip(np.maximum(m, edge * (d <= r + 1)[..., None]), 0, 1)
    return base * (1 - m) + col * m


def overlay_grain(img, scale, opacity=0.6):
    """No grain. PD, Dec 16 2026, on the pack's grain: "it used to be a clean picture...
    it's like dust or whatever... I want that gone." (It was also applied far
    stronger than the pack's, which shows its grain at 18%.) What is left is an
    invisible dither, one shade at most, so the sky's gradient keeps no bands."""
    a = np.asarray(img.convert("RGB"), np.float32)
    rng = np.random.default_rng(7)
    a = a + rng.uniform(-0.5, 0.5, a.shape[:2])[..., None]
    return Image.fromarray(np.clip(np.rint(a), 0, 255).astype(np.uint8))


CAST = [(0.0, hexrgb("0A0F24")), (0.30, hexrgb("5A2A4A")), (0.58, hexrgb("C2552A")),
        (0.80, hexrgb("F2A24A")), (1.0, hexrgb("FFF1CF"))]


def color_cast(im, amount):
    """PD, Dec 15 2026: "for the show title you can color cast me". Map his photo's
    light onto the pack's sunrise (night, plum, ember, gold, cream) and blend it in,
    so he sits in the sky; amount keeps his skin and face natural."""
    rgb = np.asarray(im.convert("RGB"), np.float32)
    lum = (0.299 * rgb[..., 0] + 0.587 * rgb[..., 1] + 0.114 * rgb[..., 2]) / 255
    mapped = _ramp(CAST, np.clip(lum * 1.08, 0, 1))
    out = rgb * (1 - amount) + mapped * amount
    res = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
    return Image.merge("RGBA", (*res.split(), im.split()[-1]))


def pd_layer(height, cast=0.0):
    """PD's cut-out at a height, upscaled cleanly, with the pack's drop shadow."""
    src = Image.open(PD).convert("RGBA")
    if cast:
        src = color_cast(src, cast)
    w = int(src.width * height / src.height)
    im = src.resize((w, int(height)), Image.LANCZOS)
    rgb = im.convert("RGB").filter(ImageFilter.UnsharpMask(radius=max(1, height / 900), percent=60, threshold=2))
    im = Image.merge("RGBA", (*rgb.split(), im.split()[-1]))
    return im


def paste_with_shadow(canvas, im, xy, blur, dy, alpha=0.45):
    a = im.split()[-1].point(lambda v: int(v * alpha))
    sh = Image.new("RGBA", im.size, (10, 8, 30, 0))
    sh.putalpha(a)
    pad = int(blur * 2)
    big = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (10, 8, 30, 0))
    big.alpha_composite(sh, (pad, pad))
    big = big.filter(ImageFilter.GaussianBlur(blur / 2))
    canvas.alpha_composite(big, (int(xy[0] - pad), int(xy[1] - pad + dy)))
    canvas.alpha_composite(im, (int(xy[0]), int(xy[1])))


def gold_text(canvas, xy, text, font):
    """Text filled with the pack's gold gradient (top to bottom of the text's box)."""
    d = ImageDraw.Draw(canvas)
    xy = (int(xy[0]), int(xy[1]))
    bb = [int(v) for v in d.textbbox(xy, text, font=font)]
    w, h = bb[2] - bb[0] + 4, bb[3] - bb[1] + 4
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).text((xy[0] - bb[0] + 2, xy[1] - bb[1] + 2), text, font=font, fill=255)
    t = np.linspace(0, 1, h, dtype=np.float32)[:, None].repeat(w, 1)
    fill = Image.fromarray(_ramp(GOLD, t).astype(np.uint8)).convert("RGBA")
    fill.putalpha(mask)
    canvas.alpha_composite(fill, (bb[0] - 2, bb[1] - 2))


def shadow_text(canvas, xy, text, font, fill, blur, dy, alpha):
    w, h = canvas.size
    lay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(lay).text((xy[0], xy[1] + dy), text, font=font, fill=(10, 8, 30, int(255 * alpha)))
    canvas.alpha_composite(lay.filter(ImageFilter.GaussianBlur(blur / 2)))
    ImageDraw.Draw(canvas).text(xy, text, font=font, fill=fill)


def spaced(draw, xy, text, font, fill, tracking):
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=font, fill=fill)
        x += draw.textlength(ch, font=font) + tracking
    return x


def glass_pill(canvas, box, radius, dot=None):
    """The pack's .glass: a frosted, lightly lit pill."""
    x0, y0, x1, y1 = [int(v) for v in box]
    region = canvas.crop((x0, y0, x1, y1)).filter(ImageFilter.GaussianBlur(radius * 0.6))
    tint = Image.new("RGBA", region.size, (255, 255, 255, 26))
    region.alpha_composite(tint)
    mask = Image.new("L", region.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, region.width - 1, region.height - 1), radius=radius, fill=255)
    canvas.paste(region, (x0, y0), mask)
    radius = int(radius)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((x0, y0, x1, y1), radius=radius, outline=(255, 255, 255, 72), width=max(1, int(radius) // 14))


# PD, Dec 16 2026: "I actually like the electric blue suit better" and "The cover
# should, but not the other ones": the cover shows his natural colours; the square
# episode pictures keep the warm cast.
def render_show(size=3000, cast=0.0):
    """The 3000 x 3000 show art: the pack's square post with PD, built for a small tile."""
    S = size
    u = S / 1080.0
    bg = linear_bg(S, S, [(0, hexrgb("0A0F24")), (0.40, hexrgb("1B1940")), (0.72, hexrgb("5A2A4A")), (1, hexrgb("C2552A"))], 180)
    # glow and sun, behind PD's head
    bg = radial(bg, 905 * u, 420 * u, 420 * u, [(0, ACCENT), (1, ACCENT)], [(0, 0.70), (0.68, 0.0), (1, 0.0)])
    bg = sun(bg, 905 * u, 420 * u, 190 * u, ACCENT)
    canvas = Image.fromarray(bg.astype(np.uint8)).convert("RGBA")

    # "Manna": gold italic, huge, top left, behind PD.
    gold_text(canvas, (34 * u, 60 * u), "Manna", fraunces_it(280 * u))

    # MONDAY MORNING, big enough to read as a tile, bottom left, behind PD.
    big = archivo(128 * u)
    y = 650 * u
    for ln in ("MONDAY", "MORNING"):
        shadow_text(canvas, (60 * u, y), ln, big, CREAM, 30 * u, 6 * u, 0.35)
        y += 113 * u

    # PD, bottom right, in front of the words.
    pd = pd_layer(880 * u, cast=cast)
    paste_with_shadow(canvas, pd, (int(S - pd.width + 90 * u), int(S - pd.height)), 48 * u, 24 * u)

    # Ember fade at the bottom, as in the pack.
    fade = np.zeros((S, S, 4), np.uint8)
    hgt = int(240 * u)
    a = np.linspace(0, 255, hgt).astype(np.uint8)
    fade[S - hgt:, :, :3] = hexrgb("C2552A")
    fade[S - hgt:, :, 3] = a[:, None]
    canvas.alpha_composite(Image.fromarray(fade))

    # PD's name on a glass pill, bottom left.
    lab = archivo(30 * u, weight=700, width=100)
    d = ImageDraw.Draw(canvas)
    text = "PASTOR DONTE BANKS"
    tw = sum(d.textlength(c, font=lab) for c in text) + 0.16 * lab.size * (len(text) - 1)
    px, py, ph = 60 * u, S - 60 * u - 76 * u, 76 * u
    glass_pill(canvas, (px, py, px + tw + 2 * 30 * u, py + ph), int(ph / 2))
    spaced(ImageDraw.Draw(canvas), (px + 30 * u, py + (ph - lab.size) / 2 - 2 * u), text, lab, CREAM, 0.16 * lab.size)

    out = overlay_grain(canvas.convert("RGB"), u * 0.5)
    return out


def _fit_title(words, font_for, max_w, max_size, min_size, max_lines=3):
    """Largest size where the words wrap into <= max_lines lines of max_w."""
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    for size in range(int(max_size), int(min_size) - 1, -2):
        f = font_for(size)
        lines, cur = [], ""
        for wd in words:
            t = (cur + " " + wd).strip()
            if d.textlength(t, font=f) <= max_w:
                cur = t
            else:
                if cur:
                    lines.append(cur)
                cur = wd
        lines.append(cur)
        if len(lines) <= max_lines and all(d.textlength(l, font=f) <= max_w for l in lines):
            return lines, f
    return lines, f


def render_episode(title, date=None):
    """1280 x 720 episode art, the pack's replay thumbnail, drawn at 2x."""
    S = 2
    W, H = 1280 * S, 720 * S
    bg = linear_bg(W, H, [(0, hexrgb("0A0F24")), (0.42, hexrgb("1B1940")), (0.74, hexrgb("6E3047")), (1, hexrgb("D0612C"))], 105)
    bg = radial(bg, (440 + 520) * S, (-170 + 520) * S, 520 * S, [(0, ACCENT), (1, ACCENT)], [(0, 0.70), (0.68, 0.0), (1, 0.0)])
    bg = sun(bg, (700 + 260) * S, (90 + 260) * S, 260 * S, ACCENT)
    canvas = Image.fromarray(bg.astype(np.uint8)).convert("RGBA")

    pd = pd_layer(1000 * S)
    pdx, pdy = int(W - 40 * S - pd.width), int(36 * S)
    paste_with_shadow(canvas, pd, (pdx, pdy), 48 * S, 24 * S)
    face = face_box(pdx, pdy, pd.width, pd.height)
    boxes = []

    d = ImageDraw.Draw(canvas)
    # Top left: MONDAY MORNING + gold Manna.
    mm = archivo(28 * S)
    x = 64 * S
    d.text((x, 56 * S + 14 * S), "MONDAY MORNING", font=mm, fill=CREAM)
    x += d.textlength("MONDAY MORNING", font=mm) + 12 * S
    gold_text(canvas, (x, 56 * S), "Manna", fraunces_it(44 * S))
    boxes.append(d.textbbox((x, 56 * S), "Manna", font=fraunces_it(44 * S)))

    # The title: condensed black, last word gold.
    words = title.upper().split()
    # Stop short of PD, so the words stay in the sky and off him.
    lines, f = _fit_title(words, lambda s: archivo(s), pdx - 28 * S - 64 * S, 112 * S, 56 * S, 3)
    lead = int(f.size * 0.88)
    y = 180 * S
    for i, ln in enumerate(lines):
        boxes.append(ImageDraw.Draw(canvas).textbbox((64 * S, y), ln, font=f))
        if i == len(lines) - 1:
            lay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            ImageDraw.Draw(lay).text((64 * S, y + 8 * S), ln, font=f, fill=(10, 8, 30, 128))
            canvas.alpha_composite(lay.filter(ImageFilter.GaussianBlur(20 * S)))
            gold_text(canvas, (64 * S, y), ln, f)
        else:
            shadow_text(canvas, (64 * S, y), ln, f, CREAM, 40 * S, 8 * S, 0.5)
        y += lead

    # Bottom left pill: date and #MMM.
    label = _date_label(date)
    lab = archivo(17 * S, weight=700, width=100)
    tw = sum(d.textlength(c, font=lab) for c in label) + 0.18 * lab.size * (len(label) - 1)
    ph = 44 * S
    px, py = 64 * S, H - 56 * S - ph
    glass_pill(canvas, (px, py, px + 20 * S + 20 * S + 20 * S + tw, py + ph), ph // 2)
    d = ImageDraw.Draw(canvas)
    d.ellipse((px + 20 * S, py + ph / 2 - 5 * S, px + 30 * S, py + ph / 2 + 5 * S), fill=ACCENT)
    spaced(d, (px + 40 * S, py + (ph - lab.size) / 2 - 1 * S), label, lab, CREAM, 0.18 * lab.size)

    check_face(face, boxes, title)
    out = overlay_grain(canvas.convert("RGB"), S)
    return out.resize((1280, 720), Image.LANCZOS)


# PD's face in pd-cutout.png, as fractions of the cut-out (left, top, right, bottom),
# padded. PD: "Don't ever cover faces." Every picture checks its words against it.
FACE = (0.36, 0.0, 0.74, 0.29)


def face_box(x, y, w, h):
    return (x + FACE[0] * w, y + FACE[1] * h, x + FACE[2] * w, y + FACE[3] * h)


def _overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def check_face(face, boxes, what):
    for b in boxes:
        if _overlaps(face, b):
            raise RuntimeError(f"{what}: words would touch PD's face; not saved")


def clean_title(t):
    """Same as the Hub's cleanTitle: "Take a STEP...  - #MMM" -> "Take a STEP..."."""
    s = re.sub(r"\s+", " ", t or "").strip()
    s = re.sub(r"\s*[-–—|]\s*(#?MMM|Monday Morning Manna!?)\s*$", "", s, flags=re.I).strip()
    s = re.sub(r"\s*#MMM\s*$", "", s, flags=re.I).strip()
    return s or "Monday Morning Manna"


def _date_label(date):
    if not date:
        return "#MMM"
    dt = date if isinstance(date, datetime.date) else datetime.date.fromisoformat(str(date)[:10])
    return f"{dt.strftime('%b')} {dt.day}, {dt.year}  ·  #MMM".upper()


def render_episode_square(title, date=None, size=3000, cast=0.65):
    """3000 x 3000 episode art for the feed: the show art's sky, sun and PD, with the
    episode's title in the open sky on the left, so it reads as this week's MMM
    and never touches PD."""
    S = size
    u = S / 1080.0
    bg = linear_bg(S, S, [(0, hexrgb("0A0F24")), (0.40, hexrgb("1B1940")), (0.72, hexrgb("5A2A4A")), (1, hexrgb("C2552A"))], 180)
    bg = radial(bg, 905 * u, 400 * u, 400 * u, [(0, ACCENT), (1, ACCENT)], [(0, 0.66), (0.68, 0.0), (1, 0.0)])
    bg = sun(bg, 905 * u, 400 * u, 170 * u, ACCENT)
    canvas = Image.fromarray(bg.astype(np.uint8)).convert("RGBA")
    boxes = []
    d = ImageDraw.Draw(canvas)

    # Top left: MONDAY MORNING, then gold "Manna".
    mm = archivo(46 * u)
    spaced(d, (64 * u, 70 * u), "MONDAY MORNING", mm, CREAM, 0.06 * mm.size)
    boxes.append((64 * u, 70 * u, 64 * u + 520 * u, 70 * u + 50 * u))
    mf = fraunces_it(176 * u)
    gold_text(canvas, (52 * u, 108 * u), "Manna", mf)
    boxes.append(ImageDraw.Draw(canvas).textbbox((52 * u, 108 * u), "Manna", font=mf))

    # PD, bottom right; placed first in the maths so the title column stops short of him.
    pd = pd_layer(800 * u, cast=cast)
    px, py = int(S - pd.width + 110 * u), int(S - pd.height)
    face = face_box(px, py, pd.width, pd.height)
    col_right = min(px + 0.08 * pd.width, S * 0.62) - 24 * u

    # The title: condensed black, last line gold, in the open sky on the left.
    # It fills the sky between "Manna" and the date pill, as big as fits.
    words = title.upper().split()
    top, bottom = 400 * u, S - 60 * u - 76 * u - 56 * u
    for big in range(int(132 * u), int(60 * u) - 1, -int(4 * u) or -1):
        lines, f = _fit_title(words, lambda s: archivo(s), col_right - 64 * u, big, 60 * u, 4)
        lead = int(f.size * 0.9)
        if len(lines) * lead <= bottom - top:
            break
    y = max(top, min(560 * u, (top + bottom) / 2 - len(lines) * lead / 2 - 0.05 * f.size))
    for i, ln in enumerate(lines):
        bb = ImageDraw.Draw(canvas).textbbox((64 * u, y), ln, font=f)
        boxes.append(bb)
        if i == len(lines) - 1:
            lay = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
            ImageDraw.Draw(lay).text((64 * u, y + 8 * u), ln, font=f, fill=(10, 8, 30, 128))
            canvas.alpha_composite(lay.filter(ImageFilter.GaussianBlur(20 * u)))
            gold_text(canvas, (64 * u, y), ln, f)
        else:
            shadow_text(canvas, (64 * u, y), ln, f, CREAM, 36 * u, 6 * u, 0.45)
        y += lead

    paste_with_shadow(canvas, pd, (px, py), 48 * u, 24 * u)

    # Ember fade, then the date pill bottom left.
    fade = np.zeros((S, S, 4), np.uint8)
    hgt = int(240 * u)
    fade[S - hgt:, :, :3] = hexrgb("C2552A")
    fade[S - hgt:, :, 3] = np.linspace(0, 255, hgt).astype(np.uint8)[:, None]
    canvas.alpha_composite(Image.fromarray(fade))

    label = _date_label(date)
    lab = archivo(30 * u, weight=700, width=100)
    d = ImageDraw.Draw(canvas)
    tw = sum(d.textlength(c, font=lab) for c in label) + 0.16 * lab.size * (len(label) - 1)
    ph = 76 * u
    bx, by = 60 * u, S - 60 * u - ph
    pill = (bx, by, bx + 30 * u + 22 * u + 30 * u + tw, by + ph)
    boxes.append(pill)
    glass_pill(canvas, pill, int(ph / 2))
    d = ImageDraw.Draw(canvas)
    d.ellipse((bx + 30 * u, by + ph / 2 - 8 * u, bx + 46 * u, by + ph / 2 + 8 * u), fill=ACCENT)
    spaced(d, (bx + 30 * u + 30 * u, by + (ph - lab.size) / 2 - 2 * u), label, lab, CREAM, 0.16 * lab.size)

    check_face(face, boxes, title)
    return overlay_grain(canvas.convert("RGB"), u * 0.5)


def save(img, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if path.lower().endswith(".png"):
        img.save(path, optimize=True)
    else:
        img.save(path, "JPEG", quality=94, subsampling=0, optimize=True, progressive=True)


COVER_PATH = "mmm/show-art-3000.jpg"


def upload_cover(art, jpg):
    """The podcast cover: 3000 x 3000 RGB JPEG (Apple and Spotify), into the public
    podcast bucket, then podcast_settings.art_url points at it. The feed stays as
    it is (off until launch). Prints only the public address, never a key."""
    import gc3_env
    from supabase import create_client
    art.convert("RGB").save(jpg, "JPEG", quality=86, subsampling=0, optimize=True, progressive=True)
    url, key = gc3_env.supabase_url(), gc3_env.service_key(required=True)
    sb = create_client(url, key)
    with open(jpg, "rb") as fh:
        sb.storage.from_("podcast").upload(COVER_PATH, fh.read(), {"content-type": "image/jpeg", "upsert": "true"})
    public = f"{url.rstrip('/')}/storage/v1/object/public/podcast/{COVER_PATH}"
    sb.table("podcast_settings").update({"art_url": public}).eq("id", 1).execute()
    print("cover uploaded:", public, f"({os.path.getsize(jpg) // 1024} KB)")


ART_PREFIX = "mmm/art"
MMM_OR = ("title.ilike.%#mmm%,title.ilike.%monday morning manna%,series.ilike.%manna%,"
          "series.eq.MMM,series.eq.#MMM")


def mmm_rows(sb, only=None):
    """Every MMM the Hub's /manna page lists: PD's own, with a YouTube video."""
    q = (sb.table("sermons").select("youtube_video_id,title,preached_date")
         .not_.is_("youtube_video_id", "null").eq("speaker", "PD").or_(MMM_OR))
    if only:
        q = q.eq("youtube_video_id", only)
    rows = q.order("preached_date", desc=True).limit(300).execute().data or []
    seen, out = set(), []
    for r in rows:
        if r["youtube_video_id"] not in seen:
            seen.add(r["youtube_video_id"])
            out.append(r)
    return out


def episode_art(title, date, outdir, vid):
    """Both pictures for one MMM, saved in outdir. Returns (square_jpg, wide_jpg)."""
    os.makedirs(outdir, exist_ok=True)
    sq = os.path.join(outdir, f"{vid}-square.jpg")
    wd = os.path.join(outdir, f"{vid}-wide.jpg")
    render_episode_square(title, date).save(sq, "JPEG", quality=84, subsampling=0, optimize=True, progressive=True)
    render_episode(title, date).save(wd, "JPEG", quality=90, subsampling=0, optimize=True, progressive=True)
    return sq, wd


def store_episode_art(sb, row, workdir):
    """Make and store one MMM's art: podcast/mmm/art/<video>-square.jpg and -wide.jpg,
    then a podcast_art row the feed reads. Never prints a key."""
    vid = row["youtube_video_id"]
    title = clean_title(row.get("title"))
    sq, wd = episode_art(title, row.get("preached_date"), workdir, vid)
    paths = {}
    for kind, local in (("square", sq), ("wide", wd)):
        path = f"{ART_PREFIX}/{vid}-{kind}.jpg"
        with open(local, "rb") as fh:
            sb.storage.from_("podcast").upload(path, fh.read(), {"content-type": "image/jpeg", "upsert": "true",
                                                                 "cache-control": "3600"})
        paths[kind] = path
    sb.table("podcast_art").upsert({
        "video_id": vid, "square_path": paths["square"], "wide_path": paths["wide"], "title": title,
        "made_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }).execute()
    print(f"  art: {title} ({os.path.getsize(sq) // 1024} KB square, {os.path.getsize(wd) // 1024} KB wide)")
    return paths


def _client():
    import gc3_env
    from supabase import create_client
    return create_client(gc3_env.supabase_url(), gc3_env.service_key(required=True))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--title")
    ap.add_argument("--date")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--out", default=".")
    ap.add_argument("--upload", action="store_true",
                    help="with --show: put the cover in the public podcast bucket (mmm/show-art-3000.jpg)")
    ap.add_argument("--episodes", action="store_true", help="art for every MMM on /manna")
    ap.add_argument("--only", help="with --episodes: one YouTube video id")
    a = ap.parse_args()
    if a.show:
        art = render_show()
        p = os.path.join(a.out, "mmm-show-art-3000.png")
        save(art, p)
        print("saved", p)
        if a.upload:
            upload_cover(art, os.path.join(a.out, "show-art-3000.jpg"))
    if a.episodes:
        sb = _client()
        rows = mmm_rows(sb, a.only)
        print(f"{len(rows)} MMM episodes")
        made, failed = 0, []
        for r in rows:
            try:
                if a.upload:
                    store_episode_art(sb, r, os.path.join(a.out, "mmm-episode-art"))
                else:
                    sq, wd = episode_art(clean_title(r.get("title")), r.get("preached_date"),
                                         os.path.join(a.out, "mmm-episode-art"), r["youtube_video_id"])
                    print("  saved", sq)
                made += 1
            except Exception as e:
                failed.append(r["youtube_video_id"])
                print(f"  FAILED {r.get('preached_date')} {r.get('title')}: {e}")
        print(f"done: {made} made, {len(failed)} failed" + (f" ({', '.join(failed)})" if failed else ""))
    if a.title:
        p = os.path.join(a.out, f"{a.date or 'undated'}-episode-art.jpg")
        save(render_episode(a.title, a.date), p)
        print("saved", p)


if __name__ == "__main__":
    main()
