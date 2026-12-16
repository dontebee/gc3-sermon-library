"""Monday: cut one 30 to 90 second clip from Sunday's sermon for the paid ad.

Picks the strongest single moment from this week's PD Sunday services, cuts it
from the YouTube video with burned-in captions and a 3 second end card, and
files it for the Hub. The Hub (gc3-intranet / Northstar) does the rest: it
uploads the clip to YouTube and puts it into the ad. This job stops at "two
MP4s in the sermon-clips bucket and one ns_sermon_clips row with status
'ready'". It never touches an ad account and sends nothing to anyone.

What it does, in order:
  1. Reads the switch: app_config key 'sermon_clip_ad'. Anything but exactly
     'on' (missing row, unreachable database, 'off', 'On') means stop here,
     before any download. Fail closed.
  2. Finds this week's PD services (last 8 days, Sunday only, no #MMM, no
     guest preachers). No PD service this week is a clean exit.
  3. One clip per Sunday: if any of that Sunday's video ids already has a row
     in ns_sermon_clips, stop.
  4. Pulls YouTube's English auto-captions and reads the per-word timings.
  5. Asks Claude for ONE continuous 30 to 90 second moment and the ad copy,
     checks it in code (length, timing, copy rules), retries once with the
     reasons, and gives up loudly if it is still wrong.
  6. Downloads only that section of the video and renders a 16:9 and a 9:16
     version. The 9:16 never crops: the full frame sits over a blurred copy
     of itself, and the captions go in the band below it, never on a face.
  7. Uploads both files and inserts the row.
  8. Sunday moments (PD, 16 Dec 2026: "let's build 3 to 5 of the most
     powerful moments... the same thing that we would use for the ad is what
     we would put in the content page as well"). The same pick also names up
     to four more moments. With app_config sermon_clip_moments = 'on' (its
     own switch, off by default), each is cut as a vertical reel and filed in
     sermon_moments with the ad clip as rank 1, for the Hub's content page.
     Their caption draft is the moment's own first sentence, word for word.
     Nothing here posts anywhere.

Env vars:
  SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY   the database (the
        NEXT_PUBLIC_SUPABASE_URL / SUPABASE_SERVICE_KEY spellings also work)
  ANTHROPIC_API_KEY   picks the moment and writes the ad copy (required)
Optional:
  CLIP_MODEL          model for the pick (default claude-sonnet-5-5)
  YT_COOKIES          path to a cookies.txt file, same as weekly_update.py
  DRY_RUN             "1" to do everything but the storage and database
                      writes; the MP4s and a JSON summary go to ./clip_out/
"""
import datetime
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

import gc3_env

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_PATH = os.path.join(HERE, "fonts", "PlayfairDisplay-Medium.ttf")
FONT_NAME = "Playfair Display Medium"   # the family name inside the file

SWITCH_KEY = "sermon_clip_ad"
OFF_MESSAGE = "sermon_clip_ad is off; nothing done"
TABLE = "ns_sermon_clips"
MOMENTS_SWITCH = "sermon_clip_moments"
MOMENTS_TABLE = "sermon_moments"
MAX_MORE = 4                      # the ad clip plus up to four: 3 to 5 in all
BUCKET = "sermon-clips"
LOOKBACK_DAYS = 8
MIN_CLIP, MAX_CLIP = 30.0, 90.0   # seconds of sermon, before the end card
PAD = 0.25                        # breath before the first word, after the last
SECTION_PAD = 2.0                 # extra seconds downloaded on each side
END_CARD_SECONDS = 3
END_CARD_BG, END_CARD_FG = "0x101010", "0xE0E0E0"
DEFAULT_MODEL = "claude-sonnet-5-5"

DRY_RUN = os.environ.get("DRY_RUN", "").strip() in ("1", "true", "yes")
OUT_DIR = os.path.join(os.getcwd(), "clip_out")
COOKIES = os.environ.get("YT_COOKIES")


# ---------------------------------------------------------------------------
# The switch and the database
# ---------------------------------------------------------------------------

def connect():
    """A Supabase client, or None when there is no way to reach the database.

    None is not an error here: it reads as "switch off", which is the point.
    """
    try:
        key = gc3_env.service_key(required=False)
    except SystemExit:          # a key with the wrong shape
        return None
    if not key:
        return None
    try:
        from supabase import create_client
        return create_client(gc3_env.supabase_url(), key)
    except Exception as e:
        print(f"  could not connect to Supabase ({e})")
        return None


def switch_is_on(client, key=SWITCH_KEY):
    """True only when app_config says exactly 'on'. Every failure is off."""
    if client is None:
        return False
    try:
        rows = (client.table("app_config").select("value")
                .eq("key", key).limit(1).execute().data) or []
    except Exception as e:
        print(f"  could not read app_config ({e})")
        return False
    return bool(rows) and rows[0].get("value") == "on"


