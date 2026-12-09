"""Weekly: add new GodChasers sermons to Supabase, fully analyzed on the way in.

Pulls the most recent uploads AND live streams, keeps only public videos at or
above MIN_DURATION_SECONDS whose titles do not contain music or promo keywords,
skips any already in the database, downloads English auto-captions only (no
media), cleans them, then runs an AI analysis (scriptures, big idea, themes,
quotes, word studies, frameworks, series) before inserting. New sermons land
with verified=false for review, but already enriched.

Env vars:
  SUPABASE_URL, SUPABASE_SERVICE_KEY   the database
  ANTHROPIC_API_KEY                     the analysis (required for enrichment)
Optional: YT_COOKIES (path to a cookies.txt file) if YouTube throttles the host.
"""
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import tempfile

import gc3_env

# Titles often contain emoji (e.g. the red live dot). Make stdout UTF-8 safe so a
# print never crashes the run on Windows consoles that default to cp1252.
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

CHANNEL = "https://www.youtube.com/@godchaserschurch"
TABS = ["/videos", "/streams"]  # regular uploads AND past live streams
RECENT_LIMIT = 12
MIN_DURATION_SECONDS = 1200  # 20 minutes. The supervised backfill used 600 (10 min).
# Phrases, never bare words. "worship" alone discarded a sermon actually titled
# "EXPENSIVE WORSHIP" (2026-08-17), and "cover" would do the same to any sermon
# about covering. Anything dropped here is now printed with the phrase that did
# it, so a too-greedy entry shows up in the log instead of silently eating weeks.
# "worship experience" must NOT be here: regular Sunday titles end in
# "- Worship Experience - <date>", and the phrase silently dropped the
# 07/12 and 08/23 Sunday services. Worship Wednesday is the music marker.
EXCLUDE_KEYWORDS = ["official video", "lyric video", "cover song", "(cover)",
                    "worship wednesday", "trailer", "promo", "behind the scenes"]
# The capture process saves a row while the stream is still live and ends the
# body with this line. Nov 1 2026's 11:30 (id 1283) sat on it for four weeks.
LIVE_MARKER = "[LIVE: transcript still being written]"
STALE_LIVE_HOURS = 6  # a row younger than this may still be streaming. Leave it.
ENRICH_MODEL = "claude-sonnet-4-6"  # strong + cost-effective for extraction. Change to
# "claude-haiku-4-5" for cheaper, or "claude-opus-4-8" for maximum depth.

SUPABASE_URL = gc3_env.supabase_url()
SUPABASE_SERVICE_KEY = gc3_env.service_key()
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
if not ANTHROPIC_API_KEY:
    print("WARNING: ANTHROPIC_API_KEY is not set. New sermons will be saved WITHOUT")
    print("analysis (no scriptures, themes, word studies, or frameworks). Set the key")
    print("to enrich on pull. The sermon body is still captured and searchable.")

try:
    from supabase import create_client
except ImportError:
    print("ERROR: 'supabase' not installed. Run: pip install -r requirements.txt")
    sys.exit(1)

sb = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)
COOKIES = os.environ.get("YT_COOKIES")

