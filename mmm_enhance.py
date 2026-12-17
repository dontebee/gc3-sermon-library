"""Monday Morning Manna audio cleanup: a livestream MP3 brought toward podcast level.

PD, Dec 16 2026, on Adobe Podcast's enhance feature: "let's work on something
like that... and add it to the mana stuff."

Free and local. Two levels:

  clean   ffmpeg only, nothing to install: rumble cut, steady-noise removal
          that follows the room, a little less mud, a little more presence,
          softer "s" sounds, gentle leveling. Since Dec 16 2026 this is PD's
          approved "matched v3" sound at -13 LUFS (see CLEAN_CHAIN).
  ai      the same, after DeepFilterNet (a free, open-source voice cleanup
          model that runs on the PC's processor) takes out room noise and
          echo first. Only used when DeepFilterNet is installed.

The original YouTube audio is never changed: it stays in podcast-originals.

  python mmm_enhance.py --in original.webm --out cleaned.mp3 [--ai]
  python mmm_enhance.py --sample kb6oEqmXs1Q [--ai] --out-dir C:/Users/donte/Desktop/mmm-sample
      downloads that MMM's original from podcast-originals, makes a 90-second
      before (today's processing) and after (cleaned) clip, uploads both to
      podcast/mmm/samples/ and prints their addresses, and saves the whole
      cleaned episode in --out-dir. Never prints a key.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

TARGET_LUFS, TARGET_TP, TARGET_LRA = -16.0, -1.0, 11.0
MP3_BITRATE, SAMPLE_RATE = "128k", "44100"

# PD's approved sound (Dec 16 2026): "matched v3", loud and full like Craig
# Groeschel's leadership podcast but smoothed on his loud, emotional moments
# ("I like the Less Muddy clip, but it still seems a little harsh. Can you
# smooth it out some, just a little bit?"). Tuned on the Dec 14 original.
#
# The dynamic EQs' thresholds are plain levels, so every episode is first set
# to the level that clip was tuned at (PRE_LUFS), then shaped, then brought to
# about -13 LUFS by driving an oversampled limiter as hard as v3 did, which that keeps peaks under -1 dBTP.
# Levels are measured on the mono audio this script works in. v3 was shaped
# and limited in stereo, then folded to mono, which adds 3 dB after the
# limiter; the +3.01 dB after the limiter does the same, so peaks land near -1 dBTP
# and loudness near -13 LUFS, as in the clip PD approved.
PRE_LUFS, INTO_LIMITER_LUFS = -29.0, -11.9
CLEAN_CHAIN = ",".join([
    "highpass=f=50",                                   # rumble under the voice
    "equalizer=f=90:t=q:w=0.9:g=7.5",                  # weight and warmth
    "equalizer=f=180:t=q:w=1:g=1",
    "equalizer=f=350:t=q:w=1.2:g=-3.5",                # less mud ("Less Muddy")
    "equalizer=f=700:t=q:w=1:g=1",
    "equalizer=f=1500:t=q:w=1:g=-2",
    "equalizer=f=3000:t=q:w=1:g=-2.5",                 # a little less edge
    "equalizer=f=5000:t=q:w=1:g=-4.5",
    # cuts 3.2 kHz only when it gets loud: the harshness when PD pushes
    "adynamicequalizer=dfrequency=3200:dqfactor=1.2:tfrequency=3200:tqfactor=1.2:threshold=0.012"
    ":ratio=3:range=5:attack=5:release=120:mode=cutabove",
    # softens sharp "s" sounds only when they get sharp
    "adynamicequalizer=dfrequency=6500:dqfactor=1.5:tfrequency=6500:tqfactor=1.5:threshold=0.01"
    ":ratio=3:range=6:attack=2:release=80:mode=cutabove",
    "acompressor=threshold=-24dB:ratio=2.5:attack=15:release=250:makeup=4",   # even out loud and soft
    "acompressor=threshold=-10dB:ratio=1.5:attack=20:release=150",            # a light second pass
])
# The limiter's ceiling, in dB, before the +3.01 dB. v3 used 0.63 (-4.0 dB),
# but whole episodes then peaked at -0.7 to -0.8 dBTP once MP3 encoding added
# its overshoot, so enhance() now checks the MP3 and, if a peak is above
# MAX_TP, lowers the ceiling by the overshoot and adds that much drive (so the
# loudness stays near MATCH_LUFS) and makes it again, up to MAX_PASSES times.
CEILING_DB, MATCH_LUFS, MAX_TP, MAX_PASSES = -4.5, -13.0, -1.0, 4


def _limiter(ceiling_db):
    return (f"aresample=192000,alimiter=limit={10 ** (ceiling_db / 20):.4f}:attack=7:release=150:level=false,"
            "aresample=44100,volume=3.01dB")


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def _loudnorm_measure(src, pre):
    af = (pre + "," if pre else "") + f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}:print_format=json"
    res = run(["ffmpeg", "-hide_banner", "-nostats", "-i", src, "-af", af, "-f", "null", "-"])
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", res.stderr or "", re.S)
    return json.loads(m.group(0)) if m else None


def _loudnorm(m):
    if not m:
        return f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
    return (f"loudnorm=I={TARGET_LUFS}:TP={TARGET_TP}:LRA={TARGET_LRA}"
            f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
            f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")


def deepfilter_available():
    return bool(shutil.which("deepFilter"))


def _deepfilter(src_wav, workdir):
    """DeepFilterNet's own command; writes <name>_DeepFilterNet3.wav into workdir."""
    res = run(["deepFilter", "--output-dir", workdir, src_wav])
    hits = [os.path.join(workdir, f) for f in os.listdir(workdir) if f.endswith(".wav") and "DeepFilter" in f]
    if res.returncode != 0 or not hits:
        print("  DeepFilterNet did not run; using the ffmpeg cleanup alone.")
        for ln in (res.stderr or "").strip().splitlines()[-3:]:
            print("   ", ln)
        return None
    return hits[0]