def this_weeks_services(client, today=None):
    """PD's services from the most recent Sunday in the last 8 days.

    Sunday only: a paid ad should come from the Sunday message, not a
    Wednesday class or a Monday Morning Manna (#MMM, excluded by title too).
    Guest preachers are skipped by speaker, so a Sunday where a guest had
    the 11:30 still yields PD's 9:19 if he preached it.
    """
    today = today or datetime.date.today()
    since = (today - datetime.timedelta(days=LOOKBACK_DAYS)).isoformat()
    rows = (client.table("sermons")
            .select("id,youtube_video_id,title,preached_date,speaker,duration_seconds")
            .eq("speaker", "PD").gte("preached_date", since)
            .not_.is_("youtube_video_id", "null")
            .order("preached_date", desc=True).execute().data) or []
    return pick_sunday(rows)


def pick_sunday(rows):
    """The rows from the latest Sunday, longest service first."""
    keep = [r for r in rows if "#mmm" not in (r.get("title") or "").lower()
            and (r.get("speaker") or "") == "PD" and r.get("youtube_video_id")]
    sundays = sorted({r["preached_date"] for r in keep
                      if datetime.date.fromisoformat(str(r["preached_date"])[:10]).weekday() == 6},
                     reverse=True)
    if not sundays:
        return []
    day = sundays[0]
    out = [r for r in keep if r["preached_date"] == day]
    return sorted(out, key=lambda r: -(r.get("duration_seconds") or 0))


def already_clipped(client, video_ids):
    rows = (client.table(TABLE).select("source_video_id")
            .in_("source_video_id", list(video_ids)).execute().data) or []
    return [r["source_video_id"] for r in rows]


# ---------------------------------------------------------------------------
# YouTube: captions and the video section (same cookie-aware yt-dlp call as
# weekly_update.py; copied rather than imported because importing that module
# connects to the database and runs its own setup)
# ---------------------------------------------------------------------------