ANALYSIS_TOOL = {
    "name": "save_analysis",
    "description": "Save the structured analysis of one sermon transcript.",
    "input_schema": {
        "type": "object",
        "properties": {
            "series": {"type": "string", "description": "The sermon series name if the title clearly indicates one (e.g. '#MMM' = Monday Morning Manna, 'AFUERA (Week 2)' = AFUERA). Empty string if standalone or unclear."},
            "big_idea": {"type": "string", "description": "ONE sentence (max 25 words) capturing the central message."},
            "scriptures": {"type": "array", "items": {"type": "string"}, "description": "Bible passages actually taught from or quoted, e.g. 'John 21:15-17'. Best 1 to 6. Empty if none."},
            "themes": {"type": "array", "items": {"type": "string"}, "description": "3 to 6 lowercase keyword tags."},
            "quotes": {"type": "array", "items": {"type": "string"}, "description": "1 to 3 short verbatim standout quotes from the preacher, each max 30 words."},
            "word_studies": {"type": "array", "items": {"type": "object", "properties": {
                "term": {"type": "string"}, "language": {"type": "string"}, "gloss": {"type": "string"},
                "usage": {"type": "string"}, "quote": {"type": "string"}}, "required": ["term", "language", "gloss", "usage", "quote"]},
                "description": "Only when the preacher explicitly teaches a Greek or Hebrew word's meaning. Empty array otherwise."},
            "frameworks": {"type": "array", "items": {"type": "object", "properties": {
                "name": {"type": "string"}, "description": {"type": "string"}, "quote": {"type": "string"}},
                "required": ["name", "description", "quote"]},
                "description": "Only for a named or clearly structured repeatable teaching device (named concepts, memorable contrasts like 'X vs Y', acronyms). Not generic three-point outlines. Empty array otherwise."},
        },
        "required": ["series", "big_idea", "scriptures", "themes", "quotes", "word_studies", "frameworks"],
    },
}


def enrich(title, body):
    if not ANTHROPIC_API_KEY:
        return None
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        prompt = ("You are analyzing a sermon by Pastor Donte Banks. The transcript is from "
                  "auto-captions (unpunctuated). Extract the structured analysis and call the "
                  "save_analysis tool. Auto-captions garble Greek and Hebrew words; give your best "
                  f"transliteration.\n\nTITLE: {title}\n\nTRANSCRIPT:\n{body[:80000]}")
        msg = client.messages.create(
            model=ENRICH_MODEL, max_tokens=2000, tools=[ANALYSIS_TOOL],
            tool_choice={"type": "tool", "name": "save_analysis"},
            messages=[{"role": "user", "content": prompt}])
        for b in msg.content:
            if b.type == "tool_use":
                return b.input
    except Exception as e:
        print("  enrichment failed:", repr(e))
    return None


def yt(args):
    base = ["yt-dlp", "--ignore-errors", "--retries", "3"]
    if COOKIES:
        base += ["--cookies", COOKIES]
    try:
        return subprocess.run(base + args, capture_output=True, text=True, encoding="utf-8")
    except FileNotFoundError:
        print("ERROR: yt-dlp is not installed or not on PATH.")
        sys.exit(1)


