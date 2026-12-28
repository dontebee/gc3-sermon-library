"""Monday Morning Manna podcast audio: one MP3 per MMM, made from the library.

The sermon library already knows every MMM (its row in `sermons`, with the
YouTube video id). This script takes those rows and, for each one that has no
podcast audio yet, saves two files:

  1. the original: YouTube's best audio stream, untouched (usually Opus in
     WebM, about 115 to 160 kbps). Kept so a better podcast copy can be made
     later without downloading again.
  2. the podcast MP3: loudness set to Apple's -16 LUFS (peaks no higher than
     -1 dBTP), 128 kbps mono at 44.1 kHz. MP3 because every podcast app plays
     it; 128 kbps mono is the top of Apple's range for spoken word.

plus a small JSON sidecar (length, sizes, measured loudness) the podcast feed
reads for its <enclosure> length and <itunes:duration>.

Nothing is published here. The feed is a separate piece of work.

Uploading is OFF unless PODCAST_UPLOAD=1, so merging this changes nothing until
the two storage buckets exist and the flag is set:
  podcast            public   mmm/<date>-<video id>.mp3 and .json
  podcast-originals  private  mmm/<date>-<video id>.<ext>

Usage:
  python mmm_audio.py                      # every MMM in the last DAYS days without audio
  python mmm_audio.py --video kb6oEqmXs1Q  # one video
  python mmm_audio.py --video kb6oEqmXs1Q --out ./mmm_out   # keep files locally
  python mmm_audio.py --audio-only --video id1,id2,id3       # back catalog: audio stream only

Env vars:
  SUPABASE_URL / SUPABASE_SERVICE_KEY (or the intranet's names, see gc3_env.py)
  YT_COOKIES      optional, path to a Netscape cookies.txt (see weekly.yml)
  PODCAST_UPLOAD  "1" to upload to Supabase storage; anything else keeps files local
  MMM_DAYS        how far back the default run looks (default 21)
  MMM_VIDEO       "1" to also keep the MMM video (same as --with-video)
  MMM_AUDIO_ONLY  "1" to pull only the audio stream, no video (same as --audio-only)

Video (--with-video): YouTube's best H.264 video up to 1080p and its AAC audio,
joined into one MP4 by ffmpeg with no re-encoding (nothing lost). Kept beside
the MP3 as <date>-<id>.mp4 and, when uploading, in the same public `podcast`
bucket for the video version of the show. A 30-minute MMM is roughly 300 MB at
720p and 600 MB to 1 GB at 1080p.

--limit N takes the newest N MMMs that still need work (the daily catch-up
runs with --limit 1 and MMM_DAYS=42: one earlier Monday a day). --date picks
one Monday.

With --out and no upload, an MMM whose MP3 is already in that folder is skipped,
so a run every 15 minutes downloads each MMM once. Every try is also written to
mmm_audio_log.csv in that folder (when it ran, when the live ended, whether the
download worked, how long it took), which shows how soon YouTube lets the
replay be downloaded. With no Supabase credentials, the default run finds the
MMMs from the live-stream lists of PD's channel and the church channel.

Needs yt-dlp, ffmpeg and ffprobe on PATH.

Where it runs: tested Dec 15, 2026, GitHub's servers cannot download the audio.
YouTube answers "Sign in to confirm you're not a bot" and the saved sign-in
(YT_COOKIES) is no longer valid. The same download worked from PD's PC at home.
So the reliable home for this script is a scheduled task on that PC: Mondays,
every 15 minutes from 8:00 to 11:45 AM Central, with PODCAST_UPLOAD=1. The
GitHub workflow (.github/workflows/mmm_audio.yml) stays as a backup that only
works while a fresh YT_COOKIES secret is saved.
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import gc3_videos
import time
import datetime

import gc3_env

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BUCKET = "podcast"
ORIGINALS_BUCKET = "podcast-originals"
PREFIX = "mmm"
TARGET_LUFS = -16.0
TARGET_TP = -1.0
TARGET_LRA = 11.0
MP3_BITRATE = "128k"
SAMPLE_RATE = "44100"

COOKIES = os.environ.get("YT_COOKIES")
UPLOAD = os.environ.get("PODCAST_UPLOAD") == "1"
WITH_VIDEO = os.environ.get("MMM_VIDEO") == "1"
# Back catalog (PD, Dec 28 2026): pull only YouTube's audio stream into the shared
# folder, no full video, so dozens of older MMMs fit on the PC. --audio-only.
AUDIO_ONLY = os.environ.get("MMM_AUDIO_ONLY") == "1"
# H.264 up to 1080p with its AAC track, joined into MP4 without re-encoding.
# Falls back to the best single MP4, then to whatever ffmpeg can join.
VIDEO_FORMAT = ("bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/"
                "b[ext=mp4][height<=1080]/bv*[height<=1080]+ba")
DAYS = int(os.environ.get("MMM_DAYS") or 21)
# Audio cleanup (mmm_enhance.py): "" off, "1" ffmpeg cleanup, "2" with DeepFilterNet.
ENHANCE = (os.environ.get("PODCAST_ENHANCE") or "").strip()


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kw)


def need(tool):
    if not shutil.which(tool):
        print(f"ERROR: {tool} is not installed or not on PATH.")
        sys.exit(1)


def is_mmm(row):
    t = (row.get("title") or "").lower()
    s = (row.get("series") or "").lower()
    return "#mmm" in t or "monday morning manna" in t or "manna" in s or s.strip() in ("mmm", "#mmm")


def stem_for(row):
    return f"{row.get('preached_date') or 'undated'}-{row['youtube_video_id']}"


def audio_from_shared(video_id, workdir):
    """The podcast's original audio from the one shared download (gc3_videos):
    the older Opus original if the folder has one, else the full video's own
    AAC track, copied out as it is (no conversion, nothing lost)."""
    src = gc3_videos.audio_source(video_id)
    if not src:
        return None
    if not src.lower().endswith(gc3_videos.VIDEO_EXTS):
        return src
    dst = os.path.join(workdir, "original.m4a")
    res = run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", src, "-vn", "-map", "0:a:0", "-c:a", "copy", dst])
    if res.returncode != 0 or not os.path.exists(dst):
        for ln in (res.stderr or "").strip().splitlines()[-3:]:
            print("  ffmpeg:", ln)
        return None
    return dst


def download_original(video_id, workdir):
    """YouTube's best audio stream as it is: no conversion, nothing lost."""
    cmd = ["yt-dlp", "--no-playlist", "--retries", "3", "-f", "bestaudio",
           "-o", os.path.join(workdir, "original.%(ext)s"),
           f"https://www.youtube.com/watch?v={video_id}"]
    if COOKIES:
        cmd[1:1] = ["--cookies", COOKIES]
    res = run(cmd)
    hits = [p for p in glob.glob(os.path.join(workdir, "original.*")) if not p.endswith(".part")]
    if not hits:
        for ln in (res.stderr or "").strip().splitlines()[-4:]:
            print("  yt-dlp:", ln)
        return None
    return hits[0]