def yt(args):
    base = ["yt-dlp", "--ignore-errors", "--retries", "3"]
    if COOKIES:
        base += ["--cookies", COOKIES]
    try:
        return subprocess.run(base + args, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        print("ERROR: yt-dlp is not installed or not on PATH.")
        sys.exit(1)


def fetch_captions(video_id, outdir):
    """English auto-captions. en-orig is the raw speech track, which is the one
    that carries per-word timings, so it wins when both come back."""
    res = yt(["--skip-download", "--write-auto-subs", "--sub-langs", "en,en-orig",
              "--sub-format", "vtt", "-o", os.path.join(outdir, "%(id)s"),
              f"https://www.youtube.com/watch?v={video_id}"])
    hits = sorted(glob.glob(os.path.join(outdir, f"{video_id}*.vtt")),
                  key=lambda p: 0 if "en-orig" in p else 1)
    if not hits:
        for ln in (res.stderr or "").strip().splitlines()[-2:]:
            print("  yt-dlp:", ln)
    return hits[0] if hits else None


def download_section(video_id, start, end, outdir):
    """Download only [start-2s, end+2s]. Returns (path, offset of `start`
    inside that file). Falls back to the whole video when sections fail."""
    url = f"https://www.youtube.com/watch?v={video_id}"
    fmt = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b"
    s = max(0.0, start - SECTION_PAD)
    e = end + SECTION_PAD
    sec_dir = os.path.join(outdir, "section")
    os.makedirs(sec_dir, exist_ok=True)
    res = yt(["-f", fmt, "--merge-output-format", "mp4", "--no-playlist",
              "--download-sections", f"*{s:.2f}-{e:.2f}", "--force-keyframes-at-cuts",
              "-o", os.path.join(sec_dir, "src.%(ext)s"), url])
    hits = glob.glob(os.path.join(sec_dir, "src.*"))
    if hits and probe_duration(hits[0]) >= (end - start):
        return hits[0], start - s
    print("  section download failed; downloading the whole video instead")
    for ln in (res.stderr or "").strip().splitlines()[-2:]:
        print("  yt-dlp:", ln)
    full_dir = os.path.join(outdir, "full")
    os.makedirs(full_dir, exist_ok=True)
    res = yt(["-f", fmt, "--merge-output-format", "mp4", "--no-playlist",
              "-o", os.path.join(full_dir, "src.%(ext)s"), url])
    hits = glob.glob(os.path.join(full_dir, "src.*"))
    if not hits:
        for ln in (res.stderr or "").strip().splitlines()[-3:]:
            print("  yt-dlp:", ln)
        return None, None
    return hits[0], start


# ---------------------------------------------------------------------------
# Captions into timed words
# ---------------------------------------------------------------------------

_TS = r"(?:\d+:)?\d{2}:\d{2}\.\d{3}"
CUE_RE = re.compile(rf"^({_TS})\s+-->\s+({_TS})")
TAG_TS = re.compile(rf"<({_TS})>")


def secs(ts):
    parts = ts.split(":")
    s = float(parts[-1])
    if len(parts) >= 2:
        s += int(parts[-2]) * 60
    if len(parts) == 3:
        s += int(parts[0]) * 3600
    return s


def _is_noise(tok):
    return tok.startswith("[") and tok.endswith("]")   # [Music], [Applause]


def parse_vtt_words(text):
    """Timed words from a WebVTT caption file: [{"w", "start", "end"}, ...].

    YouTube's auto-captions roll: each line shows up once with per-word
    timestamps (hello<00:00:01.230><c> world</c>) and again plain, as the
    line above the next one. Only the timed copies are read. A file with no
    word timings at all (a human-made caption track) falls back to spreading
    each new line evenly across its cue.
    """
    cues, cur = [], None
    for raw in text.splitlines():
        line = raw.replace("﻿", "")
        m = CUE_RE.match(line.strip())
        if m:
            cur = (secs(m.group(1)), secs(m.group(2)), [])
            cues.append(cur)
            continue
        # Text belongs to the latest cue. Blank lines are not trusted to end
        # one: YouTube puts " " lines inside cues, and a copy that lost its
        # trailing spaces turns them into real blanks.
        text_line = line.strip()
        if cur is None or not text_line or text_line.startswith(("NOTE", "STYLE")):
            continue
        if text_line.isdigit():  # a numbered cue id on the line above the timing
            continue
        cur[2].append(text_line)

    words = []
    timed = any(TAG_TS.search(ln) for c in cues for ln in c[2])
    if timed:
        for start, end, lines in cues:
            for ln in lines:
                if not TAG_TS.search(ln):
                    continue
                parts = TAG_TS.split(ln)        # [text, ts, text, ts, text...]
                segs = [(start, parts[0])] + [(secs(parts[i]), parts[i + 1])
                                              for i in range(1, len(parts), 2)]
                for t, seg in segs:
                    for tok in re.sub(r"<[^>]+>", "", seg).split():
                        if not _is_noise(tok):
                            words.append({"w": tok, "start": t, "cue_end": end})
    else:
        recent = []
        for start, end, lines in cues:
            new = []
            for ln in lines:
                ln = re.sub(r"<[^>]+>", "", ln).strip()
                if ln and ln not in recent:
                    new.append(ln)
                    recent = (recent + [ln])[-3:]
            toks = [t for ln in new for t in ln.split() if not _is_noise(t)]
            step = (end - start) / max(1, len(toks))
            for k, tok in enumerate(toks):
                words.append({"w": tok, "start": start + k * step, "cue_end": end})

    words.sort(key=lambda w: w["start"])
    out = []
    for i, w in enumerate(words):
        nxt = words[i + 1]["start"] if i + 1 < len(words) else w["cue_end"]
        end = min(nxt, w["cue_end"]) if nxt > w["start"] else w["cue_end"]
        end = max(end, w["start"] + 0.05)
        out.append({"w": w["w"], "start": round(w["start"], 3), "end": round(end, 3)})
    return out


def build_lines(words, prefix):
    """Group words into short numbered lines for the model: A0001, A0002...

    A line breaks at a pause of a second or more, at 12 words, or at 6
    seconds, so a line boundary is always a word boundary and the model's
    pick maps straight back to word times.
    """
    lines, cur = [], []

    def flush():
        if cur:
            lines.append({"id": f"{prefix}{len(lines) + 1:04d}",
                          "start": cur[0]["start"], "end": cur[-1]["end"],
                          "words": list(cur),
                          "text": " ".join(w["w"] for w in cur)})
            cur.clear()

    for w in words:
        if cur and (w["start"] - cur[-1]["end"] >= 1.0 or len(cur) >= 12
                    or w["start"] - cur[0]["start"] >= 6.0):
            flush()
        cur.append(w)
    flush()
    return lines


def mmss(t):
    return f"{int(t // 60):02d}:{t % 60:04.1f}"


def numbered_transcript(lines):
    return "\n".join(f"{ln['id']} [{mmss(ln['start'])}] {ln['text']}" for ln in lines)


def clip_from_lines(index, start_id, end_id):
    """Map the model's start and end line ids to word times.

    Returns (clip, errors). clip has start/end (snapped to the first and last
    word, padded PAD seconds), the raw speech duration and the clip's words.
    """
    errors = []
    a, b = index.get(str(start_id)), index.get(str(end_id))
    if not a or not b:
        return None, [f"unknown line id(s): start_line={start_id!r}, end_line={end_id!r}"]
    if a["svc"] != b["svc"]:
        return None, ["start_line and end_line are in different services; pick one continuous stretch"]
    if a["pos"] > b["pos"]:
        return None, ["end_line comes before start_line"]
    lines = index["_lines"][a["svc"]][a["pos"]:b["pos"] + 1]
    words = [w for ln in lines for w in ln["words"]]
    first, last = words[0]["start"], words[-1]["end"]
    speech = last - first
    if speech < MIN_CLIP or speech > MAX_CLIP:
        errors.append(f"the pick runs {speech:.1f} seconds; it must be {MIN_CLIP:.0f} to {MAX_CLIP:.0f}")
    clip = {"svc": a["svc"], "start": round(max(0.0, first - PAD), 3),
            "end": round(last + PAD, 3), "speech_seconds": round(speech, 2),
            "words": words, "transcript": " ".join(w["w"] for w in words)}
    return clip, errors


def index_lines(lines_by_svc):
    idx = {"_lines": lines_by_svc}
    for svc, lines in lines_by_svc.items():
        for pos, ln in enumerate(lines):
            idx[ln["id"]] = {"svc": svc, "pos": pos}
    return idx


# ---------------------------------------------------------------------------
# Ad copy rules (Google's editorial policy plus the GC3 house rules from
# gc3-clip-pipeline's copy_lint.py)
# ---------------------------------------------------------------------------

LIMITS = {"headline": 40, "long_headline": 90, "description": 90}
BANNED = [r"\bdrop(?:ped|s|ping)?\b", r"\bdivin(?:e|ely|ity)\b"]
PRESS_RELEASE = ["excited to announce", "join us", "don't miss", "dont miss",
                 "check out our", "new sermon", "now available", "tune in",
                 "powerful message", "anointed", "mark your calendar",
                 "in this message", "in this sermon", "latest message",
                 "we invite you", "life-changing", "life changing", "must-see",
                 "must see", "you won't believe", "you will not believe",
                 "click here", "this one thing", "shocking"]
SURVEILLANCE = [r"\bi noticed\b", r"\bwe noticed\b", r"\bi saw that you\b",
                r"\bwe've been watching\b", r"\bwe have been watching\b"]
# Claims about the person watching ("you are struggling", "are you lonely?").
# Google treats these as personal-hardship assertions, and the house says God
# does the seeing, not the church.
VIEWER_CLAIMS = [r"\byou(?:'re| are| feel| have been|'ve been| seem)\b",
                 r"\bare you (?:struggling|hurting|lonely|alone|lost|broken|"
                 r"depressed|anxious|tired|stuck|sad|grieving)\b"]


def lint_ad_copy(pick):
    """Every reason the three ad texts would be refused. Empty list = clean."""
    problems = []
    for field, limit in LIMITS.items():
        text = pick.get(field)
        if not isinstance(text, str) or not text.strip():
            problems.append(f"{field} is empty")
            continue
        low = text.lower()
        if len(text) > limit:
            problems.append(f"{field} is {len(text)} characters (limit {limit})")
        if "\n" in text:
            problems.append(f"{field} has a line break")
        caps = re.findall(r"\b[A-Z]{3,}\b", text)
        if caps:
            problems.append(f"{field} has ALL CAPS word(s) {caps} (Google disapproves capitalization)")
        if "—" in text or "–" in text:
            problems.append(f"{field} has an em or en dash (use a comma or colon)")
        for pat in BANNED:
            for m in re.finditer(pat, low):
                problems.append(f'{field} uses the banned word "{m.group(0)}"')
        for ph in PRESS_RELEASE:
            if ph in low:
                problems.append(f'{field} sounds like a press release or clickbait ("{ph}")')
        for pat in SURVEILLANCE:
            if re.search(pat, low):
                problems.append(f"{field} uses the surveillance voice")
        for pat in VIEWER_CLAIMS:
            m = re.search(pat, low)
            if m:
                problems.append(f'{field} makes a claim about the viewer ("{m.group(0)}")')
        if field in ("headline", "long_headline") and "!" in text:
            problems.append(f"{field} has an exclamation mark (not allowed in headlines)")
        if field == "description" and text.count("!") > 1:
            problems.append("description has more than one exclamation mark")
    return problems


# Giving logistics inside the clip itself. "Offering" is not here on purpose:
# PD preaches on offerings (Thanks Giving, Nov 2026) and that is fair game.
GIVING_LOGISTICS = ["cash app", "cashapp", "text to give", "give online",
                    "venmo", "zelle", "giving kiosk", "envelope"]


def _norm(s):
    return re.findall(r"[a-z0-9']+", s.lower().replace("\u2019", "'"))


def validate_pick(pick, index):
    """Check the model's answer. Returns (clip, errors)."""
    if not isinstance(pick, dict):
        return None, ["no JSON object came back"]
    clip, errors = clip_from_lines(index, pick.get("start_line"), pick.get("end_line"))
    errors += lint_ad_copy(pick)
    for f in ("hook", "reason"):
        if not str(pick.get(f) or "").strip():
            errors.append(f"{f} is empty")
    if clip:
        hook = _norm(str(pick.get("hook") or ""))[:3]
        opening = _norm(clip["transcript"])[:25]
        if hook and not any(opening[i:i + len(hook)] == hook for i in range(len(opening))):
            errors.append("hook does not match the first words of the clip; quote the opening verbatim")
        low = clip["transcript"].lower()
        for ph in GIVING_LOGISTICS:
            if ph in low:
                errors.append(f'the clip includes giving logistics ("{ph}")')
    return clip, errors


# ---------------------------------------------------------------------------
# The pick
# ---------------------------------------------------------------------------

PICK_TOOL = {
    "name": "save_pick",
    "description": "Save the one chosen sermon moment and its ad copy.",
    "input_schema": {
        "type": "object",
        "properties": {
            "start_line": {"type": "string", "description": "Line id where the clip starts, e.g. A0412."},
            "end_line": {"type": "string", "description": "Line id where the clip ends (inclusive), same service letter."},
            "hook": {"type": "string", "description": "The clip's first sentence, verbatim from the transcript."},
            "reason": {"type": "string", "description": "One or two sentences: why a stranger would stop for this."},
            "headline": {"type": "string", "description": "Ad headline, 40 characters or fewer."},
            "long_headline": {"type": "string", "description": "Ad long headline, 90 characters or fewer."},
            "description": {"type": "string", "description": "Ad description, 90 characters or fewer."},
            "more": {
                "type": "array",
                "description": "Two to four more moments for vertical reels, best first. Same rules, no overlap.",
                "items": {
                    "type": "object",
                    "properties": {
                        "start_line": {"type": "string"},
                        "end_line": {"type": "string"},
                        "hook": {"type": "string", "description": "The moment's first sentence, verbatim."},
                        "reason": {"type": "string", "description": "Why a stranger would stop and share it."},
                    },
                    "required": ["start_line", "end_line", "hook", "reason"],
                },
            },
        },
        "required": ["start_line", "end_line", "hook", "reason",
                     "headline", "long_headline", "description"],
    },
}

PICK_RULES = """You are choosing the one moment from this Sunday at GodChasers Church (San Antonio) that
becomes a paid video ad on YouTube. The preacher is Pastor Donte Banks. You get the auto-caption
transcript of each service as numbered lines: an id (A0001, B0001...), the start time, and the words.
Service letters are separate videos.

Pick ONE continuous stretch, 30 to 90 seconds long, from ONE service. No stitching.

The moment must:
- be Pastor Donte Banks preaching. Not worship songs, not announcements, not the offering or any
  giving appeal, not altar call logistics, not a prayer list.
- make sense to a stranger with zero church background. No insider words the clip does not explain.
- open strong: the first 3 seconds are a line someone would stop scrolling for. Not "turn with me",
  not "say amen", not "look at your neighbor", not a Scripture reference.
- end on the payoff, the landing line, not mid-thought.
- contain nothing private and no named church member (no names of people in the room, no one's
  diagnosis, family trouble or money).

Then write the ad text:
- headline: 40 characters or fewer, no exclamation mark.
- long_headline: 90 characters or fewer, no exclamation mark.
- description: 90 characters or fewer.
Copy rules for all three: no word of 3 or more letters in ALL CAPS; no em dashes or en dashes; never
the words "dropped" or "divine"; no clickbait and no press-release tone ("join us", "don't miss",
"powerful message", "new sermon"); never claim anything about the viewer ("you are struggling",
"are you lonely"); speak the idea of the clip plainly, like a friend would. You may mention
"San Antonio" and "GodChasers Church".

hook is the clip's first sentence, quoted verbatim from the transcript (you may add punctuation and
capitals, never change words). reason is one or two sentences on why a stranger would stop.

Then, in "more", name two to four MORE moments from the same Sunday for vertical reels on Facebook,
Instagram and TikTok: the next strongest, most shareable moments, best first. Each follows the same
moment rules above (30 to 90 seconds, one continuous stretch, one service, strong open, ends on the
payoff, nothing private). They must not overlap the ad pick or each other. Give each its own hook
(its first sentence, verbatim) and reason. The ad pick stays the single strongest moment.

Answer only by calling save_pick."""


def ask_model(prompt, model, api_key):
    import anthropic
    client = anthropic.Anthropic(api_key=api_key)
    msg = client.messages.create(
        model=model, max_tokens=3000, tools=[PICK_TOOL],
        tool_choice={"type": "tool", "name": "save_pick"},
        messages=[{"role": "user", "content": prompt}])
    for b in msg.content:
        if b.type == "tool_use":
            return dict(b.input)
    return None


def choose_clip(services, lines_by_svc, model, api_key, ask=ask_model):
    """Ask, check, ask once more with the reasons, then give up."""
    blocks = []
    for svc, row in services.items():
        blocks.append(f"=== Service {svc}: {row.get('title')} ({row.get('preached_date')}) ===\n"
                      + numbered_transcript(lines_by_svc[svc]))
    base = PICK_RULES + "\n\n" + "\n\n".join(blocks)
    index = index_lines(lines_by_svc)
    prompt, pick, errors = base, None, []
    for attempt in (1, 2):
        try:
            pick = ask(prompt, model, api_key)
        except Exception as e:
            pick, errors = None, [f"the model call failed: {e!r}"]
            print(f"  attempt {attempt}: {errors[0]}")
            continue
        clip, errors = validate_pick(pick, index)
        if not errors:
            return pick, clip, []
        print(f"  attempt {attempt} rejected:")
        for e in errors:
            print(f"    - {e}")
        prompt = (base + "\n\nYour previous answer was rejected:\n"
                  + json.dumps(pick, ensure_ascii=False) + "\n\nReasons:\n- "
                  + "\n- ".join(errors) + "\n\nFix every reason and call save_pick again.")
    return pick, None, errors


def _overlaps(a, b):
    return a["svc"] == b["svc"] and a["start"] < b["end"] and b["start"] < a["end"]


def extra_moments(pick, index, ad_clip):
    """The pick's other moments that pass the same checks as the ad's moment.

    Each must be a real 30 to 90 second stretch, open on its own hook, carry
    no giving logistics and overlap neither the ad clip nor another kept
    moment. A moment that fails is dropped, never repaired, and never holds
    up the ad. Returns ([(moment, clip)], [reasons for each drop]).
    """
    kept, dropped = [], []
    more = pick.get("more") if isinstance(pick, dict) else None
    if not isinstance(more, list):
        return kept, dropped
    for n, m in enumerate(more[:MAX_MORE], start=2):
        if not isinstance(m, dict):
            dropped.append(f"moment {n}: not an object")
            continue
        clip, errors = clip_from_lines(index, m.get("start_line"), m.get("end_line"))
        if clip:
            hook = _norm(str(m.get("hook") or ""))[:3]
            opening = _norm(clip["transcript"])[:25]
            if not hook or not any(opening[i:i + len(hook)] == hook for i in range(len(opening))):
                errors.append("hook does not match the first words of the moment")
            low = clip["transcript"].lower()
            if any(ph in low for ph in GIVING_LOGISTICS):
                errors.append("includes giving logistics")
            if ad_clip and _overlaps(clip, ad_clip):
                errors.append("overlaps the ad clip")
            if any(_overlaps(clip, c) for _, c in kept):
                errors.append("overlaps another moment")
        if not str(m.get("reason") or "").strip():
            errors.append("reason is empty")
        if errors or not clip:
            dropped.append(f"moment {n}: " + "; ".join(errors or ["no clip"]))
            continue
        kept.append(({"hook": m["hook"].strip(), "reason": m["reason"].strip()}, clip))
    return kept, dropped


def moment_row(rank, svc, clip, hook, reason, portrait_path, model):
    """One sermon_moments row. The caption draft is the moment's own first
    sentence, word for word: PD's words, nothing added."""
    return {
        "sermon_id": svc.get("id"), "source_video_id": svc["youtube_video_id"],
        "preached_date": str(svc["preached_date"])[:10], "rank": rank,
        "start_seconds": clip["start"], "end_seconds": clip["end"],
        "hook": hook, "caption": hook, "transcript": clip["transcript"], "reason": reason,
        "portrait_path": portrait_path, "is_ad": rank == 1, "status": "ready", "picked_by": model,
    }


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def probe_duration(path):
    res = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "default=nw=1:nk=1", path], capture_output=True, text=True)
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


