"""Monday Morning Manna podcast cut: the teaching only, cleaned, as its own MP3.

PD, Dec 16 2026: trim the live warm-up and tail for the podcast and keep the
full video as it is. "It should always start on a salient sentence. Not on a
weird phrase." "It shouldn't ask for a seed so that last seed section should
be cut." "Cutting and audio" for every episode, a batch at a time.

What it does, for each row of podcast_cuts that is approved and ready:

  1. reads GC3 Scribe's word times for that MMM (podcast_segments.words),
  2. finds the first words of start_text near start_s and the last words of
     end_text near end_s, and cuts a quarter second before the first word and
     half a second after the last (never into the word next to it),
  3. makes the MP3 from the original audio with the same cleanup as
     mmm_enhance.py (rumble, room noise, mud, presence, "s" sounds, leveling,
     -16 LUFS, peaks under -1 dBTP) plus a short fade in and out,
  4. uploads it to podcast/mmm/podcast/<date>-<id>.mp3 (the full MP3 and the
     original are left exactly as they are), and
  5. writes what it did back to podcast_cuts, and points that MMM's episode on
     the MMM Podcast page at the cut MP3.
  6. with --video, when the MMM's MP4 exists (in the MMM Podcast folder or in
     podcast/mmm/<stem>.mp4), cuts the video at the same two points with the
     cleaned podcast audio laid in, and uploads podcast/mmm/podcast/<stem>.mp4
     (PD, Dec 16 2026: "The video that we downloaded... it should also start
     and stop at that cut"). The original YouTube upload is never touched.

The cut points themselves are chosen by Claude from Scribe's transcript under
PD's rules (PD, Dec 16 2026: "I don't need to approve them. You just need to go
ahead and make the cuts"); this script only carries them out. The podcast is
audio only (PD, Dec 16 2026), so --video-too is no longer used for Manna.

  python mmm_cut.py                 # every approved, ready cut
  python mmm_cut.py --video kb6oEqmXs1Q
  python mmm_cut.py --dry-run       # find and print the exact cut points only
  python mmm_cut.py --video-too     # also cut the MP4 where there is one

Needs ffmpeg, the supabase package, and SUPABASE_URL / SUPABASE_SERVICE_KEY
(run it with doppler like the Monday .bat). Never prints a key.
"""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

import gc3_env
import gc3_videos
import mmm_enhance

BUCKET, ORIGINALS, PREFIX, CUT_PREFIX = "podcast", "podcast-originals", "mmm", "mmm/podcast"
LOCAL_DIR = r"G:\My Drive\Claude\MMM Podcast"
LEAD, TAIL = 0.25, 0.5          # seconds of air before the first word and after the last
FADE_IN, FADE_OUT = 0.04, 0.35
WINDOW = 25.0                    # how far from the given time to look for the words


def norm(t):
    return re.sub(r"[^a-z0-9']+", " ", (t or "").lower().replace("\u2019", "'")).split()


def flat_words(words):
    """Scribe's words as (start, end, word) in time order."""
    out = []
    for w in words or []:
        s, e = w.get("s", w.get("start")), w.get("e", w.get("end"))
        txt = w.get("w", w.get("word", ""))
        if s is None or e is None:
            continue
        for tok in norm(txt) or [""]:
            out.append((float(s), float(e), tok))
    return out


def find_run(words, tokens, near, from_end=False):
    """Index of the first (or last) word of a match for tokens near `near`.

    A start takes the first match from 3 seconds before `near` on, and an end
    the last match up to 3 seconds after it, because a line PD repeats ("whose
    report will you believe?") should be cut at its first saying, and a closing
    "amen" at its last. With no such match, the nearest one in the window.
    """
    n = len(tokens)
    hits = []
    for i in range(len(words) - n + 1):
        if abs(words[i][0] - near) > WINDOW:
            continue
        if [w[2] for w in words[i:i + n]] == tokens:
            hits.append(i + n - 1 if from_end else i)
    if not hits:
        return None
    if from_end:
        ok = [j for j in hits if words[j][1] <= near + 3]
        return ok[-1] if ok else min(hits, key=lambda j: abs(words[j][1] - near))
    ok = [i for i in hits if words[i][0] >= near - 3]
    return ok[0] if ok else min(hits, key=lambda i: abs(words[i][0] - near))