def shared_audio_only(row):
    """The MMM's audio in the shared folder, pulled as YouTube's audio stream only
    (no video) when nothing for it is on this PC yet. Registers the podcast job, so
    tidy() keeps it until the cut is made. Stops at a bot check."""
    vid = row["youtube_video_id"]
    have = gc3_videos.audio_source(vid)
    if have:
        print(f"  using the copy already on this PC: {have}")
    else:
        with tempfile.TemporaryDirectory() as dl:
            cmd = ["yt-dlp", "--no-playlist", "--retries", "3", "-f", "bestaudio",
                   "-o", os.path.join(dl, "original.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"]
            if COOKIES:
                cmd[1:1] = ["--cookies", COOKIES]
            print(f"  downloading the audio only of {vid} from YouTube")
            res = run(cmd)
            err = (res.stderr or "").lower()
            if any(m in err for m in gc3_videos.BOT_MARKERS):
                raise gc3_videos.BotCheck((res.stderr or "").strip().splitlines()[-1])
            hits = [h for h in glob.glob(os.path.join(dl, "original.*")) if not h.endswith(".part")]
            if not hits:
                for ln in (res.stderr or "").strip().splitlines()[-4:]:
                    print("  yt-dlp:", ln)
                return None
            gc3_videos.adopt(vid, audio_path=hits[0], title=row.get("title"), date=row.get("preached_date"),
                             needs=("podcast",), by="mmm_audio")
    gc3_videos.need(vid, "podcast", title=row.get("title"), date=row.get("preached_date"))
    return gc3_videos.audio_source(vid)


def youtube_row(video_id):
    """Title and date from YouTube for an MMM the library doesn't hold yet
    (most 2025 and early 2026 MMMs). The date is the stream's day in Central time
    (UTC minus 6 hours is the same day for a morning stream). Stops at a bot check."""
    cmd = ["yt-dlp", "--no-playlist", "--skip-download", "-j", f"https://www.youtube.com/watch?v={video_id}"]
    if COOKIES:
        cmd[1:1] = ["--cookies", COOKIES]
    res = run(cmd)
    err = (res.stderr or "").lower()
    if any(m in err for m in gc3_videos.BOT_MARKERS):
        raise gc3_videos.BotCheck((res.stderr or "").strip().splitlines()[-1])
    try:
        info = json.loads(res.stdout or "{}")
    except ValueError:
        info = {}
    day = None
    ts = info.get("release_timestamp") or info.get("timestamp")
    if ts:
        day = (datetime.datetime.fromtimestamp(int(ts), datetime.timezone.utc)
               - datetime.timedelta(hours=6)).date().isoformat()
    elif info.get("upload_date"):
        u = info["upload_date"]
        day = f"{u[:4]}-{u[4:6]}-{u[6:8]}"
    return {"youtube_video_id": video_id, "title": info.get("title") or "Monday Morning Manna",
            "preached_date": day, "series": None, "id": None}


def download_video(video_id, workdir):
    """The MMM video as one MP4: YouTube's own streams, joined, not re-encoded."""
    cmd = ["yt-dlp", "--no-playlist", "--retries", "3", "-f", VIDEO_FORMAT,
           "--merge-output-format", "mp4",
           "-o", os.path.join(workdir, "video.%(ext)s"),
           f"https://www.youtube.com/watch?v={video_id}"]
    if COOKIES:
        cmd[1:1] = ["--cookies", COOKIES]
    res = run(cmd)
    hits = [p for p in glob.glob(os.path.join(workdir, "video.*"))
            if not p.endswith(".part") and not re.search(r"\.f\d+\.", p)]
    if not hits:
        for ln in (res.stderr or "").strip().splitlines()[-4:]:
            print("  yt-dlp:", ln)
        return None
    return hits[0]


def probe(path):
    res = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path])
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        return {}