def _tidy(word):
    """Light caption cleanup only: the pronoun I, and nothing ASS would read
    as markup. PD's words are never changed."""
    w = re.sub(r"^i(?=$|'(?:m|ll|ve|d)$)", "I", word)
    return w.replace("\\", "/").replace("{", "(").replace("}", ")")


def chunk_words(words, max_words=5, max_chars=24, gap=0.6):
    """Caption lines of 2 to 5 words, broken at pauses and sentence ends."""
    chunks, cur = [], []
    for w in words:
        if cur:
            text_len = len(" ".join(x["w"] for x in cur + [w]))
            pause = w["start"] - cur[-1]["end"]
            ends_sentence = cur[-1]["w"][-1:] in ".?!"
            if (len(cur) >= max_words or text_len > max_chars
                    or (len(cur) >= 2 and (pause >= gap or ends_sentence))):
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        if len(cur) == 1 and chunks and len(chunks[-1]) < max_words:
            chunks[-1] = chunks[-1] + cur
        else:
            chunks.append(cur)
    return chunks


def _ass_time(t):
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_ass(words, duration, width, height, font_size, align, margin_v):
    """An ASS subtitle file: white Playfair, a soft dark edge and shadow."""
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{FONT_NAME},{font_size},&H00FFFFFF,&H00FFFFFF,&H60000000,&H80000000,0,0,0,0,100,100,0,0,1,1.5,2,{align},60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    chunks = chunk_words(words)
    events = []
    for i, ch in enumerate(chunks):
        start = ch[0]["start"]
        nxt = chunks[i + 1][0]["start"] if i + 1 < len(chunks) else None
        end = nxt if nxt is not None and nxt - ch[-1]["end"] < 1.0 else ch[-1]["end"] + 0.3
        end = min(end, duration)
        if end <= start:
            continue
        text = " ".join(_tidy(w["w"]) for w in ch)
        events.append(f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},Cap,,0,0,0,,{text}")
    return head + "\n".join(events) + "\n"


