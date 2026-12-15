"""Monday Morning Manna episode pictures with the title behind PD.

PD, Dec 15 2026: "for my thumbnails, can you maybe put the show name behind
me in like white text or in some color text?" then "I mean the episode name."
And earlier: "Try not to use any thumbnail that has the Cash App logo though."

For each MMM: take a clean frame (podcast_thumbs' choice, never one with the
Cash App badge), cut PD out with rembg (free, runs on this computer), set the
episode title large in white across the frame, then lay PD back on top. The
words pass behind him, so they can never cover his face.

Long titles are shortened to stay readable at thumbnail size; every shortening
is printed so PD can see it.

Usage:
  python mmm_covers.py --video kb6oEqmXs1Q --out C:\\Users\\donte\\Desktop\\mmm-sample
      one sample, saved to a folder only (nothing uploaded, nothing changed)
  python mmm_covers.py --all --upload
      every MMM: uploads podcast/mmm/<date>-<id>-cover.jpg and points
      podcast_thumbs at it, so mygc3.church/manna shows it

Needs: pip install "rembg[cpu]" pillow   (the first run downloads rembg's
person model, about 170 MB, once). ffmpeg on PATH.
"""
import argparse
import datetime
import io
import os
import re
import sys
import urllib.request

import gc3_env

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "assets", "fonts", "NHUnica-Black.otf")
W, H = 1280, 720
BUCKET, PREFIX = "podcast", "mmm"
WHITE = (255, 255, 255)
MANNA_GOLD = (217, 164, 65)   # the gold on mygc3.church/manna
MAX_CHARS = 36                 # past this, the title is shortened


def clean_title(t):
    s = re.sub(r"\s+", " ", t or "").strip()
    s = re.sub(r"\s*[-–—|]\s*(#?MMM|Monday Morning Manna!?)\s*$", "", s, flags=re.I)
    s = re.sub(r"\s*#MMM\s*$", "", s, flags=re.I)
    return s.strip()


def cover_words(title):
    """The words on the picture, and a note when they were shortened."""
    s = clean_title(title)
    s = re.sub(r"[.\u2026]+$", "", s).strip()      # trailing "..." reads as clutter at this size
    words = s.upper()
    if len(words) <= MAX_CHARS:
        return words, None
    cut = []
    for w in words.split():
        if len(" ".join(cut + [w])) > MAX_CHARS:
            break
        cut.append(w)
    short = " ".join(cut).rstrip(",;:-")
    return short, f'shortened "{s}" to "{short}"'


