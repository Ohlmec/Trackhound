"""Your existing music library, so the app doesn't download what you already own.

Every audio file under the library roots (mounted read-only at /library/...) is
indexed: artist, title, mix and length from its tags, falling back to the file name.
The index is incremental (unchanged files are skipped) and refreshed weekly.

Before a pending track is searched, it's looked up here. If you own it as lossless
or a real 320 it's marked "owned" and skipped; a lower-bitrate copy doesn't count,
so the download goes ahead as an upgrade.
"""
from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from . import slskd as sk
from .db import DB, now

log = logging.getLogger("library")
_lock = threading.Lock()

AUDIO = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a", ".alac", ".ogg", ".opus"}
LOSSLESS = {".flac", ".wav", ".aiff", ".aif", ".alac"}
_MIXISH = re.compile(r"\b(mix|remix|edit|dub|rework|version|bootleg|vip|flip|instrumental)\b", re.I)
_VERSION = re.compile(r"\b(remix|rework|bootleg|flip|vip)\b")
_EDIT = re.compile(r"\b(radio edit|radio mix|edit|short)\b")


def is_running() -> bool:
    return _lock.locked()


@dataclass
class Entry:
    artist: str
    title: str
    mix: str | None
    length_s: int | None
    kbps: int | None


def split_mix(title: str) -> tuple[str, str | None]:
    """'Eternity (Extended Mix)' -> ('Eternity', 'Extended Mix'). Keeps '(feat. X)' in the title."""
    m = re.search(r"\s*[\(\[]([^\)\]]+)[\)\]]\s*$", title or "")
    if m and _MIXISH.search(m.group(1)):
        return title[: m.start()].strip(), m.group(1).strip()
    return (title or "").strip(), None


def from_filename(stem: str) -> tuple[str, str]:
    """'01 Anyma - Eternity (Extended Mix)' -> ('Anyma', 'Eternity (Extended Mix)')."""
    stem = re.sub(r"^\s*\d{1,3}[\s.\-_]+", "", stem)
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        return a.strip(), t.strip()
    return "", stem.strip()


def read_file(path: Path) -> Entry | None:
    artist = title = ""
    length = kbps = None
    try:
        from mutagen import File
        f = File(path, easy=True)
        if f is not None:
            tags = f.tags or {}
            artist = ", ".join(tags.get("artist", []) or [])
            title = " ".join(tags.get("title", []) or [])
            if getattr(f, "info", None):
                length = int(f.info.length) if getattr(f.info, "length", 0) else None
                kbps = round(f.info.bitrate / 1000) if getattr(f.info, "bitrate", 0) else None
    except Exception as e:  # unreadable file: fall back to the name
        log.debug("Can't read tags of %s: %s", path, e)
    if not artist or not title:
        fa, ft = from_filename(path.stem)
        artist, title = artist or fa, title or ft
    # Badly tagged files often carry "Artist - Title" in the title tag.
    if " - " in title:
        ta, tt = title.split(" - ", 1)
        if not artist or set(sk._words(artist)) <= set(sk._words(ta)) or set(sk._words(ta)) <= set(sk._words(artist)):
            artist, title = ta.strip(), tt.strip()
    if not title:
        return None
    title, mix = split_mix(title)
    return Entry(artist, title, mix, length, kbps)


def good_quality(ext: str, kbps: int | None) -> bool:
    if ext in LOSSLESS:
        return True
    if ext == ".m4a":
        return (kbps or 0) >= 250  # ALAC in .m4a reports a high bitrate too
    return (kbps or 0) >= 315


def ensure_keys(db: DB) -> None:
    """Re-key indexed titles once after the matching rules change (no file reads)."""
    if db.meta("library_key_version") != KEY_VERSION:
        n = db.rekey_library(_title_key)
        db.set_meta("library_key_version", KEY_VERSION)
        if n:
            log.info("Library: re-keyed %d titles for the new matching rules", n)


