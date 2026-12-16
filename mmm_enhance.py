"""Monday Morning Manna audio cleanup: a livestream MP3 brought toward podcast level.

PD, Dec 16 2026, on Adobe Podcast's enhance feature: "let's work on something
like that... and add it to the mana stuff."

Free and local. Two levels:

  clean   ffmpeg only, nothing to install: rumble cut, steady-noise removal
          that follows the room, a little less mud, a little more presence,
          softer "s" sounds, gentle leveling, then Apple's -16 LUFS.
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

# The cleanup chain, in order. Gentle on purpose: a voice that sounds
# processed is worse than a little room noise.
CLEAN_CHAIN = ",".join([
    "highpass=f=75",                                   # rumble, mic bumps, HVAC
    "lowpass=f=15000",                                 # hiss above the voice
    "afftdn=nr=10:nf=-42:tn=1",                        # steady noise, tracked as the room changes
    "equalizer=f=250:t=q:w=1.0:g=-2",                  # less mud
    "equalizer=f=3500:t=q:w=1.2:g=2",                  # more presence and clarity
    "deesser=i=0.35:m=0.5:f=0.5",                      # softer "s" sounds
    "acompressor=threshold=-21dB:ratio=2.5:attack=15:release=250:makeup=2",  # even out loud and soft
])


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
    """Clean src into a podcast MP3 at dst. Returns the measured loudness after, or None.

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
        chain = CLEAN_CHAIN + ("," + extra if extra else "")
        m = _loudnorm_measure(work, chain)
        af = chain + "," + _loudnorm(m) + ",alimiter=limit=0.85:level=false"
        r = run(["ffmpeg", "-hide_banner", "-nostats", "-y", "-i", work, "-af", af,
                 "-ac", "1", "-ar", SAMPLE_RATE, "-c:a", "libmp3lame", "-b:a", MP3_BITRATE, dst])
        if r.returncode != 0 or not os.path.exists(dst):
            for ln in (r.stderr or "").strip().splitlines()[-4:]:
                print("  ffmpeg:", ln)
            return None
    return _loudnorm_measure(dst, "")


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