def enhance(src, dst, ai=False, start=None, seconds=None, extra=""):
    """Clean src into a podcast MP3 at dst (matched v3). Returns the measured loudness after, or None.

    extra: more ffmpeg filters run after the cleanup and before loudness (the
    podcast cut uses it for its short fade in and fade out).
    """
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "in.wav")
        cut = (["-ss", str(start)] if start is not None else []) + (["-t", str(seconds)] if seconds else [])
        # DeepFilterNet works at 48 kHz.
        r = run(["ffmpeg", "-hide_banner", "-nostats", "-y", *cut, "-i", src, "-vn", "-ac", "1", "-ar", "48000", wav])
        if r.returncode != 0:
            print("  ffmpeg could not read", src)
            return None
        work = wav
        if ai:
            if deepfilter_available():
                work = _deepfilter(wav, tmp) or wav
            else:
                print("  DeepFilterNet is not installed; using the ffmpeg cleanup alone.")
        m0 = _loudnorm_measure(work, "")
        if not m0:
            print("  ffmpeg could not measure", src)
            return None
        pre = PRE_LUFS - float(m0["input_i"])
        chain = f"volume={pre:.2f}dB," + CLEAN_CHAIN + ("," + extra if extra else "")
        m1 = _loudnorm_measure(work, chain)
        gain = INTO_LIMITER_LUFS - float(m1["input_i"]) if m1 else 0.0
        ceiling, m = CEILING_DB, None
        for n in range(MAX_PASSES):
            af = chain + f",volume={gain:.2f}dB," + _limiter(ceiling)
            r = run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", work, "-af", af,
                     "-ac", "1", "-ar", SAMPLE_RATE, "-c:a", "libmp3lame", "-b:a", MP3_BITRATE, dst])
            if r.returncode != 0 or not os.path.exists(dst):
                for ln in (r.stderr or "").strip().splitlines()[-4:]:
                    print("  ffmpeg:", ln)
                return None
            m = _loudnorm_measure(dst, "")
            if not m:
                return None
            tp, i = float(m["input_tp"]), float(m["input_i"])
            over = max(0.0, tp - (MAX_TP - 0.1))       # aim 0.1 dB under, for margin
            short = MATCH_LUFS - i if abs(MATCH_LUFS - i) > 0.25 else 0.0
            # the limiter soaks up about half of any extra drive, so ask for twice the shortfall
            if tp <= MAX_TP and not short:
                break
            if n < MAX_PASSES - 1:
                print(f"  pass {n + 1}: {i:.2f} LUFS, peak {tp:.2f} dBTP; adjusting")
                ceiling -= over
                gain += over + 2 * short
        if m and float(m["input_tp"]) > MAX_TP:
            print(f"  WARNING: peak still {m['input_tp']} dBTP after {MAX_PASSES} passes")
    return m