def snap(words, row):
    """Exact cut start and end in seconds, or (None, None, reason)."""
    head = norm(row["start_text"])[:4]
    tail = norm(row["end_text"])[-4:]
    for k in (len(head), 3, 2):
        i = find_run(words, head[:k], float(row["start_s"]))
        if i is not None:
            break
    for k in (len(tail), 3, 2):
        j = find_run(words, tail[-k:], float(row["end_s"]), from_end=True)
        if j is not None:
            break
    if i is None:
        return None, None, f"could not find the words {' '.join(head)!r} near {row['start_s']}s"
    if j is None:
        return None, None, f"could not find the words {' '.join(tail)!r} near {row['end_s']}s"
    start = words[i][0] - LEAD
    if i > 0:
        gap_from = words[i - 1][1]
        start = max(start, (gap_from + words[i][0]) / 2 if words[i][0] - gap_from < 2 * LEAD else gap_from + 0.02)
    end = words[j][1] + TAIL
    if j + 1 < len(words):
        gap_to = words[j + 1][0]
        end = min(end, (words[j][1] + gap_to) / 2 if gap_to - words[j][1] < 2 * TAIL else gap_to - 0.05)
    if end - start < 300:
        return None, None, f"cut would be only {end - start:.0f}s long; check the points"
    return round(max(0.0, start), 2), round(end, 2), None


def find_source(sb, vid, workdir, local_dir):
    """The best audio there is: the shared copy on this PC first (gc3_videos),
    then the original (WebM/Opus) in the MMM folder, then the full MP3."""
    shared = gc3_videos.audio_source(vid)
    if shared:
        return shared, os.path.basename(shared)
    for pat in (f"*{vid}.webm", f"*{vid}.m4a", f"*{vid}.opus", f"*{vid}.mp3"):
        hits = [h for h in glob.glob(os.path.join(local_dir, pat)) if "-cut" not in h]
        if hits:
            return hits[0], os.path.basename(hits[0])
    for bucket in (ORIGINALS, BUCKET):
        try:
            items = sb.storage.from_(bucket).list(PREFIX, {"search": vid})
        except Exception:
            items = []
        names = [o["name"] for o in items or [] if vid in o.get("name", "")
                 and os.path.splitext(o["name"])[1] in (".webm", ".m4a", ".opus", ".mp3")]
        if names:
            name = sorted(names, key=lambda n: n.endswith(".mp3"))[0]
            dest = os.path.join(workdir, name)
            with open(dest, "wb") as fh:
                fh.write(sb.storage.from_(bucket).download(f"{PREFIX}/{name}"))
            return dest, name
    return None, None


def find_video(sb, vid, stem, workdir, local_dir):
    """The MMM's full MP4: the shared copy (gc3_videos), the MMM folder, then podcast/mmm/<stem>.mp4."""
    shared = gc3_videos.find(vid)
    if shared:
        return shared
    hits = [h for h in glob.glob(os.path.join(local_dir, f"*{vid}.mp4")) if "-cut" not in h]
    if hits:
        return hits[0]
    try:
        items = sb.storage.from_(BUCKET).list(PREFIX, {"search": vid})
    except Exception:
        items = []
    if any(o.get("name") == f"{stem}.mp4" for o in items or []):
        dest = os.path.join(workdir, f"{stem}.mp4")
        with open(dest, "wb") as fh:
            fh.write(sb.storage.from_(BUCKET).download(f"{PREFIX}/{stem}.mp4"))
        return dest
    return None


X264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
NVENC = ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", "21", "-b:v", "0"]


def encoder():
    """NVIDIA's encoder on the PC's RTX card when ffmpeg has it, else x264."""
    r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True)
    return NVENC if "h264_nvenc" in (r.stdout or "") else X264