def measure_loudness(path):
    """First loudnorm pass: measure only."""
    res = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path,
               "-af", f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json",
               "-f", "null", "-"])
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", res.stderr or "", re.S)
    return json.loads(m.group(0)) if m else None


def make_mp3(src, dst, measured):
    """Second pass: apply the measured correction, then encode once."""
    if measured:
        af = (f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
              f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
              f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
              f":offset={measured['target_offset']}:linear=true")
    else:
        af = f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
    # loudnorm in linear mode can't hold the peak target when it raises the
    # level (the Dec 14 MP3 peaked at +2.1 dBTP and clipped), so a limiter
    # keeps the peaks under -1 dBTP.
    af += ",alimiter=limit=0.85:level=false"
    res = run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", src, "-vn",
               "-af", af, "-ac", "1", "-ar", SAMPLE_RATE,
               "-c:a", "libmp3lame", "-b:a", MP3_BITRATE, dst])
    if res.returncode != 0 or not os.path.exists(dst):
        for ln in (res.stderr or "").strip().splitlines()[-4:]:
            print("  ffmpeg:", ln)
        return False
    return True


# MMM streams on PD's own channel (Donte Banks), not the church channel. The
# church channel is checked too in case an MMM is ever streamed there.
CHANNEL_STREAMS = [
    "https://www.youtube.com/channel/UCHssm9K_bcfcccb04ejUp5g/streams",
    "https://www.youtube.com/@godchaserschurch/streams",
]


def mmm_from_channel(days):
    """Without Supabase: the channels' recent live streams whose title is an MMM."""
    out, seen = [], set()
    for url in CHANNEL_STREAMS:
        for r in _mmm_from_one_channel(url, days):
            if r["youtube_video_id"] not in seen:
                seen.add(r["youtube_video_id"])
                out.append(r)
    return out


def _mmm_from_one_channel(url, days):
    res = run(["yt-dlp", "--flat-playlist", "--dump-json", "--playlist-end", "10", url])
    since = datetime.date.today() - datetime.timedelta(days=days)
    rows = []
    for ln in (res.stdout or "").splitlines():
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if not d.get("id") or not is_mmm({"title": d.get("title")}):
            continue
        day = None
        if d.get("timestamp") or d.get("release_timestamp"):
            ts = d.get("release_timestamp") or d.get("timestamp")
            day = datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).date()
        elif d.get("upload_date"):
            day = datetime.datetime.strptime(d["upload_date"], "%Y%m%d").date()
        if day and day < since:
            continue
        rows.append({"youtube_video_id": d["id"], "title": d.get("title"),
                     "preached_date": day.isoformat() if day else None, "series": None, "id": None})
    if not rows:
        for ln in (res.stderr or "").strip().splitlines()[-4:]:
            print("  yt-dlp:", ln)
    return rows


def already_in_folder(outdir, row):
    vid = row["youtube_video_id"]
    if not glob.glob(os.path.join(outdir, f"*{vid}.mp3")):
        return False
    return bool(gc3_videos.find(vid) or glob.glob(os.path.join(outdir, f"*{vid}.mp4"))) if WITH_VIDEO else True