def plain(src, dst, start=None, seconds=None):
    """Today's processing (loudness only), for the before clip."""
    cut = (["-ss", str(start)] if start is not None else []) + (["-t", str(seconds)] if seconds else [])
    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "in.wav")
        run(["ffmpeg", "-hide_banner", "-nostats", "-y", *cut, "-i", src, "-vn", "-ac", "1", "-ar", SAMPLE_RATE, wav])
        m = _loudnorm_measure(wav, "")
        r = run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", wav, "-af", _loudnorm(m) + ",alimiter=limit=0.85:level=false",
                 "-ac", "1", "-ar", SAMPLE_RATE, "-c:a", "libmp3lame", "-b:a", MP3_BITRATE, dst])
    return r.returncode == 0


def sample(video_id, out_dir, ai):
    import gc3_env
    from supabase import create_client
    url = gc3_env.supabase_url()
    sb = create_client(url, gc3_env.service_key(required=True))
    found = [o for o in sb.storage.from_("podcast-originals").list("mmm") if video_id in o.get("name", "")]
    if not found:
        print(f"No original audio for {video_id} in podcast-originals.")
        return 1
    name = found[0]["name"]
    stem = os.path.splitext(name)[0]
    os.makedirs(out_dir, exist_ok=True)
    orig = os.path.join(out_dir, name)
    with open(orig, "wb") as fh:
        fh.write(sb.storage.from_("podcast-originals").download(f"mmm/{name}"))
    print("original:", name, f"{os.path.getsize(orig) / 1e6:.1f} MB")

    # 90 seconds from ten minutes in: PD preaching, not the opening music.
    before = os.path.join(out_dir, f"{stem}-before.mp3")
    after = os.path.join(out_dir, f"{stem}-after.mp3")
    plain(orig, before, start=600, seconds=90)
    enhance(orig, after, ai=ai, start=600, seconds=90)
    full = os.path.join(out_dir, f"{stem}-cleaned.mp3")
    m = enhance(orig, full, ai=ai)
    print("whole episode cleaned:", full, f"({m['input_i']} LUFS, peak {m['input_tp']} dBTP)" if m else "")

    for local in (before, after):
        path = f"mmm/samples/{os.path.basename(local)}"
        with open(local, "rb") as fh:
            sb.storage.from_("podcast").upload(path, fh.read(), {"content-type": "audio/mpeg", "upsert": "true"})
        print("listen:", f"{url.rstrip('/')}/storage/v1/object/public/podcast/{path}")
    print("cleanup used:", "DeepFilterNet + ffmpeg" if ai and deepfilter_available() else "ffmpeg")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--in", dest="src")
    ap.add_argument("--out")
    ap.add_argument("--sample", help="a video id: before/after clips from its saved original")
    ap.add_argument("--out-dir", default=".")
    ap.add_argument("--ai", action="store_true", help="run DeepFilterNet first, when installed")
    a = ap.parse_args()
    if not shutil.which("ffmpeg"):
        print("ERROR: ffmpeg is not installed or not on PATH.")
        return 1
    if a.sample:
        return sample(a.sample, a.out_dir, a.ai)
    if a.src and a.out:
        m = enhance(a.src, a.out, ai=a.ai)
        print("cleaned:", a.out, m and f"{m['input_i']} LUFS")
        return 0 if m else 1
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