def fetch(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


def frame_for(sb, video_id):
    """The clean frame podcast_thumbs chose, as bytes. Never the Cash App one."""
    variant, stored = "maxresdefault", None
    if sb:
        rows = (sb.table("podcast_thumbs").select("variant,stored_path,cash_app")
                .eq("video_id", video_id).limit(1).execute().data)
        if rows:
            variant, stored = rows[0]["variant"], rows[0].get("stored_path")
            if variant == "stored" and stored and stored.endswith("-cover.jpg"):
                # Already a cover: start again from the clean frame underneath.
                variant = "maxres2" if rows[0].get("cash_app") else "maxresdefault"
                stored = None
    if variant == "stored" and stored:
        return fetch(f"{gc3_env.supabase_url().rstrip('/')}/storage/v1/object/public/{BUCKET}/{stored}")
    return fetch(f"https://i.ytimg.com/vi/{video_id}/{variant}.jpg")


def fit_lines(draw, words, font_path, max_w):
    """Largest size where the title fits in two or three lines inside max_w."""
    from PIL import ImageFont
    parts = words.split()
    options = []
    n = len(parts)
    for k in (1, 2, 3):
        if k > n:
            break
        if k == 1:
            options.append([words])
        elif k == 2:
            options += [[" ".join(parts[:i]), " ".join(parts[i:])] for i in range(1, n)]
        else:
            options += [[" ".join(parts[:i]), " ".join(parts[i:j]), " ".join(parts[j:])]
                        for i in range(1, n - 1) for j in range(i + 1, n)]
    best = None
    for lines in options:
        for size in range(190, 56, -4):
            f = ImageFont.truetype(font_path, size)
            widths = [draw.textbbox((0, 0), ln, font=f)[2] for ln in lines]
            block = sum(draw.textbbox((0, 0), ln, font=f)[3] for ln in lines)
            if max(widths) <= max_w and block <= H * 0.78:
                score = (size, -len(lines))
                if not best or score > best[2]:
                    best = (lines, size, score)
                break
    return best[0], best[1]


def _largest_shape(alpha):
    """The mask with everything but its largest connected region cleared."""
    from PIL import Image, ImageChops
    sw, sh = 192, 108
    small = alpha.resize((sw, sh)).point(lambda v: 255 if v > 96 else 0)
    px = small.load()
    seen = [[False] * sw for _ in range(sh)]
    best = []
    for y0 in range(sh):
        for x0 in range(sw):
            if px[x0, y0] and not seen[y0][x0]:
                comp, stack = [], [(x0, y0)]
                seen[y0][x0] = True
                while stack:
                    x, y = stack.pop()
                    comp.append((x, y))
                    for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
                        if 0 <= nx < sw and 0 <= ny < sh and px[nx, ny] and not seen[ny][nx]:
                            seen[ny][nx] = True
                            stack.append((nx, ny))
                if len(comp) > len(best):
                    best = comp
    keep = Image.new("L", (sw, sh), 0)
    kp = keep.load()
    for x, y in best:
        kp[x, y] = 255
    from PIL import ImageFilter
    keep = keep.filter(ImageFilter.MaxFilter(5)).resize(alpha.size)
    return ImageChops.multiply(alpha, keep)


def make_cover(frame_bytes, words, color=WHITE):
    """One line of big, heavy title words running across the frame behind PD.

    PD, Dec 15 2026: "big bold text that's behind me and just like one line of
    bold text behind me." PD stays where the camera had him; the words sit at
    chest-to-shoulder height, as big as one line allows, and he is laid back on
    top, so they pass behind him and never touch his face.
    """
    from PIL import Image, ImageDraw, ImageEnhance, ImageFont
    from rembg import new_session, remove

    base = Image.open(io.BytesIO(frame_bytes)).convert("RGB").resize((W, H))
    cut = remove(base, session=new_session("u2net_human_seg"))   # RGBA, background clear
    alpha = _largest_shape(cut.split()[-1])
    # The stream's "PD / GODCHASERS" name tag lives in the lower-left corner.
    # PD stays where he was, so the background already shows that corner;
    # leaving it out of the cut-out keeps its letters from glowing brighter.
    alpha.paste(0, (0, int(H * 0.82), int(W * 0.24), H))
    cut.putalpha(alpha)
    box = alpha.getbbox()
    if box is None:
        raise RuntimeError("no person found in the frame")

    back = ImageEnhance.Brightness(base).enhance(0.62).convert("RGBA")
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    # The line sits at head-and-shoulder height, where PD is narrowest, and it
    # splits around him: the first words end just behind his left side, the
    # rest start just behind his right, so it reads as one line passing
    # behind him with nothing lost under him.
    centre_y = int(H * 0.32)
    row = alpha.crop((0, centre_y - 40, W, centre_y + 40)).resize((W, 1)).load()
    # Only the run of PD that holds his head: a mic arm or a hand off to one
    # side shouldn't push the words smaller. The words pass behind those.
    head_rows = alpha.crop((0, box[1], W, box[1] + max(20, (box[3] - box[1]) // 6)))
    hb = head_rows.getbbox() or (W // 2 - 1, 0, W // 2 + 1, 1)
    hx = (hb[0] + hb[2]) // 2
    span_l = span_r = hx
    while span_l > 0 and row[span_l - 1, 0] > 40:
        span_l -= 1
    while span_r < W - 1 and row[span_r + 1, 0] > 40:
        span_r += 1
    tuck, margin = 30, 14
    parts = words.split()

    def fits(size, i):
        f = ImageFont.truetype(FONT, size)
        lw = d.textbbox((0, 0), " ".join(parts[:i]), font=f)[2] if i else 0
        rw = d.textbbox((0, 0), " ".join(parts[i:]), font=f)[2] if i < len(parts) else 0
        return lw <= span_l + tuck - margin and rw <= (W - span_r) + tuck - margin

    best = None
    for size in range(300, 70, -6):
        for i in range(1, len(parts)):
            if fits(size, i):
                best = (size, i)
                break
        if best:
            break
    shadow, fill = (0, 0, 0, 120), color + (255,)
    if best:
        size, i = best
        font = ImageFont.truetype(FONT, size)
        left_words, right_words = " ".join(parts[:i]), " ".join(parts[i:])
        lb = d.textbbox((0, 0), left_words, font=font)
        y = centre_y - (lb[1] + lb[3]) // 2
        lx = span_l + tuck - lb[2]
        rx = span_r - tuck
        for (tx, txt) in ((lx, left_words), (rx, right_words)):
            d.text((tx + 6, y + 8), txt, font=font, fill=shadow)
            d.text((tx, y), txt, font=font, fill=fill)
    else:
        # One word, or no split fits: one centred line, as big as it goes.
        size = 300
        while size > 60:
            font = ImageFont.truetype(FONT, size)
            if d.textbbox((0, 0), words, font=font)[2] <= W - 40:
                break
            size -= 6
        font = ImageFont.truetype(FONT, size)
        l, t, r, bt = d.textbbox((0, 0), words, font=font)
        x, y = (W - (r - l)) // 2 - l, centre_y - (t + bt) // 2
        d.text((x + 6, y + 8), words, font=font, fill=shadow)
        d.text((x, y), words, font=font, fill=fill)

    out = Image.alpha_composite(back, layer)
    out = Image.alpha_composite(out, cut)
    return out.convert("RGB")


def mmm_rows(sb):
    rows = (sb.table("sermons").select("youtube_video_id,title,series,preached_date,speaker")
            .not_.is_("youtube_video_id", "null").eq("speaker", "PD")
            .or_("title.ilike.%#mmm%,title.ilike.%monday morning manna%,series.ilike.%manna%,series.eq.MMM,series.eq.#MMM")
            .order("preached_date", desc=True).limit(300).execute().data)
    seen, out = set(), []
    for r in rows:
        if r["youtube_video_id"] not in seen:
            seen.add(r["youtube_video_id"])
            out.append(r)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--video", help="one YouTube video id")
    ap.add_argument("--all", action="store_true", help="every MMM in the library")
    ap.add_argument("--out", help="folder to save the pictures in")
    ap.add_argument("--upload", action="store_true", help="upload and point the manna page at them")
    ap.add_argument("--gold", action="store_true", help="manna gold words instead of white")
    ap.add_argument("--words", help="the words to put behind PD (with --video), when the title is too long")
    ap.add_argument("--sample", action="store_true",
                    help="upload to podcast/mmm/samples/ only, for PD to look at; the page does not change")
    args = ap.parse_args()

    from supabase import create_client
    url, key = gc3_env.supabase_url(), gc3_env.service_key(required=True)
    sb = create_client(url, key)
    rows = mmm_rows(sb)
    if args.video:
        rows = [r for r in rows if r["youtube_video_id"] == args.video] or [
            {"youtube_video_id": args.video, "title": args.video, "preached_date": None}]
    elif not args.all:
        ap.error("give --video ID or --all")

    color = MANNA_GOLD if args.gold else WHITE
    done = 0
    for r in rows:
        vid = r["youtube_video_id"]
        words, note = cover_words(r.get("title"))
        if args.words and args.video:
            words, note = args.words.upper(), f'using "{args.words.upper()}" for "{clean_title(r.get("title"))}"' 
        print(f"{r.get('preached_date')}  {vid}  {words}" + (f"   ({note})" if note else ""), flush=True)
        try:
            img = make_cover(frame_for(sb, vid), words, color)
        except Exception as e:
            print("  skipped:", repr(e))
            continue
        name = f"{r.get('preached_date') or 'undated'}-{vid}-cover.jpg"
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=94, subsampling=0, optimize=True, progressive=True)
        if args.out:
            os.makedirs(args.out, exist_ok=True)
            with open(os.path.join(args.out, name), "wb") as fh:
                fh.write(buf.getvalue())
            print("  saved", os.path.join(args.out, name))
        if args.sample:
            path = f"{PREFIX}/samples/{name}"
            sb.storage.from_(BUCKET).upload(path, buf.getvalue(), {"content-type": "image/jpeg", "upsert": "true"})
            print("  sample:", f"{url.rstrip('/')}/storage/v1/object/public/{BUCKET}/{path}")
        if args.upload and not args.sample:
            path = f"{PREFIX}/{name}"
            sb.storage.from_(BUCKET).upload(path, buf.getvalue(), {"content-type": "image/jpeg", "upsert": "true"})
            sb.table("podcast_thumbs").upsert({
                "video_id": vid, "variant": "stored", "stored_path": path,
                "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }).execute()
            print("  on the manna page:", path)
        done += 1
    print(f"{done} of {len(rows)} made.")


if __name__ == "__main__":
    main()