def _end_card(width, height):
    big = int(width * 0.045) if width > height else int(width * 0.07)
    small = int(big * 0.62)
    font = FONT_PATH
    return (f"drawtext=fontfile='{font}':text='Watch the full message':fontcolor={END_CARD_FG}:"
            f"fontsize={big}:x=(w-text_w)/2:y=(h/2)-{int(big * 1.1)},"
            f"drawtext=fontfile='{font}':text='GodChasers Church · San Antonio':fontcolor={END_CARD_FG}:"
            f"fontsize={small}:x=(w-text_w)/2:y=(h/2)+{int(big * 0.35)}")


def render_one(src, offset, duration, words, out_path, portrait, workdir):
    """One output file: the clip with burned captions, then the end card."""
    if portrait:
        width, height = 1080, 1920
        fg_h = 1080 * 9 // 16                       # 607: the full 16:9 frame
        fg_bottom = (height + fg_h) // 2            # 1263
        ass = build_ass(words, duration, width, height, 72, 8, fg_bottom + 70)
        video = ("[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
                 "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=30,split[a][b];"
                 "[b]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
                 "gblur=sigma=40,eq=brightness=-0.22:saturation=0.8[bg];"
                 "[a]scale=1080:-2[fg];"
                 "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,")
    else:
        width, height = 1920, 1080
        ass = build_ass(words, duration, width, height, 66, 2, 80)
        video = ("[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
                 "pad=1920:1080:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=30,")
    ass_path = os.path.join(workdir, "portrait.ass" if portrait else "landscape.ass")
    with open(ass_path, "w", encoding="utf-8") as f:
        f.write(ass)
    fonts_dir = os.path.dirname(FONT_PATH)
    graph = (video + f"ass=filename='{ass_path}':fontsdir='{fonts_dir}',format=yuv420p[mv];"
             "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,"
             "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[ma];"
             f"[1:v]{_end_card(width, height)},setsar=1,format=yuv420p[cv];"
             "[2:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[ca];"
             "[mv][ma][cv][ca]concat=n=2:v=1:a=1[v][a]")
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
           "-ss", f"{offset:.3f}", "-t", f"{duration:.3f}", "-i", src,
           "-f", "lavfi", "-t", str(END_CARD_SECONDS),
           "-i", f"color=c={END_CARD_BG}:s={width}x{height}:r=30",
           "-f", "lavfi", "-t", str(END_CARD_SECONDS), "-i", "anullsrc=r=48000:cl=stereo",
           "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
           # maxrate keeps a 93 second file under ~50 MB, the default
           # Supabase Storage upload limit.
           "-c:v", "libx264", "-preset", "medium", "-crf", "21",
           "-maxrate", "4000k", "-bufsize", "8000k", "-pix_fmt", "yuv420p", "-r", "30",
           "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
           "-movflags", "+faststart", out_path]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg failed for {os.path.basename(out_path)}: {res.stderr[-800:]}")


