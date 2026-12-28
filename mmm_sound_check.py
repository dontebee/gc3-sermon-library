"""Monday Morning Manna sound check: how loud the music or noise sits under PD's voice.

PD, Dec 28 2026: pick the best Mannas, and leave out ones where "the sound's bad"
or "the music is too loud". A transcript can't show that, so this measures it.
It reads the audio and changes nothing: no file is edited or uploaded.

Two measures for each MMM, over the span from his first word to his last:

  1. Pauses (always): Scribe's word times (podcast_segments.words) give the gaps
     where nobody is speaking. Music or crowd noise under the message shows up
     there. speech_db is the level while he talks, pause_db the typical level in
     the gaps, and gap_db the difference. A clean room gives a big gap (25 dB or
     more); a music bed under the whole message gives a small one (under 15 dB).
  2. Demucs (only with --demucs): splits the voice from everything else
     (htdemucs, two stems) and measures each with ffmpeg's EBU R128 loudness.
     music_lu is how far the "everything else" stem sits under the voice, in LU.
     Needs Demucs already installed (Stem Studio's Python): pass it as
     STEM_PYTHON or --python. Nothing is installed here.

Results go to public.podcast_sound_check (one row per video, replaced on a re-run).

Usage:
  python mmm_sound_check.py --video id1,id2
  python mmm_sound_check.py --all              # every MMM in podcast_segments
  python mmm_sound_check.py --all --demucs --python C:\\path\\to\\python.exe
"""
import argparse
import array
import datetime
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile

import gc3_env
import mmm_cut

RATE = 8000
MIN_PAUSE = 0.8      # seconds of silence between words that count as a pause
EDGE = 0.15          # trimmed off each side of a pause so word tails don't count


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def pcm(src, start, end):
    """Mono 8 kHz 16-bit samples of src from start to end (seconds)."""
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.2f}", "-to", f"{end:.2f}", "-i", src,
           "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    a = array.array("h")
    a.frombytes(raw[: len(raw) // 2 * 2])
    return a


def rms_db(a, i0, i1):
    i0, i1 = max(0, i0), min(len(a), i1)
    if i1 <= i0:
        return None
    s = 0
    for v in a[i0:i1]:
        s += v * v
    r = math.sqrt(s / (i1 - i0))
    return 20 * math.log10(r / 32768) if r > 0 else -96.0


def median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2


def pause_measure(src, words):
    first, last = words[0][0], words[-1][1]
    a = pcm(src, first, last)
    to_i = lambda t: int((t - first) * RATE)
    speech, pauses = [], []
    run_s, run_e = words[0][0], words[0][1]
    for s, e, _ in words[1:]:
        if s - run_e >= MIN_PAUSE:
            speech.append((run_s, run_e))
            pauses.append((run_e + EDGE, s - EDGE))
            run_s = s
        run_e = max(run_e, e)
    speech.append((run_s, run_e))
    sp = [rms_db(a, to_i(x), to_i(y)) for x, y in speech if y - x > 1.0]
    pa = [rms_db(a, to_i(x), to_i(y)) for x, y in pauses if y - x > 0.3]
    sdb, pdb = median(sp), median(pa)
    loud = sum(1 for p in pa if p is not None and sdb is not None and p > sdb - 15)
    return {
        "speech_db": round(sdb, 1) if sdb is not None else None,
        "pause_db": round(pdb, 1) if pdb is not None else None,
        "gap_db": round(sdb - pdb, 1) if sdb is not None and pdb is not None else None,
        "pause_count": len(pa),
        "loud_pause_share": round(loud / len(pa), 3) if pa else None,
        "span_seconds": round(last - first, 1),
    }


def lufs(path):
    res = run(["ffmpeg", "-hide_banner", "-nostats", "-i", path, "-af", "ebur128", "-f", "null", "-"])
    m = re.findall(r"I:\s+(-?[\d.]+) LUFS", res.stderr or "")
    return float(m[-1]) if m else None


def demucs_measure(src, words, python, tmp):
    first, last = words[0][0], words[-1][1]
    clip = os.path.join(tmp, "span.wav")
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{first:.2f}", "-to", f"{last:.2f}", "-i", src,
         "-ac", "2", "-ar", "44100", clip])
    out = os.path.join(tmp, "sep")
    res = run([python, "-m", "demucs", "--two-stems", "vocals", "-n", "htdemucs", "-o", out, clip])
    voc = os.path.join(out, "htdemucs", "span", "vocals.wav")
    rest = os.path.join(out, "htdemucs", "span", "no_vocals.wav")
    if not (os.path.exists(voc) and os.path.exists(rest)):
        tail = (res.stderr or "").strip().splitlines()[-2:]
        print("  demucs: no stems;", " | ".join(tail))
        return {}
    v, r = lufs(voc), lufs(rest)
    return {"voice_lufs": v, "music_lufs": r,
            "music_lu": round(v - r, 1) if v is not None and r is not None else None}


def check(sb, vid, args):
    seg = sb.table("podcast_segments").select("words").eq("video_id", vid).limit(1).execute().data
    words = mmm_cut.flat_words(seg[0].get("words") if seg else None)
    if len(words) < 50:
        print(f"{vid}: no word times yet; skipped.")
        return False
    with tempfile.TemporaryDirectory() as tmp:
        src, name = mmm_cut.find_source(sb, vid, tmp, os.path.join(tmp, "none"))
        if not src:
            print(f"{vid}: no audio on this PC or in storage; skipped.")
            return False
        row = {"video_id": vid, "source": name, "method": "pauses"}
        row.update(pause_measure(src, words))
        if args.demucs and args.python:
            row.update(demucs_measure(src, words, args.python, tmp))
            if row.get("music_lu") is not None:
                row["method"] = "pauses+demucs"
        row["measured_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        sb.table("podcast_sound_check").upsert(row).execute()
        print(f"{vid}: speech {row['speech_db']} dB, pauses {row['pause_db']} dB, gap {row['gap_db']} dB"
              + (f", music {row['music_lu']} LU under the voice" if row.get("music_lu") is not None else ""))
        return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--video", help="one or more YouTube video ids, joined by commas")
    ap.add_argument("--all", action="store_true", help="every MMM that has word times")
    ap.add_argument("--demucs", action="store_true", help="also split voice from music with Demucs")
    ap.add_argument("--python", default=os.environ.get("STEM_PYTHON"), help="the Python that has Demucs")
    args = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is not on PATH")
    from supabase import create_client
    sb = create_client(gc3_env.supabase_url(), gc3_env.service_key(required=True))
    if args.all:
        ids = [r["video_id"] for r in sb.table("podcast_segments").select("video_id").execute().data]
    else:
        ids = [v.strip() for v in (args.video or "").split(",") if v.strip()]
    ok = sum(1 for v in ids if check(sb, v, args))
    print(f"\nDone: {ok} of {len(ids)} measured.")


if __name__ == "__main__":
    main()
