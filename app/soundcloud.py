"""SoundCloud fallback for tracks Soulseek couldn't find (bootlegs, free remixes, promos).

Order of preference for a matched upload:
1. The uploader's own download ("Original" file: often WAV/FLAC/MP3 320). Not flagged
   unless it turns out to be low-bitrate lossy.
2. The stream, as a last resort (AAC ~160 or MP3 128, sometimes Opus). Kept in its
   native format (no fake re-encode to 320) and flagged in the filename, the tags
   and the Downloads page.

Runs on the home IP through yt-dlp. SoundCloud Go+ previews (30 s snippets) are never taken.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import slskd as sk
from .db import DB

log = logging.getLogger("soundcloud")
_lock = threading.Lock()

LOSSLESS = {"wav", "flac", "aiff", "aif", "alac"}
# Original download first, then the best non-preview stream. m4a/mp3 before Opus
# because rekordbox can't play Opus.
FORMAT = ("download/bestaudio[ext=m4a][format_id!*=preview]/bestaudio[ext=mp3][format_id!*=preview]"
          "/bestaudio[format_id!*=preview]")
STREAM_FORMAT = FORMAT.split("/", 1)[1]
_SNIPPET = re.compile(r"\b(preview|snippet|teaser|clip|out now|coming soon)\b")
_LONG_FORM = re.compile(r"\b(live set|dj set|podcast|mixtape|radio show|episode|full set)\b")
_VERSION = re.compile(r"\b(remix|rework|bootleg|flip|edit|vip|mashup)\b")


class SoundCloudError(Exception):
    pass


def is_running() -> bool:
    return _lock.locked()


def _ydl(opts: dict):
    import yt_dlp  # imported lazily so tests and the web UI don't need it loaded
    return yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noprogress": True, **opts})


class SoundCloud:
    """Thin wrapper over yt-dlp. ydl_factory is injectable for tests."""

    def __init__(self, ydl_factory: Callable[[dict], object] = _ydl, streams: bool = True):
        self.ydl_factory = ydl_factory
        self.streams = streams

    def _run(self, opts: dict, url: str, download: bool) -> dict:
        try:
            with self.ydl_factory(opts) as ydl:
                return ydl.extract_info(url, download=download) or {}
        except Exception as e:  # yt-dlp raises DownloadError/ExtractorError and friends
            raise SoundCloudError(str(e)[:300]) from e

    def search(self, query: str, n: int = 10) -> list[dict]:
        info = self._run({"extract_flat": "in_playlist"}, f"scsearch{n}:{query}", download=False)
        return [e for e in info.get("entries") or [] if e]

    def info(self, url: str) -> dict:
        return self._run({}, url, download=False)

    def download(self, url: str, dest: Path, fmt: str) -> dict:
        dest.mkdir(parents=True, exist_ok=True)
        opts = {"format": fmt, "outtmpl": str(dest / "%(id)s.%(ext)s"), "overwrites": True}
        return self._run(opts, url, download=True)


# --- matching ---------------------------------------------------------------

def score(entry: dict, artist: str, title: str, mix: str | None, ref_length: int | None) -> tuple | None:
    """Higher is better; None means reject. entry is a flat yt-dlp search result."""
    sc_title = entry.get("title") or ""
    uploader = entry.get("uploader") or ""
    t_n = sk.norm(sc_title)
    t_words = set(t_n.split())
    hay = set(sk.norm(f"{sc_title} {uploader}").split())
    want_title = set(sk._words(re.sub(r"\(.*?\)|\[.*?\]", " ", sk.strip_part(title))))
    want_artist = set(sk._words(sk.first_artist(artist)))
    want_mix = set(sk.mix_keywords(mix))
    if not want_title or not sk.has_words(want_title, t_words, t_n):
        return None
    # The original artist or the remixer has to show up in the title or uploader name.
    if not sk.artist_in(artist, f"{sc_title} {uploader}") and not (want_mix and want_mix <= hay):
        return None
    have_part, want_part = sk.part_number(sc_title), sk.part_number(title, mix)
    if have_part != want_part and (have_part or want_part):
        return None
    if want_mix and not want_mix <= t_words | set(sk.norm(uploader).split()):
        return None
    asked = sk.norm(f"{title} {mix or ''}")
    if not want_mix and _VERSION.search(t_n) and not _VERSION.search(asked):
        return None  # someone's edit when we want the original
    if "radio" in t_n and "radio" not in asked:
        return None
    if _SNIPPET.search(t_n):
        return None
    dur = entry.get("duration") or 0
    if dur and dur < 90:
        return None
    if ref_length:
        if not dur or abs(dur - ref_length) > 10:
            return None
    elif dur > 15 * 60 or _LONG_FORM.search(t_n):
        return None  # a whole set, not the track
    official = sk.artist_in(artist, uploader) or bool(
        want_mix and want_mix <= set(sk.norm(uploader).split()))
    closeness = -abs(dur - ref_length) if ref_length and dur else 0
    extra = len(t_words - want_title - want_artist - want_mix)  # fewer stray words = cleaner title
    return (official, closeness, -extra, entry.get("view_count") or 0)


def rank(entries: list[dict], artist: str, title: str, mix: str | None,
         ref_length: int | None = None) -> list[dict]:
    scored = [(s, e) for e in entries if (s := score(e, artist, title, mix, ref_length))]
    scored.sort(key=lambda x: x[0], reverse=True)
    return [e for _, e in scored]


def query_for(artist: str, title: str, mix: str | None) -> str:
    """Plain words for a web search engine. Unlike Soulseek, these handle "Don't" fine,
    so the apostrophe stays."""
    title = re.sub(r"\(.*?\)|\[.*?\]", " ", title)
    title = re.sub(r"\b(?:feat|ft|featuring)\b\.?.*", " ", title, flags=re.I)
    keep = re.sub(r"[^\w'\u2019]+", " ", f"{sk.first_artist(artist)} {title}")
    return " ".join([*keep.split(), *sk.mix_keywords(mix)])


def rank_versions(entries: list[dict], artist: str, title: str, mix: str | None,
                  ref_length: int | None, versions: str, ranker=None) -> tuple[list[dict], bool]:
    """(ranked, other_version). Exact length first; if nothing fits, any length
    (the single when Beatport's ref is the extended), unless versions is 'strict'."""
    ranker = ranker or rank
    ranked = ranker(entries, artist, title, mix, ref_length)
    if ranked or not ref_length or versions == "strict":
        return ranked, False
    return ranker(entries, artist, title, mix, None), True


@dataclass
class Offer:
    """Another version found, held for your OK (versions='ask')."""
    source: str
    url: str
    title: str
    length: int | None
    ref: int | None

    def as_json(self) -> str:
        return json.dumps({"source": self.source, "url": self.url, "title": self.title,
                           "length": self.length, "ref": self.ref})

    def message(self, where: str) -> str:
        return f"Only another version on {where} ({other_version_note(self.length, self.ref)}). Needs your OK."


def other_version_note(length: int | None, ref: int | None) -> str:
    note = f"other version, {sk.mmss(length)}" if length else "other version"
    return note + (f" vs Beatport {sk.mmss(ref)}" if ref else "")


@dataclass
class Result:
    path: Path
    fmt: str           # e.g. "WAV (SC original)", "AAC 160 (SC stream)"
    flag: str | None   # filename/tag marker for lossy low-bitrate files, e.g. "SC 160k"
    url: str
    note: str          # line for the Downloads page and the file's comment tag


def _has_original(info: dict) -> bool:
    return any(f.get("format_id") == "download" for f in info.get("formats") or [])


def _playable_stream(info: dict) -> bool:
    return any("preview" not in (f.get("format_id") or "") for f in info.get("formats") or []
               if f.get("format_id") != "download")


def _bitrate(path: Path, fallback: float | None) -> int | None:
    try:
        from mutagen import File
        f = File(path)
        if f is not None and getattr(f.info, "bitrate", 0):
            return round(f.info.bitrate / 1000)
    except Exception:
        pass
    return round(fallback) if fallback else None


def describe(path: Path, info: dict) -> tuple[str, str | None, str]:
    """(fmt label, flag or None, note) for a downloaded file."""
    req = (info.get("requested_downloads") or [{}])[0]
    fmt_id = req.get("format_id") or info.get("format_id") or ""
    ext = path.suffix.lower().lstrip(".")
    codec = {"m4a": "AAC", "opus": "Opus", "ogg": "Vorbis"}.get(ext, ext.upper())
    original = fmt_id == "download"
    if ext in LOSSLESS:
        return f"{codec} (SC original)", None, "SoundCloud original download, lossless"
    kbps = _bitrate(path, req.get("abr") or info.get("abr"))
    where = "original" if original else "stream"
    label = f"{codec} {kbps}" if kbps else codec
    if kbps and kbps >= 315:
        return f"{label} (SC {where})", None, f"SoundCloud {where}, {label} kbps"
    flag = f"SC {kbps}k" if kbps else "SC lossy"
    return (f"{label} (SC {where})", flag,
            f"Low quality: SoundCloud {where}, {label} kbps lossy, not lossless or 320")


def fetch(client: SoundCloud, artist: str, title: str, mix: str | None, dest: Path,
          ref_length: int | None = None, sleep: Callable[[float], None] = time.sleep,
          candidates: int = 3, versions: str = "ask") -> Result | Offer | str:
    """Find and download one track. Returns a Result, or a reason string if nothing fit."""
    q = query_for(artist, title, mix)
    ranked, other = rank_versions(client.search(q), artist, title, mix, ref_length, versions)
    if not ranked:
        return f"No SoundCloud match for \"{q}\""
    if other and versions == "ask":
        e = ranked[0]
        return Offer("soundcloud", e.get("webpage_url") or e.get("url") or "", e.get("title") or "",
                     e.get("duration"), ref_length)
    stream_pick = None
    for e in ranked[:candidates]:
        url = e.get("webpage_url") or e.get("url")
        if not url:
            continue
        sleep(1)
        try:
            info = client.info(url)
        except SoundCloudError as err:
            log.info("SoundCloud info failed for %s: %s", url, err)
            continue
        if _has_original(info):
            return _download(client, url, dest, "download")
        if stream_pick is None and _playable_stream(info):
            stream_pick = url
    if stream_pick and client.streams:
        return _download(client, stream_pick, dest, STREAM_FORMAT)
    if stream_pick:
        return f"Only a SoundCloud stream for \"{q}\" (streams are off): {stream_pick}"
    return f"SoundCloud match for \"{q}\" is preview-only (Go+)"


def _download(client: SoundCloud, url: str, dest: Path, fmt: str) -> Result:
    info = client.download(url, dest, fmt)
    req = (info.get("requested_downloads") or [{}])[0]
    path = Path(req.get("filepath") or info.get("filepath") or "")
    if not path.is_file():
        raise SoundCloudError(f"yt-dlp reported no file for {url}")
    label, flag, note = describe(path, info)
    return Result(path=path, fmt=label, flag=flag, url=url, note=note)


def run(db: DB, client: SoundCloud, music_dir: Path, gap: int = 5,
        sleep: Callable[[float], None] = time.sleep, include_pending: bool = False,
        versions: str = "ask") -> int:
    """Try SoundCloud for every not-found row not tried yet. Returns how many were downloaded.

    include_pending also takes pending rows (used when Soulseek isn't set up)."""
    if not _lock.acquire(blocking=False):
        return 0
    got = 0
    dest = music_dir / "complete" / "soundcloud"
    try:
        for row in db.soundcloud_candidates(include_pending):
            bp = db.beatport_match(row["track_key"])
            ref = bp["length_s"] if bp and bp["bp_id"] else None
            try:
                res = fetch(client, row["artist"], row["title"], row["mix"], dest, ref, sleep=sleep,
                            versions=sk.versions_for(row, versions))
            except SoundCloudError as e:
                log.warning("SoundCloud failed on %s - %s: %s", row["artist"], row["title"], e)
                db.update_download(row["id"], sc_checked=1, message=f"SoundCloud error: {e}"[:300],
                                   state="not_found")
                sleep(gap)
                continue
            if isinstance(res, Result):
                rel = res.path.relative_to(music_dir / "complete")
                db.update_download(row["id"], state="done", percent=100, username="SoundCloud",
                                   filename=str(rel), fmt=res.fmt, size=res.path.stat().st_size,
                                   source="soundcloud", flag=res.flag, source_url=res.url,
                                   sc_checked=1, message=res.note)
                got += 1
            elif isinstance(res, Offer):
                db.update_download(row["id"], state="review", sc_checked=1, offer=res.as_json(),
                                   message=res.message("SoundCloud"))
            else:
                db.update_download(row["id"], state="not_found", sc_checked=1,
                                   message=(row["message"] + " · " if row["message"] and row["state"] == "not_found" else "") + res)
            sleep(gap)
    finally:
        _lock.release()
    return got