def log_try(outdir, row, ok, seconds):
    """One line per try, so the folder shows how soon the replay could be downloaded."""
    path = os.path.join(outdir, "mmm_audio_log.csv")
    new = not os.path.exists(path)
    now = datetime.datetime.now(datetime.timezone.utc)
    ended = row.get("ended_at")
    after = ""
    if ended:
        try:
            e = datetime.datetime.fromisoformat(ended.replace("Z", "+00:00"))
            after = f"{(now - e).total_seconds() / 60:.0f}"
        except ValueError:
            pass
    with open(path, "a", encoding="utf-8") as fh:
        if new:
            fh.write("tried_at_utc,video_id,live_ended_at_utc,minutes_after_end,result,seconds_taken\n")
        fh.write(f"{now.isoformat(timespec='seconds')},{row['youtube_video_id']},{ended or ''},"
                 f"{after},{'ok' if ok else 'failed'},{seconds:.0f}\n")


def already_has_audio(sb, stem):
    """Done already: the MP3 is in storage, and the MP4 too when video is wanted."""
    try:
        items = sb.storage.from_(BUCKET).list(PREFIX, {"search": stem})
        names = {(it.get("name") or "") for it in items or []}
        if f"{stem}.mp3" not in names:
            return False
        return (f"{stem}.mp4" in names) if WITH_VIDEO else True
    except Exception as e:
        print("  could not check storage:", repr(e))
        return False


# Big files (the MMM video is 300 MB to 1 GB) go up in 6 MB pieces through
# Supabase's resumable upload, which can pick up where it stopped. One single
# POST of a 467 MB video hung for an hour on Dec 15, 2026 and never reached
# storage. Small files (MP3, original audio, sidecar) still go in one request.
RESUMABLE_OVER = 40 * 1024 * 1024
CHUNK = 6 * 1024 * 1024          # Supabase requires exactly 6 MB pieces
SB_URL = SB_KEY = None


def _resumable_endpoint():
    m = re.match(r"https://([a-z0-9]+)\.supabase\.co/?$", (SB_URL or "").strip())
    if m:  # the direct storage host is what Supabase recommends for big uploads
        return f"https://{m.group(1)}.storage.supabase.co/storage/v1/upload/resumable"
    return SB_URL.rstrip("/") + "/storage/v1/upload/resumable"


def upload_resumable(bucket, path, local, ctype, tries=8):
    import base64
    import httpx

    def b64(v):
        return base64.b64encode(v.encode()).decode()

    size = os.path.getsize(local)
    base = {"authorization": f"Bearer {SB_KEY}", "apikey": SB_KEY, "tus-resumable": "1.0.0"}
    timeout = httpx.Timeout(120.0, connect=30.0)
    started = time.time()
    with httpx.Client(timeout=timeout) as http:
        r = http.post(_resumable_endpoint(), headers={
            **base, "x-upsert": "true", "upload-length": str(size),
            "upload-metadata": ",".join([
                f"bucketName {b64(bucket)}", f"objectName {b64(path)}",
                f"contentType {b64(ctype)}", f"cacheControl {b64('3600')}"]),
        })
        if r.status_code == 413:
            raise RuntimeError(
                f"Supabase refused a {size / 1e6:.0f} MB file as too large. Raise the upload "
                "size limit in the Supabase dashboard (Storage settings) and run again.")
        if r.status_code not in (200, 201):
            raise RuntimeError(f"could not start the upload: {r.status_code} {r.text[:300]}")
        loc = r.headers["location"]
        if loc.startswith("/"):
            loc = _resumable_endpoint().split("/storage/")[0] + loc
        offset, failures, next_report = 0, 0, 0.1
        with open(local, "rb") as fh:
            while offset < size:
                try:
                    fh.seek(offset)
                    piece = fh.read(CHUNK)
                    r = http.patch(loc, content=piece, headers={
                        **base, "upload-offset": str(offset),
                        "content-type": "application/offset+octet-stream"})
                    if r.status_code == 413:
                        raise RuntimeError(
                            f"Supabase refused a {size / 1e6:.0f} MB file as too large. Raise the "
                            "upload size limit in the Supabase dashboard (Storage settings).")
                    if r.status_code not in (200, 204):
                        raise IOError(f"{r.status_code} {r.text[:200]}")
                    offset = int(r.headers.get("upload-offset", offset + len(piece)))
                    failures = 0
                    if offset / size >= next_report or offset >= size:
                        mins = (time.time() - started) / 60
                        print(f"    {path}: {offset / size:.0%} of {size / 1e6:.0f} MB, {mins:.1f} min", flush=True)
                        next_report += 0.1
                except RuntimeError:
                    raise
                except Exception as e:
                    failures += 1
                    if failures >= tries:
                        raise RuntimeError(f"upload of {path} stopped at {offset / size:.0%}: {e!r}")
                    print(f"    piece failed ({e!r}), trying again ({failures} of {tries})", flush=True)
                    time.sleep(min(60, 5 * failures))
                    try:  # ask storage how much it already has, then carry on from there
                        h = http.head(loc, headers=base)
                        if h.status_code == 200 and h.headers.get("upload-offset"):
                            offset = int(h.headers["upload-offset"])
                    except Exception:
                        pass
    print(f"    {path}: uploaded in {(time.time() - started) / 60:.1f} min", flush=True)