def recent_videos():
    """List the channel's recent uploads and streams from the tab pages alone.

    --flat-playlist reads only the channel's listing, never each video's
    player. The player is what YouTube bot-checks on GitHub's runner IPs
    ("Sign in to confirm you're not a bot"), and a full --dump-json asks for
    it for every video: from Nov 16 to Dec 8 2026 every run listed nothing
    and failed, though nothing was missing from the library. The full details
    are now fetched in video_details() only for a video the library lacks.
    """
    out, seen = [], set()
    last_stderr = ""
    for tab in TABS:
        res = yt(["--flat-playlist", "--dump-json", "--playlist-end", str(RECENT_LIMIT), CHANNEL + tab])
        last_stderr = res.stderr or last_stderr
        for line in (res.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            vid = d.get("id")
            if vid and vid not in seen:
                seen.add(vid)
                out.append(d)
    if not out:
        print("No videos returned from YouTube (checked uploads and live streams).")
        for ln in (last_stderr or "").strip().splitlines()[-3:]:
            print("  yt-dlp:", ln)
    return out


def video_details(video_id):
    """Full metadata for one video (availability, start time, duration).

    Returns None when YouTube refuses it, which on the runner is usually the
    bot check. The caller treats that as a real gap: a sermon the library
    does not have and this run could not add.
    """
    res = yt(["--dump-json", "--no-playlist", f"https://www.youtube.com/watch?v={video_id}"])
    for line in (res.stdout or "").splitlines():
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    for ln in (res.stderr or "").strip().splitlines()[-2:]:
        print("  yt-dlp:", ln)
    return None


def clean_vtt(path):
    lines = []
    for raw in open(path, encoding="utf-8-sig"):
        ln = raw.strip()
        if not ln or ln.startswith(("WEBVTT", "Kind:", "Language:", "NOTE", "STYLE")):
            continue
        if "-->" in ln:
            continue
        ln = re.sub(r"<[^>]+>", "", ln).strip()
        if ln:
            lines.append(ln)
    out = []
    for ln in lines:
        if out and (ln == out[-1] or out[-1].endswith(ln)):
            continue
        out.append(ln)
    text = " ".join(out)
    for tag in ("[Music]", "[Applause]", "[Laughter]"):
        text = text.replace(tag, " ")
    text = re.sub(r"\s+", " ", text).strip()
    parts = re.split(r"(?<=[.!?])\s+", text)
    paras, cur, wc = [], [], 0
    for p in parts:
        cur.append(p)
        wc += len(p.split())
        if len(cur) >= 4 or wc >= 120:
            paras.append(" ".join(cur))
            cur, wc = [], 0
    if cur:
        paras.append(" ".join(cur))
    return "\n\n".join(paras).strip()


def fetch_captions(video_id, outdir):
    yt(["--skip-download", "--write-auto-subs", "--sub-langs", "en,en-orig",
        "--sub-format", "vtt", "-o", os.path.join(outdir, "%(id)s"),
        f"https://www.youtube.com/watch?v={video_id}"])
    hits = glob.glob(os.path.join(outdir, f"{video_id}*.vtt"))
    return hits[0] if hits else None


# Guests title their videos "<Name> At GodChasers Church"; PD's own read
# "Pastor Donte Banks". This used to be hardcoded to PD, which filed every guest
# sermon under PD's voice and quietly polluted the corpus.
PD_ALIASES = {"donte banks", "pastor donte", "donte", "pd"}
_TITLE_PREFIXES = r"pastor|ps|rev\.?|evangelist|bishop|dr\.?|min\.?|apostle|elder|prophet"
_NOT_NAMES = {"service", "live", "stream", "worship", "experience", "church",
              "sunday", "night", "morning", "evening", "conference", "am", "pm"}


def derive_speaker(title):
    """Who preached, read off the title. Falls back to PD when there is no clear
    guest name, which is how the channel labels an ordinary Sunday."""
    t = re.sub(r"^[^\w(\[]+", "", title or "").strip()
    m = re.search(r"([A-Za-z][A-Za-z.'\-]*(?:\s+[A-Za-z][A-Za-z.'\-]*){0,3})\s+At\s+GodChasers",
                  t, re.I)
    if m:
        name = re.sub(rf"^(?:{_TITLE_PREFIXES})\s+", "", m.group(1).strip(), flags=re.I).strip()
        tokens = [w.lower() for w in name.split()]
        if tokens and not any(w in _NOT_NAMES for w in tokens):
            if name.lower() in PD_ALIASES:
                return "PD"
            return name.title() if name.isupper() else name
    return "PD"


def save_analysis_children(sermon_id, analysis):
    """Word studies and frameworks belong to the sermon; replace, never double up."""
    ws = [{"sermon_id": sermon_id, **{k: w.get(k) for k in ("term", "language", "gloss", "usage", "quote")}}
          for w in (analysis.get("word_studies") or []) if w.get("term")]
    fw = [{"sermon_id": sermon_id, **{k: f.get(k) for k in ("name", "description", "quote")}}
          for f in (analysis.get("frameworks") or []) if f.get("name")]
    if ws:
        sb.table("word_studies").insert(ws).execute()
    if fw:
        sb.table("frameworks").insert(fw).execute()
    return len(ws), len(fw)


def heal_textless():
    """Sermons saved without a transcript because YouTube had not produced captions
    yet. Retry them every run: the row already exists, so the sermon is never
    missing from the library, and it fills itself in the week captions appear."""
    rows = (sb.table("sermons").select("id,youtube_video_id,title")
            .is_("body", "null").not_.is_("youtube_video_id", "null")
            .order("preached_date", desc=True).limit(25).execute().data)
    healed = 0
    for r in rows:
        with tempfile.TemporaryDirectory() as tmp:
            vtt = fetch_captions(r["youtube_video_id"], tmp)
            if not vtt:
                print("  still no captions:", (r["title"] or "")[:60])
                continue
            body = clean_vtt(vtt)
        analysis = enrich(r["title"], body) if ANTHROPIC_API_KEY else None
        patch = {"body": body}
        if analysis:
            patch["series"] = (analysis.get("series") or "").strip() or None
            patch["big_idea"] = analysis.get("big_idea")
            patch["scriptures"] = analysis.get("scriptures") or []
            patch["themes"] = analysis.get("themes") or []
            patch["quotes"] = analysis.get("quotes") or []
        sb.table("sermons").update(patch).eq("id", r["id"]).execute()
        n_ws, n_fw = save_analysis_children(r["id"], analysis) if analysis else (0, 0)
        healed += 1
        print(f"  HEALED ({n_ws} word studies, {n_fw} frameworks):", (r["title"] or "")[:60])
    return healed, len(rows)


def heal_stale_live(now=None):
    """Rows whose body still ends in LIVE_MARKER because the capture process
    stopped writing (29 Nov 2026: id 1283 had a full-length duration, so the
    in-loop refresh never saw it, and it had aged out of the channel listing).
    Fetched by video id, so a failed channel listing does not matter. Rows
    under STALE_LIVE_HOURS old are left alone: that stream may still be live.
    The body is replaced only by a longer transcript without the marker.
    Duration, date, series and title stay as they are."""
    cutoff = ((now or datetime.datetime.now(datetime.timezone.utc))
              - datetime.timedelta(hours=STALE_LIVE_HOURS)).isoformat()
    rows = (sb.table("sermons").select("id,youtube_video_id,title,duration_seconds,body")
            .like("body", f"%{LIVE_MARKER}%").not_.is_("youtube_video_id", "null")
            .lt("created_at", cutoff)
            .order("created_at", desc=True).limit(25).execute().data)
    refreshed = 0
    for r in rows:
        title = (r["title"] or "")[:60]
        try:
            with tempfile.TemporaryDirectory() as tmp:
                vtt = fetch_captions(r["youtube_video_id"], tmp)
                body = clean_vtt(vtt) if vtt else ""
            if not body or LIVE_MARKER in body or len(body) <= len(r.get("body") or ""):
                print("  stale live capture, captions not ready yet:", title)
                continue
            patch = {"body": body}
            analysis = enrich(r["title"], body) if ANTHROPIC_API_KEY else None
            if analysis:
                patch["big_idea"] = analysis.get("big_idea")
                patch["scriptures"] = analysis.get("scriptures") or []
                patch["themes"] = analysis.get("themes") or []
                patch["quotes"] = analysis.get("quotes") or []
                # save_analysis_children only inserts, and this row already has
                # children from its first pass. Note their ids now, insert the
                # new ones, and only then delete the old, so a failed insert
                # never leaves the sermon with none.
                old_ws = [x["id"] for x in (sb.table("word_studies").select("id")
                          .eq("sermon_id", r["id"]).execute().data or [])]
                old_fw = [x["id"] for x in (sb.table("frameworks").select("id")
                          .eq("sermon_id", r["id"]).execute().data or [])]
            sb.table("sermons").update(patch).eq("id", r["id"]).execute()
            if analysis:
                save_analysis_children(r["id"], analysis)
                if old_ws:
                    sb.table("word_studies").delete().in_("id", old_ws).execute()
                if old_fw:
                    sb.table("frameworks").delete().in_("id", old_fw).execute()
            refreshed += 1
            print("REFRESHED [stale live capture]:", r["title"] or "")
        except Exception as e:
            print("ERROR on stale live capture:", title, repr(e))
    return refreshed


def refresh_live_capture(sermon_id, video_id, title, dur):
    """A row saved while the stream was still live: a few seconds long, a few
    words of transcript (Oct 4 2026's 9:19 sat at 14 seconds and 292
    characters). Once YouTube lists the finished video, take its captions and
    length. The date, the series pin and anything a person set stay as they are."""
    with tempfile.TemporaryDirectory() as tmp:
        vtt = fetch_captions(video_id, tmp)
        if not vtt:
            print("  live capture, captions not ready yet:", title[:60])
            return 0
        body = clean_vtt(vtt)
    patch = {"body": body, "duration_seconds": int(dur)}
    analysis = enrich(title, body) if ANTHROPIC_API_KEY else None
    if analysis:
        patch["big_idea"] = analysis.get("big_idea")
        patch["scriptures"] = analysis.get("scriptures") or []
        patch["themes"] = analysis.get("themes") or []
        patch["quotes"] = analysis.get("quotes") or []
    sb.table("sermons").update(patch).eq("id", sermon_id).execute()
    if analysis:
        save_analysis_children(sermon_id, analysis)
    print(f"REFRESHED [captured while live, now {int(dur) // 60}m]:", title)
    return 1


def main():
    checked = added = skip_existing = skip_filtered = skip_nocaps = errored = 0
    refreshed = 0
    filtered_titles = []
    blocked = []  # (id, title) of videos the library lacks and YouTube would not describe
    for d in recent_videos():
        checked += 1
        try:
            vid = d.get("id")
            title = (d.get("title") or "").strip()
            dur = d.get("duration") or 0
            # The flat listing has the title and usually the duration, enough
            # to filter and to match the library without touching the player.
            if dur and dur < MIN_DURATION_SECONDS:
                skip_filtered += 1
                print(f"SKIPPED [{int(dur) // 60}m, under the {MIN_DURATION_SECONDS // 60}m floor]:", title)
                continue
            hit = next((k for k in EXCLUDE_KEYWORDS if k in title.lower()), None)
            if hit:
                skip_filtered += 1
                filtered_titles.append((hit, title))
                print(f"SKIPPED [matched '{hit}']:", title)
                continue
            existing = (sb.table("sermons").select("id,duration_seconds")
                        .eq("youtube_video_id", vid).execute().data)
            if existing:
                ex = existing[0]
                if dur and (ex.get("duration_seconds") or 0) < MIN_DURATION_SECONDS <= dur:
                    refreshed += refresh_live_capture(ex["id"], vid, title, dur)
                skip_existing += 1
                continue
            full = video_details(vid)
            if full is None:
                blocked.append((vid, title))
                print("NOT IN THE LIBRARY, and YouTube refused its details:", title)
                continue
            d = full
            title = (d.get("title") or title).strip()
            dur = d.get("duration") or dur
            avail = d.get("availability")
            if avail and avail != "public":
                skip_filtered += 1
                print(f"SKIPPED [not public: {avail}]:", title)
                continue
            if dur and dur < MIN_DURATION_SECONDS:
                skip_filtered += 1
                print(f"SKIPPED [{int(dur) // 60}m, under the {MIN_DURATION_SECONDS // 60}m floor]:", title)
                continue
            # No captions used to mean the sermon was dropped entirely and forgotten.
            # Save it text-less instead: it shows on the calendar immediately, and
            # heal_textless() fills in the transcript once YouTube catches up.
            with tempfile.TemporaryDirectory() as tmp:
                vtt = fetch_captions(vid, tmp)
                body = clean_vtt(vtt) if vtt else None
            if body is None:
                skip_nocaps += 1
                print("NO CAPTIONS YET (saving without text):", title)

            analysis = enrich(title, body) if body else None
            # upload_date is UTC, so an 11:21am Central Sunday livestream is
            # reported as Monday. That is why 331 sermons sat on Mondays and
            # only 51 on Sundays. release_timestamp is when the stream actually
            # started; read it locally and fall back only if it is missing.
            iso = None
            rel = d.get("release_timestamp")
            if rel:
                import datetime as _dt
                iso = _dt.datetime.fromtimestamp(int(rel)).date().isoformat()
            else:
                upload = d.get("upload_date")
                iso = f"{upload[:4]}-{upload[4:6]}-{upload[6:]}" if upload and len(upload) == 8 else None
            row = {
                "youtube_video_id": vid,
                "title": title,
                "preached_date": iso,
                "youtube_url": d.get("webpage_url") or f"https://www.youtube.com/watch?v={vid}",
                "duration_seconds": int(dur) if dur else None,
                "speaker": derive_speaker(title),
                "verified": False,
                "body": body,
            }
            if analysis:
                row["series"] = (analysis.get("series") or "").strip() or None
                row["big_idea"] = analysis.get("big_idea")
                row["scriptures"] = analysis.get("scriptures") or []
                row["themes"] = analysis.get("themes") or []
                row["quotes"] = analysis.get("quotes") or []

            res = sb.table("sermons").upsert(row, on_conflict="youtube_video_id").execute()
            sermon_id = res.data[0]["id"] if res.data else None

            n_ws = n_fw = 0
            if analysis and sermon_id:
                n_ws, n_fw = save_analysis_children(sermon_id, analysis)

            added += 1
            if analysis:
                tag = f"ENRICHED ({n_ws} word studies, {n_fw} frameworks)"
            elif body is None:
                tag = "NO TEXT YET (heals when captions land)"
            else:
                tag = "RAW (no analysis key)"
            print(f"ADDED [{tag}]:", title)
        except Exception as e:
            errored += 1
            print("ERROR on video:", d.get("id"), repr(e))

    print("\nRetrying sermons still missing a transcript:")
    healed, pending = heal_textless()

    print("\nRetrying sermons still ending in the live-capture marker:")
    stale_live = heal_stale_live()

    print(f"\nWeekly run complete. checked={checked} added={added} " 
          f"saved_without_text={skip_nocaps} healed={healed} refreshed_live={refreshed} stale_live={stale_live} " 
          f"skipped_existing={skip_existing} skipped_filtered={skip_filtered} " 
          f"errored={errored}")

    # A filter that eats a real sermon is invisible unless it says so. Name the
    # phrase that did it every time, so the next over-greedy entry is caught in
    # one glance instead of after three missing weeks.
    if filtered_titles:
        print(f"\nFiltered out {len(filtered_titles)} video(s) - confirm none was a sermon:")
        for kw, t in filtered_titles:
            print(f"  {kw!r} -> {t}")

    still = pending - healed
    if still > 0:
        print(f"\n{still} sermon(s) sit in the library with no transcript yet. They are")
        print("visible on the calendar and fill themselves in on a later run.")

    # A healthy run always lists the channel's recent uploads, so checked is
    # normally RECENT_LIMIT-ish even on a week with nothing new. checked == 0
    # means the listing itself failed (YouTube bot-checking the runner's IP,
    # most likely) - and swallowing that froze the library for three straight
    # weeks in August 2026 while every run reported success. Fail loudly so
    # GitHub emails the owner instead of the calendar quietly going stale.
    if checked == 0:
        print("\nFAILING LOUDLY: YouTube returned nothing, so this run verified nothing.")
        print("Fix options: run `python weekly_update.py` from a residential IP to catch up,")
        print("and/or set the YT_COOKIES secret (see weekly.yml) so the runner can list videos.")
        sys.exit(1)

    # The listing worked but a recent video the library lacks could not be
    # read. That is a sermon really missing from the calendar, so it fails
    # too, naming it. A week where every recent video is already in the
    # library (the usual case, since Sunday's live capture files them) passes.
    if blocked:
        print(f"\nFAILING LOUDLY: {len(blocked)} recent video(s) are not in the library and")
        print("YouTube blocked this runner from reading them:")
        for vid, t in blocked:
            print(f"  {vid}  {t}")
        print("Fix: refresh the YT_COOKIES secret (see weekly.yml), or run")
        print("`python weekly_update.py` from a home connection to add them.")
        sys.exit(1)


if __name__ == "__main__":
    main()