def cut_video(src_mp4, cut_mp3, start, length, dst):
    """Frame-exact cut (re-encoded), with the cleaned podcast audio laid in.

    NVENC can be listed and still refuse to open (Dec 16: the card's driver
    was older than this ffmpeg's NVENC needs), so x264 is the fallback.
    """
    tries = [encoder()] + ([X264] if encoder() is NVENC else [])
    for enc in tries:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-ss", f"{start:.2f}", "-t", f"{length:.2f}",
                            "-i", src_mp4, "-i", cut_mp3, "-map", "0:v:0", "-map", "1:a:0", *enc,
                            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-shortest",
                            "-movflags", "+faststart", dst], capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(dst) and os.path.getsize(dst) > 0:
            print(f"  video encoded with {enc[1]}")
            return True
        if enc is NVENC:
            print("  NVENC would not open on this PC; using x264 instead.")
    for ln in (r.stderr or "").strip().splitlines()[-4:]:
        print("  ffmpeg:", ln)
    return False


def stem_for(sb, vid, source_name):
    m = re.match(r"(\d{4}-\d{2}-\d{2})-", source_name or "")
    if m:
        return f"{m.group(1)}-{vid}"
    rows = sb.table("sermons").select("preached_date").eq("youtube_video_id", vid).limit(1).execute().data
    day = rows[0]["preached_date"] if rows and rows[0].get("preached_date") else "undated"
    return f"{day}-{vid}"


def duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def cut_one(sb, row, args):
    vid = row["video_id"]
    print(f"\n{vid}: {row['start_text'][:60]!r} ... {row['end_text'][-50:]!r}")
    seg = sb.table("podcast_segments").select("words").eq("video_id", vid).limit(1).execute().data
    words = flat_words(seg[0].get("words") if seg else None)
    if not words:
        print("  waiting: no Scribe word times yet for this MMM (podcast_segments.words).")
        return "waiting"
    start, end, why = snap(words, row)
    if why:
        print("  FAILED:", why)
        sb.table("podcast_cuts").update({"status": "failed", "note": why[:300], "updated_at": "now()"}).eq("video_id", vid).execute()
        return "failed"
    print(f"  cut {start // 60:.0f}:{start % 60:05.2f} to {end // 60:.0f}:{end % 60:05.2f}"
          f" ({(end - start) / 60:.1f} min)")
    if args.dry_run:
        return "dry"
    shared = bool(gc3_videos.status(vid))
    if shared:
        gc3_videos.start(vid, "podcast")
    try:
        res = _make(sb, row, args, vid, start, end)
    finally:
        if shared and "podcast" in gc3_videos.status(vid).get("busy", {}):
            gc3_videos.stop(vid, "podcast")
    return res


