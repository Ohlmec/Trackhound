"""YouTube Music as the last backup for tracks nothing else found. Off by default.

Searches YouTube Music's song results (the official "Topic" uploads), picks the best
match by title, artist/remixer and length (Beatport length +-10 s when known), and saves
the AAC audio stream as is (about 128 kbps, no fake re-encode). Every file is flagged
low quality: "[YT 128k]" in the filename, a comment tag and a pill on the Downloads page.

Saving YouTube audio is against YouTube's terms, which is why it's off unless
YOUTUBE=1. Runs on your normal connection through yt-dlp. YouTube sometimes asks
yt-dlp to prove it isn't a bot; then this pass just finds nothing until yt-dlp is
updated (rebuild the image).
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote_plus

from . import slskd as sk
from . import soundcloud as sc
from .db import DB

log = logging.getLogger("youtube")
_lock = threading.Lock()

# AAC first (rekordbox and Serato can't play Opus), Opus only if nothing else.
FORMAT = "bestaudio[ext=m4a]/bestaudio"


class YouTubeError(Exception):
    pass


def is_running() -> bool:
    return _lock.locked()


class YouTube:
    """Thin wrapper over yt-dlp. ydl_factory is injectable for tests."""

    def __init__(self, ydl_factory: Callable[[dict], object] = sc._ydl):
        self.ydl_factory = ydl_factory

    def _run(self, opts: dict, url: str, download: bool) -> dict:
        try:
            with self.ydl_factory(opts) as ydl:
                return ydl.extract_info(url, download=download) or {}
        except Exception as e:  # yt-dlp raises DownloadError/ExtractorError and friends
            raise YouTubeError(str(e)[:300]) from e

    def search(self, query: str, n: int = 10) -> list[dict]:
        url = f"https://music.youtube.com/search?q={quote_plus(query)}#songs"
        info = self._run({"extract_flat": "in_playlist", "playlistend": n}, url, download=False)
        return [e for e in info.get("entries") or [] if e]

    def download(self, url: str, dest: Path) -> dict:
        dest.mkdir(parents=True, exist_ok=True)
        opts = {"format": FORMAT, "outtmpl": str(dest / "%(id)s.%(ext)s"), "overwrites": True}
        return self._run(opts, url, download=True)


def _as_sc_entry(e: dict) -> dict:
    """Shape a YouTube Music result like a SoundCloud one so the same scoring applies.
    Song results put the artist in channel/uploader ("Artist - Topic") or in artists."""
    artists = e.get("artists") or ([e["artist"]] if e.get("artist") else [])
    uploader = " ".join(filter(None, [e.get("channel") or e.get("uploader"), *artists]))
    return {"title": e.get("title") or "", "uploader": uploader.replace(" - Topic", ""),
            "duration": e.get("duration"), "view_count": e.get("view_count")}


def rank(entries: list[dict], artist: str, title: str, mix: str | None,
         ref_length: int | None = None) -> list[dict]:
    scored = [(s, e) for e in entries if (s := sc.score(_as_sc_entry(e), artist, title, mix, ref_length))]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [e for _, e in scored]


@dataclass
class Result:
    path: Path
    fmt: str
    flag: str
    url: str
    note: str


def describe(path: Path, info: dict) -> tuple[str, str, str]:
    req = (info.get("requested_downloads") or [{}])[0]
    ext = path.suffix.lower().lstrip(".")
    codec = {"m4a": "AAC", "opus": "Opus", "webm": "Opus"}.get(ext, ext.upper())
    kbps = sc._bitrate(path, req.get("abr") or info.get("abr"))
    label = f"{codec} {kbps}" if kbps else codec
    flag = f"YT {kbps}k" if kbps else "YT lossy"
    return f"{label} (YouTube)", flag, f"Low quality: YouTube Music stream, {label} kbps lossy"


def fetch(client: YouTube, artist: str, title: str, mix: str | None, dest: Path,
          ref_length: int | None = None, versions: str = "ask") -> Result | sc.Offer | str:
    q = sc.query_for(artist, title, mix)
    ranked, other = sc.rank_versions(client.search(q), artist, title, mix, ref_length, versions, ranker=rank)
    if not ranked:
        return f"No YouTube Music match for \"{q}\""
    e = ranked[0]
    url = e.get("url") or e.get("webpage_url")
    if e.get("id") and not (url or "").startswith("http"):
        url = f"https://music.youtube.com/watch?v={e['id']}"
    if other and versions == "ask":
        return sc.Offer("youtube", url or "", e.get("title") or "", e.get("duration"), ref_length)
    info = client.download(url, dest)
    req = (info.get("requested_downloads") or [{}])[0]
    path = Path(req.get("filepath") or info.get("filepath") or "")
    if not path.is_file():
        raise YouTubeError(f"yt-dlp reported no file for {url}")
    fmt, flag, note = describe(path, info)
    return Result(path=path, fmt=fmt, flag=flag, url=url, note=note)


def run(db: DB, client: YouTube, music_dir: Path, soundcloud_on: bool, gap: int = 5,
        sleep: Callable[[float], None] = time.sleep, include_pending: bool = False,
        versions: str = "ask") -> int:
    """Try YouTube Music for every row nothing else found. Returns how many were downloaded."""
    if not _lock.acquire(blocking=False):
        return 0
    got = 0
    dest = music_dir / "complete" / "youtube"
    try:
        for row in db.youtube_candidates(soundcloud_on, include_pending):
            bp = db.beatport_match(row["track_key"])
            ref = bp["length_s"] if bp and bp["bp_id"] else None
            try:
                res = fetch(client, row["artist"], row["title"], row["mix"], dest, ref,
                            versions=sk.versions_for(row, versions))
            except YouTubeError as e:
                log.warning("YouTube failed on %s - %s: %s", row["artist"], row["title"], e)
                db.update_download(row["id"], yt_checked=1, state="not_found",
                                   message=f"YouTube error: {e}"[:300])
                sleep(gap)
                continue
            if isinstance(res, Result):
                rel = res.path.relative_to(music_dir / "complete")
                db.update_download(row["id"], state="done", percent=100, username="YouTube",
                                   filename=str(rel), fmt=res.fmt, size=res.path.stat().st_size,
                                   source="youtube", flag=res.flag, source_url=res.url,
                                   yt_checked=1, message=res.note)
                got += 1
            elif isinstance(res, sc.Offer):
                db.update_download(row["id"], state="review", yt_checked=1, offer=res.as_json(),
                                   message=res.message("YouTube Music"))
            else:
                prev = row["message"] + " · " if row["message"] and row["state"] == "not_found" else ""
                db.update_download(row["id"], state="not_found", yt_checked=1, message=prev + res)
            sleep(gap)
    finally:
        _lock.release()
    return got
