"""One shared copy of each GC3 YouTube video on this PC, used by every tool.

PD, Dec 16 2026: "One full download per video, kept in the one shared folder
the clip maker also reads. Reuse it for the podcast audio, the cut video and
clips. Check that folder before any YouTube pull. Keep the 5 newest videos.
Delete an older one for good only once its podcast cut (audio and video) and
its clips are made. Never delete one that is still in progress."

The folder (GC3_VIDEO_DIR overrides it):

    C:\\Users\\donte\\Videos\\GC3 YouTube\\
        <video id>.mp4     the one full download: H.264 up to 1080p + AAC audio
        <video id>.webm    (older MMMs only) YouTube's Opus audio, pulled before
                           this folder existed; used for the podcast if present
        <video id>.json    the shared status, below

The status file, the one way every tool marks its work (gc3-sermon-library's
mmm_audio.py and mmm_cut.py, and gc3-clip-maker's sermon_clip_ad.py):

    {"video_id": "kb6oEqmXs1Q", "title": "...", "date": "2026-12-14",
     "file": "kb6oEqmXs1Q.mp4", "downloaded_at": "2026-12-16T13:30:27",
     "downloaded_by": "mmm_audio",
     "needs": ["podcast"],                   jobs that must finish before delete
     "busy":  {"clips": "2026-12-16T14:02:11"},   jobs running right now
     "done":  {"podcast": "2026-12-16T14:40:03"}, jobs finished
     "deleted_at": null}

"podcast" means the MMM's podcast cut, audio and video, is made (mmm_cut.py);
MMMs need only this (the clip maker never clips an MMM). "clips" means the
sermon clips are made (the clip maker, Sunday services only). A tool adds the job
it is responsible for to "needs" when it first uses a video, sets "busy" while
working, and moves it to "done" when finished.

tidy() keeps the KEEP newest videos (by "date", then download time) and
deletes an older video file for good only when every job in "needs" is in
"done", nothing is "busy", no download of it is part-way (.part), and the
file has not been touched for an hour. A video with no status file, or with
an empty "needs", is never deleted. The status file stays, with deleted_at,
so a tool can tell a video was finished and removed.

    python gc3_videos.py                   list the folder and what each video needs
    python gc3_videos.py --tidy --dry-run  what tidy() would delete
    python gc3_videos.py --tidy            delete the finished old ones
"""
import argparse
import contextlib
import datetime as dt
import glob
import json
import os
import shutil
import subprocess
import sys
import time

VIDEO_DIR = os.environ.get("GC3_VIDEO_DIR") or os.path.join(os.path.expanduser("~"), "Videos", "GC3 YouTube")
KEEP = 5
MEDIA_EXTS = (".mp4", ".mkv", ".webm", ".m4a", ".opus", ".mov")
VIDEO_EXTS = (".mp4", ".mkv", ".mov")
# H.264 up to 1080p with AAC: plays everywhere and cuts cleanly (same as mmm_audio's VIDEO_FORMAT).
FORMAT = ("bv*[height<=1080][vcodec^=avc1]+ba[ext=m4a]/"
          "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[ext=mp4][height<=1080]/b")
BOT_MARKERS = ("confirm you're not a bot", "confirm you\u2019re not a bot", "sign in to confirm",
               "--cookies-from-browser", "login required")
STALE_BUSY_HOURS = 12      # a "busy" mark older than this is from a run that died


class BotCheck(Exception):
    """YouTube asked for a sign-in or a bot check. Never retried or worked around."""


def _now():
    return dt.datetime.now().replace(microsecond=0).isoformat()


def _status_path(video_id):
    return os.path.join(VIDEO_DIR, f"{video_id}.json")