def upload(sb, bucket, path, local, ctype):
    if os.path.getsize(local) > RESUMABLE_OVER and SB_URL and SB_KEY:
        upload_resumable(bucket, path, local, ctype)
        return
    with open(local, "rb") as fh:
        sb.storage.from_(bucket).upload(path, fh.read(), {"content-type": ctype, "upsert": "true"})


# ---------------------------------------------------------------------------
# Episode picture. PD, Dec 15 2026: "Try not to use any thumbnail that has the
# Cash App logo though." YouTube's main thumbnail is often a live frame with the
# green Cash App badge in the lower right. Check it; when the badge is there,
# use YouTube's mid-video frame, or cut a clean frame from the downloaded video.
# The choice goes in podcast_thumbs, which mygc3.church/manna reads.
THUMB_VARIANTS = ["maxresdefault", "maxres2", "hq2", "hq1", "hq3"]


def _green_badge(image_path):
    """True when the lower-right corner holds a block of Cash App green.

    Decodes with ffmpeg to 320 x 180 RGB (no extra Python packages) and counts
    pixels close to Cash App's green in the bottom-right third, where the
    stream puts the badge. A green shirt mid-frame does not count.
    """
    try:
        raw = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", image_path, "-vf", "scale=320:180",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            capture_output=True, check=True).stdout
    except Exception:
        return None
    if len(raw) < 320 * 180 * 3:
        return None
    n = 0
    for y in range(110, 180):
        row = y * 320 * 3
        for x in range(200, 320):
            i = row + x * 3
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            if g > 160 and r < 90 and b < 140 and g - r > 110 and g - b > 60:
                n += 1
    return n > 150


def _fetch(url, dest):
    import urllib.request
    try:
        with urllib.request.urlopen(url, timeout=30) as r, open(dest, "wb") as fh:
            data = r.read()
            fh.write(data)
        return len(data) > 5000  # YouTube's "no such image" placeholder is tiny
    except Exception:
        return False