def render(src, offset, duration, words, landscape_out, portrait_out, workdir=None):
    """Render both shapes. `words` carry times relative to the clip start."""
    workdir = workdir or tempfile.mkdtemp(prefix="clipass")
    render_one(src, offset, duration, words, landscape_out, False, workdir)
    render_one(src, offset, duration, words, portrait_out, True, workdir)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    model = os.environ.get("CLIP_MODEL", "").strip() or DEFAULT_MODEL
    print(f"Sermon clip ad starting ({'DRY RUN' if DRY_RUN else 'live'}), "
          f"{datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d %H:%M} UTC")

    client = connect()
    if not switch_is_on(client):
        print(OFF_MESSAGE)
        return 0

    try:
        services = this_weeks_services(client)
    except Exception as e:
        print(f"ERROR: could not read sermons ({e}).")
        return 1
    if not services:
        print(f"No PD Sunday service in the last {LOOKBACK_DAYS} days; nothing to clip.")
        return 0
    ids = [s["youtube_video_id"] for s in services]
    print(f"Sunday {services[0]['preached_date']}: {len(services)} PD service(s)")
    for s in services:
        print(f"  {s['youtube_video_id']}  {(s.get('title') or '')[:70]}")

    try:
        done = already_clipped(client, ids)
    except Exception as e:
        print(f"ERROR: could not read {TABLE} ({e}). Has the Hub migration been applied?")
        return 1
    if done:
        print(f"Already clipped this Sunday ({', '.join(done)}); nothing to do.")
        return 0

    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY is not set; it picks the moment and writes the ad copy.")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        by_svc, lines_by_svc = {}, {}
        for letter, svc in zip("ABCDEFGH", services):
            vtt = fetch_captions(svc["youtube_video_id"], tmp)
            if not vtt:
                print(f"  no captions yet for {svc['youtube_video_id']}")
                continue
            with open(vtt, encoding="utf-8-sig") as f:
                words = parse_vtt_words(f.read())
            if not words:
                print(f"  captions for {svc['youtube_video_id']} had no words")
                continue
            by_svc[letter] = svc
            lines_by_svc[letter] = build_lines(words, letter)
            print(f"  service {letter}: {len(words)} words, {len(lines_by_svc[letter])} lines")
        if not by_svc:
            print("ERROR: no captions for any of this Sunday's services. If yt-dlp reported a "
                  "bot check, refresh the YT_COOKIES secret.")
            return 1

        print(f"Asking {model} for the moment...")
        pick, clip, errors = choose_clip(by_svc, lines_by_svc, model, api_key)
        if errors or not clip:
            print("ERROR: the model's pick failed the checks twice; nothing written.")
            return 1
        svc = by_svc[clip["svc"]]
        vid = svc["youtube_video_id"]
        duration = round(clip["end"] - clip["start"], 3)
        print(f"Picked {vid} {mmss(clip['start'])} to {mmss(clip['end'])} ({duration:.1f}s)")
        print(f"  hook: {pick['hook']}")
        print(f"  headline: {pick['headline']}")
        print(f"  long headline: {pick['long_headline']}")
        print(f"  description: {pick['description']}")

        src, offset = download_section(vid, clip["start"], clip["end"], tmp)
        if not src:
            print("ERROR: could not download the video. If yt-dlp reported a bot check, "
                  "refresh the YT_COOKIES secret.")
            return 1
        rel_words = [{"w": w["w"], "start": round(w["start"] - clip["start"], 3),
                      "end": round(w["end"] - clip["start"], 3)} for w in clip["words"]]
        land = os.path.join(tmp, f"{vid}-landscape.mp4")
        port = os.path.join(tmp, f"{vid}-portrait.mp4")
        render(src, offset, duration, rel_words, land, port, tmp)
        for p in (land, port):
            print(f"  rendered {os.path.basename(p)}: {probe_duration(p):.1f}s, "
                  f"{os.path.getsize(p) / 1e6:.1f} MB")

        date = str(svc["preached_date"])[:10]
        row = {
            "sermon_id": svc.get("id"), "source_video_id": vid, "preached_date": date,
            "start_seconds": clip["start"], "end_seconds": clip["end"],
            "headline": pick["headline"].strip(), "long_headline": pick["long_headline"].strip(),
            "description": pick["description"].strip(), "hook": pick["hook"].strip(),
            "transcript": clip["transcript"], "reason": pick["reason"].strip(),
            "landscape_path": f"{date}/{vid}-landscape.mp4",
            "portrait_path": f"{date}/{vid}-portrait.mp4",
            "status": "ready", "picked_by": model,
        }

        # The other moments from the same pick: vertical reels for the content page.
        moments_on = DRY_RUN or switch_is_on(client, MOMENTS_SWITCH)
        moment_files, moment_rows = [], []
        if moments_on:
            kept, dropped = extra_moments(pick, index_lines(lines_by_svc), clip)
            for d in dropped:
                print(f"  dropped {d}")
            moment_rows.append(moment_row(1, svc, clip, pick["hook"].strip(), pick["reason"].strip(),
                                          row["portrait_path"], model))
            for rank, (m, mclip) in enumerate(kept, start=2):
                msvc = by_svc[mclip["svc"]]
                mvid = msvc["youtube_video_id"]
                mdir = os.path.join(tmp, f"m{rank}")
                os.makedirs(mdir, exist_ok=True)
                msrc, moff = download_section(mvid, mclip["start"], mclip["end"], mdir)
                if not msrc:
                    print(f"  moment {rank}: could not download; skipped")
                    continue
                mdur = round(mclip["end"] - mclip["start"], 3)
                mwords = [{"w": w["w"], "start": round(w["start"] - mclip["start"], 3),
                           "end": round(w["end"] - mclip["start"], 3)} for w in mclip["words"]]
                mport = os.path.join(mdir, f"{mvid}-m{rank}-portrait.mp4")
                try:
                    render_one(msrc, moff, mdur, mwords, mport, True, mdir)
                except RuntimeError as e:
                    print(f"  moment {rank}: {e}; skipped")
                    continue
                remote = f"{date}/{mvid}-m{rank}-portrait.mp4"
                moment_files.append((mport, remote))
                moment_rows.append(moment_row(rank, msvc, mclip, m["hook"], m["reason"], remote, model))
                print(f"  moment {rank}: {mmss(mclip['start'])} to {mmss(mclip['end'])} ({mdur:.1f}s): {m['hook'][:70]}")
            print(f"Sunday moments: {len(moment_rows)} (the ad clip is rank 1)")

        if DRY_RUN:
            os.makedirs(OUT_DIR, exist_ok=True)
            shutil.copy(land, os.path.join(OUT_DIR, os.path.basename(land)))
            shutil.copy(port, os.path.join(OUT_DIR, os.path.basename(port)))
            for local, _ in moment_files:
                shutil.copy(local, os.path.join(OUT_DIR, os.path.basename(local)))
            with open(os.path.join(OUT_DIR, "summary.json"), "w", encoding="utf-8") as f:
                json.dump({"row": row, "moments": moment_rows, "service_title": svc.get("title")}, f,
                          ensure_ascii=False, indent=2)
            print(f"DRY RUN: wrote the MP4s and summary.json to {OUT_DIR}; nothing stored.")
            return 0

        try:
            store = client.storage.from_(BUCKET)
            for local, remote in ((land, row["landscape_path"]), (port, row["portrait_path"])):
                with open(local, "rb") as f:
                    store.upload(remote, f.read(),
                                 file_options={"content-type": "video/mp4", "upsert": "true"})
            client.table(TABLE).insert(row).execute()
        except Exception as e:
            print(f"ERROR: could not store the clip ({e}).")
            return 1
        print(f"Done. {TABLE} row for {vid} is ready for the Hub.")

        # The moments are extra: a failure here never undoes the ad clip.
        if moment_rows:
            try:
                for local, remote in moment_files:
                    with open(local, "rb") as f:
                        store.upload(remote, f.read(),
                                     file_options={"content-type": "video/mp4", "upsert": "true"})
                client.table(MOMENTS_TABLE).upsert(moment_rows, on_conflict="preached_date,rank").execute()
                print(f"Done. {len(moment_rows)} Sunday moments filed in {MOMENTS_TABLE}.")
            except Exception as e:
                print(f"WARNING: the ad clip is stored, but the Sunday moments were not ({e}).")
        return 0


if __name__ == "__main__":
    sys.exit(main())