def scan(db: DB, roots: list[Path]) -> dict:
    """Index (or refresh) every audio file under roots. Returns counts."""
    if not _lock.acquire(blocking=False):
        return {"busy": True}
    try:
        ensure_keys(db)
        known = db.library_mtimes()
        seen: set[str] = set()
        added = 0
        for root in roots:
            if not root.is_dir():
                continue
            for dirpath, dirnames, files in os.walk(root):
                dirnames[:] = [d for d in dirnames if not d.startswith((".", "_Serato_", "@"))]
                for name in files:
                    p = Path(dirpath) / name
                    ext = p.suffix.lower()
                    if ext not in AUDIO or name.startswith("._"):
                        continue
                    key = str(p)
                    seen.add(key)
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    if known.get(key) == (int(st.st_mtime), st.st_size):
                        continue
                    e = read_file(p)
                    if e is None:
                        continue
                    db.save_library_file(key, int(st.st_mtime), st.st_size, e, ext.lstrip("."),
                                         good_quality(ext, e.kbps), _title_key(e.title))
                    added += 1
        gone = [k for k in known if k not in seen and any(k.startswith(str(r)) for r in roots)]
        db.delete_library_files(gone)
        total = db.library_count()
        db.set_meta("library_scanned_at", now())
        log.info("Library scan: %d files, %d new/changed, %d gone", total, added, len(gone))
        return {"total": total, "added": added, "removed": len(gone)}
    finally:
        _lock.release()


KEY_VERSION = "2"  # bump when _title_key or slskd.norm changes (2: apostrophes join words)


def _title_key(title: str) -> str:
    """Lookup key: the title's words, without '(feat. ...)' or part numbers, sorted."""
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", sk.strip_part(title))
    t = re.sub(r"\b(feat|ft|featuring)\b.*", " ", t, flags=re.I)
    return " ".join(sorted(set(sk._words(t))))


_ARTIST_SPLIT = re.compile(r"\s*(?:,|&|\+|/| x | vs\.? | feat\.? | ft\.? | featuring | and | with )\s*", re.I)


def artists_of(artist: str) -> list[str]:
    """'Gary Gritness, Kassian' -> ['Gary Gritness', 'Kassian']; also &, x, vs, feat, and."""
    return [a.strip() for a in _ARTIST_SPLIT.split(artist or "") if a.strip()] or [artist or ""]


def same_track(f, artist: str, title: str, mix: str | None, ref_length: int | None = None) -> bool:
    """Does library row f hold this track (same version)?"""
    hay = set(sk.norm(f"{f['artist']} {f['title']}").split())
    if not any(set(sk._words(a)) <= hay for a in artists_of(artist) if sk._words(a)):
        return False  # none of the credited artists appears (order and separators don't matter)
    if sk.part_number(title, mix) != sk.part_number(f["title"], f["mix"]):
        return False
    want_mix = set(sk.mix_keywords(mix))
    have = sk.norm(f"{f['title']} {f['mix'] or ''}")
    have_w = set(have.split()) | set(sk.norm(f["artist"]).split())
    asked = sk.norm(f"{title} {mix or ''}")
    if want_mix and not want_mix <= have_w:
        return False
    if not want_mix and _VERSION.search(have) and not _VERSION.search(asked):
        return False  # you own a remix, not this one
    if _EDIT.search(have) and not _EDIT.search(asked):
        return False  # a radio edit doesn't count for mixing
    if ref_length and f["length_s"] and f["length_s"] < ref_length - 30:
        return False
    return True


def find(db: DB, artist: str, title: str, mix: str | None, ref_length: int | None = None):
    """(best owned copy or None, any copy or None)."""
    hits = [f for f in db.library_by_title(_title_key(title)) if same_track(f, artist, title, mix, ref_length)]
    good = [f for f in hits if f["good"]]
    best = max(good, key=lambda f: (f["ext"] in ("flac", "wav", "aiff", "aif"), f["kbps"] or 0)) if good else None
    return best, (hits[0] if hits else None)


def short(path: str) -> str:
    """'/library/1/djtt/Anyma/x.flac' -> 'djtt/Anyma/x.flac' for display."""
    parts = Path(path).parts
    return str(Path(*parts[3:])) if len(parts) > 4 and parts[1] == "library" else path


def mark_owned(db: DB) -> int:
    """Skip pending downloads you already own in good quality. Returns how many were skipped."""
    if not db.library_count():
        return 0
    skipped = 0
    for row in [*db.downloads("pending"), *db.downloads("not_found")]:
        if row["quality_retry"]:
            continue
        bp = db.beatport_match(row["track_key"])
        ref = bp["length_s"] if bp and bp["bp_id"] else None
        best, any_copy = find(db, row["artist"], row["title"], row["mix"], ref)
        if best:
            db.update_download(row["id"], state="owned", filename=best["path"], fmt=best["ext"].upper(),
                               message="In library: " + short(best["path"]))
            skipped += 1
        elif any_copy and not row["message"]:
            db.update_download(row["id"], message=f"Upgrading: library copy is {any_copy['ext'].upper()} "
                                                  f"{any_copy['kbps'] or '?'} kbps ({short(any_copy['path'])})")
    return skipped