def choose_thumb(sb, video_id, stem, video_file, workdir):
    """Record a clean picture for this MMM in podcast_thumbs. Never fails the run."""
    try:
        found_badge = False
        for v in THUMB_VARIANTS:
            path = os.path.join(workdir, f"thumb-{v}.jpg")
            if not _fetch(f"https://i.ytimg.com/vi/{video_id}/{v}.jpg", path):
                continue
            badge = _green_badge(path)
            if badge is None:
                continue
            if badge:
                found_badge = True
                print(f"  picture: {v} shows the Cash App badge, trying another")
                continue
            sb.table("podcast_thumbs").upsert({
                "video_id": video_id, "variant": v, "stored_path": None,
                "cash_app": found_badge, "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }).execute()
            print(f"  picture: {v}" + (" (main thumbnail had the Cash App badge)" if found_badge else ""))
            return
        if video_file and os.path.exists(video_file):
            try:
                dur = float(probe(video_file).get("format", {}).get("duration") or 0)
            except (TypeError, ValueError):
                dur = 0
            for frac in (0.2, 0.4, 0.6, 0.8, 0.3, 0.5, 0.7):
                frame = os.path.join(workdir, f"frame-{int(frac * 100)}.jpg")
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{dur * frac:.1f}", "-i", video_file,
                                "-frames:v", "1", "-q:v", "2", frame], check=False)
                if os.path.exists(frame) and _green_badge(frame) is False:
                    dest = f"{PREFIX}/{stem}-thumb.jpg"
                    upload(sb, BUCKET, dest, frame, "image/jpeg")
                    sb.table("podcast_thumbs").upsert({
                        "video_id": video_id, "variant": "stored", "stored_path": dest, "cash_app": True,
                        "checked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    }).execute()
                    print(f"  picture: frame at {int(frac * 100)}% of the video (YouTube's frames all had the badge)")
                    return
        print("  picture: no clean frame found; the page keeps YouTube's main thumbnail")
    except Exception as e:
        print("  picture: could not check:", repr(e))


def make_episode_art(sb, row, workdir):
    """This MMM's pictures in PD's Graphics Pack theme (square for the feed, wide
    for the page). PD, Dec 16 2026: "Yes, make all 24", and one each week after.
    Never fails the run: the feed falls back to the show art."""
    try:
        import mmm_pack_art
        if sb.table("podcast_art").select("video_id").eq("video_id", row["youtube_video_id"]).limit(1).execute().data:
            print("  art: already made; left as it is.")
            return
        mmm_pack_art.store_episode_art(sb, row, os.path.join(workdir, "art"))
    except Exception as e:
        print("  art: could not make this MMM's pictures; the feed uses the show art:", repr(e)[:300])


def auto_publish_on(sb):
    try:
        rows = sb.table("podcast_settings").select("auto_publish").eq("id", 1).limit(1).execute().data
        return bool(rows and rows[0].get("auto_publish") is True)
    except Exception:
        return False


def make_draft_episode(sb, row, meta):
    """The episode on the Hub's MMM Podcast page.

    This morning's MMM (preached today) is made as published when
    podcast_settings.auto_publish is on: PD, Dec 15 2026, "I don't need to
    approve anything. You can just publish it directly." The database gives it
    its release time (9:19 AM Central that day, or now if that has passed), and
    PD can still hold it on the page before then. Every other MMM (the back
    catalog) is made as a draft.

    Only made when none exists; an episode PD has touched is never changed here.
    """
    vid = row["youtube_video_id"]
    try:
        have = sb.table("podcast_episodes").select("id").eq("video_id", vid).limit(1).execute().data
        if have:
            print("  episode already on the MMM Podcast page; left as it is.")
            return
        title = re.sub(r"#mmm\b", " ", row.get("title") or "", flags=re.I)
        title = re.sub(r"\s+", " ", title).strip(" |:-\u2013\u2014") or "Monday Morning Manna"
        today = datetime.date.today().isoformat()
        publish = row.get("preached_date") == today and auto_publish_on(sb)
        rec = {
            "video_id": vid, "guid": f"gc3-mmm-{vid}", "title": title[:200],
            "status": "published" if publish else "draft",
            "sermon_id": row.get("id"), "preached_date": row.get("preached_date"),
            "audio_path": f"{PREFIX}/{meta['mp3']['file']}", "audio_bytes": meta["mp3"]["bytes"],
            "duration_seconds": meta["duration_seconds"],
        }
        if meta.get("video"):
            rec["video_path"] = f"{PREFIX}/{meta['video']['file']}"
            rec["video_bytes"] = meta["video"]["bytes"]
        sb.table("podcast_episodes").insert(rec).execute()
        print("  episode published; it goes out at the release time (9:19 AM Central)."
              if publish else "  draft episode made on the MMM Podcast page.")
    except Exception as e:
        print("  could not make the draft episode (has the Hub migration run?):", repr(e)[:300])


def process(row, sb, outdir):
    vid = row["youtube_video_id"]
    stem = stem_for(row)
    print(f"\n{row.get('preached_date')}  {row.get('title')}  ({vid})")
    with tempfile.TemporaryDirectory() as tmp:
        # One full download per video, in the folder the clip maker reads too
        # (PD, Dec 16 2026). Reused if it is already on this PC.
        try:
            if AUDIO_ONLY:
                full = shared_audio_only(row)
            else:
                full = gc3_videos.fetch(vid, title=row.get("title"), date=row.get("preached_date"),
                                        needs=("podcast",), by="mmm_audio", cookies=COOKIES)
        except gc3_videos.BotCheck as e:
            print("  STOPPED: YouTube asked for a sign-in or bot check; not working around it.")
            print("  yt-dlp:", e)
            raise SystemExit(2)
        if not full:
            print("  FAILED: YouTube would not give the video (see yt-dlp lines above).")
            return False
        orig = audio_from_shared(vid, tmp)
        if not orig:
            print("  FAILED: could not take the audio out of", full)
            return False
        ext = os.path.splitext(orig)[1].lstrip(".") or "audio"
        oinfo = probe(orig)
        ostream = next((s for s in oinfo.get("streams", []) if s.get("codec_type") == "audio"), {})
        measured = measure_loudness(orig)
        mp3 = os.path.join(tmp, "podcast.mp3")
        if ENHANCE:
            # PD, Dec 16 2026: Adobe-style cleanup "added to the mana stuff".
            # Off until he has heard the before and after (PODCAST_ENHANCE=1, or 2 for the AI model).
            import mmm_enhance
            made = mmm_enhance.enhance(orig, mp3, ai=ENHANCE == "2") is not None
            print("  cleanup:", "on" if made else "failed, using plain loudness instead")
            if not made and not make_mp3(orig, mp3, measured):
                print("  FAILED: ffmpeg could not make the MP3.")
                return False
        elif not make_mp3(orig, mp3, measured):
            print("  FAILED: ffmpeg could not make the MP3.")
            return False
        minfo = probe(mp3)
        after = measure_loudness(mp3)
        dur = float((minfo.get("format") or {}).get("duration") or 0)
        meta = {
            "video_id": vid,
            "sermon_id": row.get("id"),
            "title": row.get("title"),
            "preached_date": row.get("preached_date"),
            "duration_seconds": round(dur, 2),
            "mp3": {"file": f"{stem}.mp3", "bytes": os.path.getsize(mp3), "bitrate": MP3_BITRATE,
                    "channels": 1, "sample_rate": int(SAMPLE_RATE),
                    "loudness_lufs": float(after["input_i"]) if after else None,
                    "true_peak_dbtp": float(after["input_tp"]) if after else None},
            "original": {"file": f"{stem}.{ext}", "bytes": os.path.getsize(orig),
                         "codec": ostream.get("codec_name"),
                         "bit_rate": int((oinfo.get("format") or {}).get("bit_rate") or 0) or None,
                         "loudness_lufs": float(measured["input_i"]) if measured else None},
        }
        video = None
        if WITH_VIDEO:
            video = full          # the shared download itself: no second pull
            vinfo = probe(video)
            vstream = next((s for s in vinfo.get("streams", []) if s.get("codec_type") == "video"), {})
            meta["video"] = {"file": f"{stem}.mp4", "bytes": os.path.getsize(video),
                             "codec": vstream.get("codec_name"), "width": vstream.get("width"),
                             "height": vstream.get("height"),
                             "duration_seconds": round(float((vinfo.get("format") or {}).get("duration") or 0), 2)}
            print(f"  video {meta['video']['codec']} {meta['video']['width']}x{meta['video']['height']},"
                  f" {meta['video']['bytes'] / 1e6:.0f} MB")

        side = os.path.join(tmp, "podcast.json")
        with open(side, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)

        m = meta["mp3"]
        print(f"  original {meta['original']['codec']}, {meta['original']['bytes'] / 1e6:.1f} MB"
              f"; MP3 {dur / 60:.1f} min, {m['bytes'] / 1e6:.1f} MB,"
              f" {m['loudness_lufs']} LUFS, peak {m['true_peak_dbtp']} dBTP")

        if outdir:
            os.makedirs(outdir, exist_ok=True)
            # The full video and its audio stay only in the shared folder.
            shutil.copy(mp3, os.path.join(outdir, f"{stem}.mp3"))
            shutil.copy(side, os.path.join(outdir, f"{stem}.json"))
            print(f"  saved the MP3 to {outdir}; the full video is in {gc3_videos.VIDEO_DIR}")
        if UPLOAD and sb:
            upload(sb, ORIGINALS_BUCKET, f"{PREFIX}/{stem}.{ext}", orig,
                   {"webm": "audio/webm", "m4a": "audio/mp4", "opus": "audio/ogg"}.get(ext, "application/octet-stream"))
            upload(sb, BUCKET, f"{PREFIX}/{stem}.mp3", mp3, "audio/mpeg")
            if video:
                upload(sb, BUCKET, f"{PREFIX}/{stem}.mp4", video, "video/mp4")
            # The sidecar goes last: the Hub treats it as "this MMM is ready".
            upload(sb, BUCKET, f"{PREFIX}/{stem}.json", side, "application/json")
            print(f"  uploaded to {BUCKET}/{PREFIX}/{stem}.mp3" + (" and .mp4" if video else ""))
            make_draft_episode(sb, row, meta)
            choose_thumb(sb, row["youtube_video_id"], stem, video, tmp)
        elif not outdir:
            print("  not uploaded (PODCAST_UPLOAD is not 1) and no --out folder: nothing kept.")
        if sb and (outdir or UPLOAD) and os.environ.get("SCRIBE_QUEUE") != "0":
            queue_segments(sb, row["youtube_video_id"], stem,
                           os.path.join(outdir, f"{stem}.mp3") if outdir else None)
    return True


def queue_segments(sb, video_id, stem, local_mp3):
    """PD, Dec 16 2026, "Yes, build option 3": hand the new MP3 to GC3 Scribe's
    job queue. Its GPU worker writes timed segments (seconds into the YouTube
    video) to podcast_segments and <stem>.segments.json next to the MP3. The
    transcript text is Scribe's live watcher's job and is never touched here.
    A queue failure never fails the pull."""
    try:
        if sb.table("podcast_segments").select("video_id").eq("video_id", video_id).execute().data:
            print("  timings: already in podcast_segments")
            return
        waiting = (sb.table("scribe_jobs").select("id").eq("kind", "mmm_segments").eq("title", video_id)
                   .in_("status", ["queued", "running"]).execute().data)
        if waiting:
            print("  timings: already queued for GC3 Scribe")
            return
        sb.table("scribe_jobs").insert({
            "kind": "mmm_segments", "title": video_id, "original_name": local_mp3,
            "storage_path": f"{PREFIX}/{stem}.mp3", "status": "queued",
        }).execute()
        print("  timings: queued for GC3 Scribe (podcast_segments)")
    except Exception as e:
        print("  timings: could not queue for GC3 Scribe:", repr(e)[:160])


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--video", help="one YouTube video id, or several joined by commas")
    ap.add_argument("--audio-only", action="store_true",
                    help="pull only YouTube's audio stream into the shared folder (back catalog)")
    ap.add_argument("--out", help="folder to keep the files in (for testing)")
    ap.add_argument("--with-video", action="store_true", help="also keep the MMM video as MP4")
    ap.add_argument("--limit", type=int, help="only the newest N MMMs that still need work")
    ap.add_argument("--date", help="only the MMM preached on this day (YYYY-MM-DD)")
    args = ap.parse_args()
    global WITH_VIDEO, AUDIO_ONLY
    WITH_VIDEO = WITH_VIDEO or args.with_video
    AUDIO_ONLY = AUDIO_ONLY or args.audio_only
    if AUDIO_ONLY and WITH_VIDEO:
        print("--audio-only and --with-video don't go together; the video is left out.")
        WITH_VIDEO = False

    need("yt-dlp"); need("ffmpeg"); need("ffprobe")

    sb = None
    url, key = gc3_env.supabase_url(), gc3_env.service_key(required=False)
    if url and key:
        from supabase import create_client
        sb = create_client(url, key)
        global SB_URL, SB_KEY
        SB_URL, SB_KEY = url, key

    if args.video:
        rows = []
        for one in [v.strip() for v in args.video.split(",") if v.strip()]:
            hit = []
            if sb:
                hit = (sb.table("sermons").select("id,youtube_video_id,title,series,preached_date")
                       .eq("youtube_video_id", one).limit(1).execute().data)
            if not hit:
                try:
                    hit = [youtube_row(one)]
                except gc3_videos.BotCheck as e:
                    print("STOPPED: YouTube asked for a sign-in or bot check; not working around it.")
                    print("  yt-dlp:", e)
                    raise SystemExit(2)
                print(f"  {one}: not in the library; YouTube says {hit[0]['preached_date']} {hit[0]['title']}")
            rows += hit
    elif not sb:
        print("No Supabase credentials: finding the MMMs from the channel's live-stream list.")
        rows = mmm_from_channel(DAYS)
        print(f"{len(rows)} MMM(s) in the last {DAYS} days on the channel.")
    else:
        since = (datetime.date.today() - datetime.timedelta(days=DAYS)).isoformat()
        rows = (sb.table("sermons").select("id,youtube_video_id,title,series,preached_date")
                .gte("preached_date", since).not_.is_("youtube_video_id", "null")
                .order("preached_date").execute().data)
        rows = [r for r in rows if is_mmm(r)]
        # The library row can land hours after the live (around 2:30 PM on a
        # Monday). The Hub's live poller records the stream as it happens, so
        # an MMM that ended this morning is already in live_broadcast.
        known = {r["youtube_video_id"] for r in rows}
        try:
            live = (sb.table("live_broadcast").select("video_id,title,started_at,ended_at")
                    .gte("started_at", since).not_.is_("ended_at", "null").execute().data)
            ends = {b["video_id"]: b.get("ended_at") for b in live or [] if b.get("video_id")}
            for r in rows:
                r["ended_at"] = ends.get(r["youtube_video_id"])
        except Exception as e:
            live = []
            print("  could not read live_broadcast:", repr(e))
        for b in live or []:
            if b.get("video_id") and b["video_id"] not in known and is_mmm(b):
                day = (b.get("started_at") or "")[:10]
                rows.append({"youtube_video_id": b["video_id"], "title": b.get("title"),
                             "preached_date": day or None, "series": None, "id": None,
                             "ended_at": b.get("ended_at")})
                known.add(b["video_id"])
        print(f"{len(rows)} MMM(s) since {since} (library plus this morning's live).")
        if UPLOAD:
            rows = [r for r in rows if not already_has_audio(sb, stem_for(r))]
            print(f"{len(rows)} still need podcast audio.")

    if args.out and not UPLOAD and not args.video:
        before = len(rows)
        rows = [r for r in rows if not already_in_folder(args.out, r)]
        print(f"{before - len(rows)} already in {args.out}; {len(rows)} to make.")

    if args.date:
        rows = [r for r in rows if (r.get("preached_date") or "") == args.date]
        print(f"{len(rows)} MMM(s) on {args.date}.")
    if args.limit and not args.video:
        rows = sorted(rows, key=lambda r: r.get("preached_date") or "", reverse=True)[: args.limit]
        print(f"Taking the newest {len(rows)}: " + ", ".join(r.get("preached_date") or "?" for r in rows))

    ok = failed = 0
    for r in rows:
        t0 = time.time()
        if UPLOAD and sb:
            # The pictures need only the title and date, so they are made even
            # when YouTube holds back the audio.
            with tempfile.TemporaryDirectory() as tmp:
                make_episode_art(sb, r, tmp)
        good = process(r, sb, args.out)
        if args.out:
            log_try(args.out, r, good, time.time() - t0)
        if good:
            ok += 1
        else:
            failed += 1
    print(f"\nDone: {ok} made, {failed} failed.")
    print("\nShared video folder:")
    gc3_videos.tidy()
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
