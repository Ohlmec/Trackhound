"""Rewrite tags on downloaded FLAC/MP3 files: drop the uploader's junk, write clean data.

Source of truth, best first: the Beatport match (artist, title, mix, label, genre,
BPM, key, release, date), then the tracklist (artist, title, mix, label).
Everything else is removed: comments, URLs, encoder/ripper notes, ReplayGain from
someone else's library, lyrics, ratings, ID3v1. Cover art is kept only if it's
at least 500x500; tiny thumbnails and "downloaded from" banners go.
"""
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, COMM, ID3, ID3NoHeaderError, TALB, TBPM, TCON, TDRC, TIT2, TKEY, TPE1, TPUB
from mutagen.mp4 import MP4, MP4Cover

log = logging.getLogger("tagger")
MIN_ART = 500


@dataclass
class Tags:
    artist: str
    title: str  # includes the mix, e.g. "Eternity (Extended Mix)"
    label: str | None = None
    genre: str | None = None
    bpm: int | None = None
    key: str | None = None
    album: str | None = None
    date: str | None = None  # YYYY or YYYY-MM-DD
    note: str | None = None  # comment, used to flag low-quality SoundCloud files


def tags_for(row, match=None, label: str | None = None) -> Tags:
    """row: a downloads row; match: a beatport_matches row (or None)."""
    def title(name, mix):
        return f"{name} ({mix})" if mix else name

    keys = row.keys() if hasattr(row, "keys") else []
    note = None
    if "flag" in keys and row["flag"]:
        note = f"LOW QUALITY: {row['fmt'] or 'lossy'} from SoundCloud, not lossless or 320"

    if match is not None and match["bp_id"]:
        keys = match.keys()
        get = lambda k: match[k] if k in keys else None  # noqa: E731
        return Tags(artist=get("artists") or row["artist"],
                    title=title(get("name") or row["title"], get("mix")),
                    label=get("label") or label, genre=get("genre"), bpm=get("bpm"),
                    key=get("musical_key"), album=get("release"), date=get("release_date"), note=note)
    return Tags(artist=row["artist"], title=title(row["title"], row["mix"]), label=label, note=note)


def image_size(data: bytes) -> tuple[int, int]:
    """(width, height) of a JPEG or PNG, (0, 0) if unknown. No Pillow needed."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            seg = struct.unpack(">H", data[i + 2:i + 4])[0]
            i += 2 + seg
    return 0, 0


def good_art(data: bytes, width: int = 0, height: int = 0) -> bool:
    if not (width and height):
        width, height = image_size(data)
    return min(width, height) >= MIN_ART


def _year(date: str | None) -> str | None:
    return date[:10] if date else None


def write_flac(path: Path, t: Tags) -> None:
    f = FLAC(path)
    keep = [p for p in f.pictures if good_art(p.data, p.width, p.height)]
    f.clear_pictures()
    if f.tags is None:
        f.add_tags()
    else:
        f.tags.clear()  # drop every Vorbis comment
    vals = {"ARTIST": t.artist, "TITLE": t.title, "ALBUM": t.album, "LABEL": t.label,
            "ORGANIZATION": t.label, "GENRE": t.genre, "BPM": str(t.bpm) if t.bpm else None,
            "INITIALKEY": t.key, "DATE": _year(t.date), "COMMENT": t.note}
    for k, v in vals.items():
        if v:
            f[k] = v
    for p in keep[:1]:
        pic = Picture()
        pic.type, pic.mime, pic.data = 3, p.mime, p.data
        pic.width, pic.height, pic.depth = p.width, p.height, p.depth
        f.add_picture(pic)
    f.save()


def write_mp3(path: Path, t: Tags) -> None:
    try:
        old = ID3(path)
        art = [a for a in old.getall("APIC") if good_art(a.data)]
    except ID3NoHeaderError:
        art = []
    tags = ID3()
    tags.add(TPE1(encoding=3, text=t.artist))
    tags.add(TIT2(encoding=3, text=t.title))
    for frame, v in ((TALB, t.album), (TPUB, t.label), (TCON, t.genre), (TKEY, t.key), (TDRC, _year(t.date))):
        if v:
            tags.add(frame(encoding=3, text=v))
    if t.bpm:
        tags.add(TBPM(encoding=3, text=str(t.bpm)))
    if t.note:
        tags.add(COMM(encoding=3, lang="eng", desc="", text=t.note))
    for a in art[:1]:
        tags.add(APIC(encoding=3, mime=a.mime, type=3, desc="Cover", data=a.data))
    # Replace everything, including ID3v1; v2.3 for rekordbox/Serato/Traktor.
    ID3().delete(path, delete_v1=True, delete_v2=True)
    tags.save(path, v2_version=3, v1=0)


def write_mp4(path: Path, t: Tags) -> None:
    """AAC in .m4a (SoundCloud streams)."""
    f = MP4(path)
    art = [c for c in (f.tags or {}).get("covr", []) if good_art(bytes(c))]
    if f.tags is None:
        f.add_tags()
    else:
        f.tags.clear()
    vals = {"\xa9ART": t.artist, "\xa9nam": t.title, "\xa9alb": t.album, "\xa9gen": t.genre,
            "\xa9day": _year(t.date), "\xa9cmt": t.note}
    for k, v in vals.items():
        if v:
            f.tags[k] = [v]
    if t.bpm:
        f.tags["tmpo"] = [int(t.bpm)]
    if t.label:
        f.tags["----:com.apple.iTunes:LABEL"] = [t.label.encode()]
    if t.key:
        f.tags["----:com.apple.iTunes:initialkey"] = [t.key.encode()]
    if art:
        f.tags["covr"] = [MP4Cover(bytes(art[0]), imageformat=art[0].imageformat)]
    f.save()


def retag(path: Path, t: Tags) -> bool:
    """Rewrite tags in place. Returns False (and logs) if the file can't be tagged."""
    ext = path.suffix.lower()
    try:
        if ext == ".flac":
            write_flac(path, t)
        elif ext == ".mp3":
            write_mp3(path, t)
        elif ext == ".m4a":
            write_mp4(path, t)
        else:
            return False
        return True
    except Exception as e:  # a corrupt or odd file shouldn't stop filing
        log.warning("Couldn't retag %s: %s", path, e)
        return False