def _make(sb, row, args, vid, start, end):
    with tempfile.TemporaryDirectory() as tmp:
        src, name = find_source(sb, vid, tmp, args.local_dir)
        if not src:
            print("  FAILED: no audio for this MMM in the folder or in storage.")
            return "failed"
        stem = stem_for(sb, vid, name)
        out = os.path.join(tmp, f"{stem}.mp3")
        length = end - start
        fades = f"afade=t=in:st=0:d={FADE_IN},afade=t=out:st={max(0.0, length - FADE_OUT):.2f}:d={FADE_OUT}"
        m = mmm_enhance.enhance(src, out, start=start, seconds=length, extra=fades)
        if not m:
            print("  FAILED: ffmpeg could not make the cut MP3.")
            return "failed"
        secs, size = duration(out), os.path.getsize(out)
        path = f"{CUT_PREFIX}/{stem}.mp3"
        with open(out, "rb") as fh:
            sb.storage.from_(BUCKET).upload(path, fh.read(), {"content-type": "audio/mpeg", "upsert": "true"})
        if args.out:
            os.makedirs(args.out, exist_ok=True)
            shutil.copy(out, os.path.join(args.out, f"{stem}-cut.mp3"))
        print(f"  from {name}: {secs / 60:.1f} min, {size / 1e6:.1f} MB, {m['input_i']} LUFS,"
              f" peak {m['input_tp']} dBTP -> {BUCKET}/{path}")
        vpath = vsize = None
        if args.video_too:
            src_mp4 = find_video(sb, vid, stem, tmp, args.local_dir)
            if not src_mp4:
                print("  video: no MP4 for this MMM yet (the pull was audio only); nothing to cut.")
            else:
                vout = os.path.join(tmp, f"{stem}-cut.mp4")
                if cut_video(src_mp4, out, start, length, vout):
                    import mmm_audio
                    mmm_audio.SB_URL, mmm_audio.SB_KEY = gc3_env.supabase_url(), gc3_env.service_key(required=True)
                    vpath, vsize = f"{CUT_PREFIX}/{stem}.mp4", os.path.getsize(vout)
                    # A re-cut replaces the old file: storage's resumable upload answers
                    # "409 already exists" on its last piece even with x-upsert, so remove it first.
                    try:
                        sb.storage.from_(BUCKET).remove([vpath])
                    except Exception:
                        pass
                    if args.out:
                        shutil.copy(vout, os.path.join(args.out, f"{stem}-cut.mp4"))
                    try:
                        mmm_audio.upload(sb, BUCKET, vpath, vout, "video/mp4")
                        print(f"  video: {duration(vout) / 60:.1f} min, {vsize / 1e6:.0f} MB -> {BUCKET}/{vpath}")
                    except Exception as e:
                        print(f"  video: FAILED to upload ({e}); the audio cut still stands.")
                        vpath = vsize = None
                else:
                    print("  video: FAILED to cut; the audio cut still stands.")
    rec = {"status": "cut", "cut_path": path, "cut_bytes": size, "cut_seconds": round(secs, 2),
           "snapped_start": start, "snapped_end": end, "note": None, "updated_at": "now()"}
    if vpath:
        rec.update({"cut_video_path": vpath, "cut_video_bytes": vsize})
    sb.table("podcast_cuts").update(rec).eq("video_id", vid).execute()
    ep = sb.table("podcast_episodes").select("id").eq("video_id", vid).limit(1).execute().data
    if ep:
        epu = {"audio_path": path, "audio_bytes": size, "duration_seconds": round(secs, 2)}
        if vpath:
            epu.update({"video_path": vpath, "video_bytes": vsize})
        sb.table("podcast_episodes").update(epu).eq("id", ep[0]["id"]).execute()
        print("  episode on the MMM Podcast page now uses the cut MP3.")
    # PD, Dec 16 2026: "Ok Let's do audio only." The podcast is audio only now, so the
    # podcast's part is finished once the cut MP3 is up (no video cut needed).
    if gc3_videos.status(vid):
        gc3_videos.done(vid, "podcast")
        print("  marked podcast done in the shared video folder.")
    return "cut"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--video", help="one YouTube video id")
    ap.add_argument("--dry-run", action="store_true", help="print the exact cut points only")
    ap.add_argument("--local-dir", default=LOCAL_DIR, help="folder with the MMM audio files")
    ap.add_argument("--out", help="also keep each cut MP3 (and MP4) in this folder")
    ap.add_argument("--video-too", action="store_true", help="also cut the MMM's MP4 at the same points")
    a = ap.parse_args()
    if not shutil.which("ffmpeg"):
        print("ERROR: ffmpeg is not installed or not on PATH.")
        return 1
    from supabase import create_client
    sb = create_client(gc3_env.supabase_url(), gc3_env.service_key(required=True))
    q = sb.table("podcast_cuts").select("*").eq("approved", True)
    q = q.eq("video_id", a.video) if a.video else q.eq("status", "ready")
    rows = q.execute().data or []
    print(f"{len(rows)} approved cut(s) to make.")
    tally = {}
    for r in rows:
        res = cut_one(sb, r, a)
        tally[res] = tally.get(res, 0) + 1
    print("\nDone:", ", ".join(f"{v} {k}" for k, v in tally.items()) or "nothing to do")
    if not a.dry_run:
        print("\nShared video folder:")
        gc3_videos.tidy()
    return 1 if tally.get("failed") else 0


if __name__ == "__main__":
    sys.exit(main())