@contextlib.contextmanager
def _locked(video_id, wait=30):
    """A small lock file so two tools never write one status at the same time."""
    os.makedirs(VIDEO_DIR, exist_ok=True)
    lock = _status_path(video_id) + ".lock"
    t0 = time.time()
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
            break
        except FileExistsError:
            if time.time() - os.path.getmtime(lock) > 120:   # left by a crash
                with contextlib.suppress(OSError):
                    os.remove(lock)
            elif time.time() - t0 > wait:
                raise TimeoutError(f"status of {video_id} is locked")
            time.sleep(0.2)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.remove(lock)


def status(video_id):
    try:
        with open(_status_path(video_id), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _write(video_id, st):
    path = _status_path(video_id)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def update(video_id, fn):
    """Read, change with fn(status), and write the status, under the lock."""
    with _locked(video_id):
        st = status(video_id) or {"video_id": video_id, "needs": [], "busy": {}, "done": {}}
        st.setdefault("needs", []); st.setdefault("busy", {}); st.setdefault("done", {})
        fn(st)
        _write(video_id, st)
        return st


def need(video_id, *jobs, title=None, date=None):
    """Say these jobs must finish before this video may be deleted."""
    def f(st):
        for j in jobs:
            if j not in st["needs"]:
                st["needs"].append(j)
        if title and not st.get("title"):
            st["title"] = title
        if date and not st.get("date"):
            st["date"] = str(date)
    return update(video_id, f)


def start(video_id, job):
    return update(video_id, lambda st: st["busy"].__setitem__(job, _now()))


def stop(video_id, job):
    """The job ended without finishing (failed or skipped): no longer busy."""
    return update(video_id, lambda st: st["busy"].pop(job, None))


def done(video_id, job):
    def f(st):
        st["busy"].pop(job, None)
        st["done"][job] = _now()
    return update(video_id, f)


@contextlib.contextmanager
def working(video_id, job):
    """with working(vid, "clips"): ...  busy while inside; call done() yourself on success."""
    start(video_id, job)
    try:
        yield
    finally:
        if job in status(video_id).get("busy", {}):
            stop(video_id, job)


def find(video_id):
    """The shared full video of this id on this PC, or None. Check this before any YouTube pull."""
    for ext in VIDEO_EXTS:
        p = os.path.join(VIDEO_DIR, f"{video_id}{ext}")
        if os.path.exists(p) and os.path.getsize(p) > 0 and not os.path.exists(p + ".part"):
            return p
    return None


def audio_source(video_id):
    """Best audio already on this PC for this video: the older Opus original if
    there is one, else the shared full video (its AAC track). None if neither."""
    for ext in (".webm", ".opus", ".m4a"):
        p = os.path.join(VIDEO_DIR, f"{video_id}{ext}")
        if os.path.exists(p) and os.path.getsize(p) > 0:
            return p
    return find(video_id)


def fetch(video_id, title=None, date=None, needs=(), by="", cookies=None):
    """The shared full video, downloaded from YouTube only if it is not here yet.

    Registers `needs` in the status. Raises BotCheck when YouTube asks for a
    sign-in or bot check (stop there; never work around it). Returns the path,
    or None if the download failed for another reason.
    """
    os.makedirs(VIDEO_DIR, exist_ok=True)
    have = find(video_id)
    if have:
        print(f"  using the copy already on this PC: {have}")
    else:
        cmd = ["yt-dlp", "--no-playlist", "--retries", "3", "-f", FORMAT, "--merge-output-format", "mp4",
               "-o", os.path.join(VIDEO_DIR, f"{video_id}.%(ext)s"), f"https://www.youtube.com/watch?v={video_id}"]
        if cookies:
            cmd[1:1] = ["--cookies", cookies]
        print(f"  downloading {video_id} from YouTube into {VIDEO_DIR}")
        res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        err = res.stderr or ""
        if any(m in err.lower() for m in BOT_MARKERS):
            raise BotCheck(err.strip().splitlines()[-1] if err.strip() else "bot check")
        have = find(video_id)
        if not have:
            for ln in err.strip().splitlines()[-4:]:
                print("  yt-dlp:", ln)
            return None
        update(video_id, lambda st: st.update({"file": os.path.basename(have), "downloaded_at": _now(),
                                               "downloaded_by": by, "deleted_at": None}))
    need(video_id, *needs, title=title, date=date)
    return have


def adopt(video_id, video_path=None, audio_path=None, title=None, date=None, needs=(), by="adopted"):
    """Move a copy already on this PC (pulled before this folder existed) into it."""
    os.makedirs(VIDEO_DIR, exist_ok=True)
    moved = []
    for src in (video_path, audio_path):
        if not src or not os.path.exists(src):
            continue
        dst = os.path.join(VIDEO_DIR, f"{video_id}{os.path.splitext(src)[1].lower()}")
        if os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(src):
            os.remove(src)
        else:
            shutil.move(src, dst)
        moved.append(dst)
    v = find(video_id)
    update(video_id, lambda st: st.update({"file": os.path.basename(v) if v else None,
                                           "downloaded_at": st.get("downloaded_at") or _now(),
                                           "downloaded_by": st.get("downloaded_by") or by, "deleted_at": None}))
    need(video_id, *needs, title=title, date=date)
    return moved


def _all():
    out = []
    for p in glob.glob(os.path.join(VIDEO_DIR, "*.json")):
        st = status(os.path.splitext(os.path.basename(p))[0])
        if st.get("video_id"):
            out.append(st)
    return out


def _busy(st):
    now = dt.datetime.now()
    for t in (st.get("busy") or {}).values():
        try:
            if now - dt.datetime.fromisoformat(t) < dt.timedelta(hours=STALE_BUSY_HOURS):
                return True
        except ValueError:
            return True
    return False


def _files(video_id):
    return [p for p in glob.glob(os.path.join(VIDEO_DIR, f"{video_id}.*"))
            if os.path.splitext(p)[1].lower() in MEDIA_EXTS]


def tidy(keep=KEEP, dry_run=False, log=print):
    """Delete finished videos beyond the `keep` newest. Returns the ids deleted."""
    present = [st for st in _all() if not st.get("deleted_at") and _files(st["video_id"])]
    present.sort(key=lambda st: (str(st.get("date") or ""), str(st.get("downloaded_at") or "")), reverse=True)
    gone = []
    for st in present[keep:]:
        vid = st["video_id"]
        needs = st.get("needs") or []
        left = [j for j in needs if j not in (st.get("done") or {})]
        files = _files(vid)
        recent = any(time.time() - os.path.getmtime(p) < 3600 for p in files)
        partial = glob.glob(os.path.join(VIDEO_DIR, f"{vid}*.part"))
        if not needs or left or _busy(st) or recent or partial:
            why = ("nothing recorded as needed" if not needs else f"still needs {', '.join(left)}" if left
                   else "in progress" if _busy(st) else "touched in the last hour" if recent else "download part-way")
            log(f"  keep {vid} ({st.get('date')}): {why}")
            continue
        size = sum(os.path.getsize(p) for p in files)
        log(f"  {'would delete' if dry_run else 'delete'} {vid} ({st.get('date')}): done "
            f"{', '.join(needs)}; {size / 1e6:.0f} MB")
        if not dry_run:
            for p in files:
                os.remove(p)
            update(vid, lambda s: s.update({"deleted_at": _now()}))
        gone.append(vid)
    return gone


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tidy", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    print(VIDEO_DIR)
    if a.tidy:
        tidy(dry_run=a.dry_run)
        return 0
    for st in sorted(_all(), key=lambda s: str(s.get("date") or ""), reverse=True):
        files = _files(st["video_id"])
        print(f"  {st.get('date') or '?':10}  {st['video_id']:12}  "
              f"{sum(os.path.getsize(p) for p in files) / 1e6:6.0f} MB  needs {st.get('needs')}  "
              f"done {sorted((st.get('done') or {}).keys())}  busy {sorted((st.get('busy') or {}).keys())}"
              + ("  (deleted)" if st.get("deleted_at") else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
