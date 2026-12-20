"""Pending performances and public YouTube channel feeds. No media downloads."""
import re
import threading
from datetime import date
from http.client import HTTPException
from urllib.request import build_opener, HTTPRedirectHandler
from xml.etree import ElementTree as ET

from . import mixesdb
from .db import DB, now
from .parser import SetSummary, Track, split_title

CHANNELS = {
    "UCsN8M73DMWa8SPp5o_0IAQQ": "Tomorrowland",
    "UCX9fOfRkHANZM8iFWhMSpNg": "Ultra",
    "UCPKT_csvP72boVX0XrMtagQ": "Cercle",
    "UCr45VhwCBYwMfdN-gz7W_OA": "Insomniac",
}
CHANNEL_ID = re.compile(r"UC[A-Za-z0-9_-]{22}")
PERFORMANCE = re.compile(r"\b(live|sets?|mix|tomorrowland|ultra|edc|cercle|festival|boiler room|b2b)\b| @ ", re.I)
PROMO = re.compile(r"\b(coming soon|premieres|announced|line.up|shorts?|recap|after ?movie|trailer|teaser|lineup|tickets|interview|announcement|highlights|out now)\b", re.I)
STAMP = re.compile(r"^\[?((?:\d{1,2}:)?\d{1,3}:[0-5]\d)\]?\s+(?:[-–]\s+)?(.+?)\s+[-–]\s+(.+)$")


def words(value):
    return " ".join(re.findall(r"[^\W_]+", mixesdb.strip_accents(value).casefold()))


def matches(title, names):
    text = f" {words(title)} "
    return next((name for name in names if words(name) and f" {words(name)} " in text), None)


def pending(db: DB, prefix=""):
    with db.conn() as c:
        return c.execute(
            "SELECT * FROM discoveries WHERE dismissed=0 AND source_id LIKE ? ORDER BY source_date DESC, title",
            (prefix + "%",)).fetchall()


def record(db: DB, summary: SetSummary, tracks: list[Track], via: str) -> int:
    """Promote a discovery in one transaction, preserving any previous user decisions."""
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        key = summary.tl_id
        if c.execute("SELECT 1 FROM sets WHERE tl_id=?", (key,)).fetchone():
            return 0
        if c.execute("SELECT 1 FROM discoveries WHERE source_id=? AND dismissed=1", (key,)).fetchone():
            return 0
        if not any(not t.is_id for t in tracks):
            c.execute("""INSERT INTO discoveries(source_id,title,url,source_date,via) VALUES(?,?,?,?,?)
                         ON CONFLICT(source_id) DO UPDATE SET title=excluded.title,url=excluded.url,via=excluded.via""",
                      (key, summary.title, summary.url, summary.set_date.isoformat(), via))
            return 0
        set_id = db.insert_set(c, summary, via)
        db.replace_tracks(c, set_id, tracks)
        c.execute("DELETE FROM discoveries WHERE source_id=?", (key,))
        return 1


def chapters(description: str) -> list[Track]:
    tracks = []
    for line in description.splitlines():
        m = STAMP.fullmatch(line.strip())
        if not m:
            continue
        cue, artist, full = m.groups()
        title, mix = split_title(full)
        unknown = any(words(s) in {"", "id", "unknown", "unreleased", "tba"} for s in (artist, title))
        tracks.append(Track(len(tracks) + 1, artist, title, mix, None, unknown, cue))
    return tracks


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(channel):
    if not CHANNEL_ID.fullmatch(channel):
        raise ValueError("Invalid channel ID")
    with build_opener(NoRedirect).open("https://www.youtube.com/feeds/videos.xml?channel_id=" + channel, timeout=15) as resp:
        return resp.read(2_000_000)


def scan(db, read=fetch):
    djs = [w["name"] for w in db.watchlist(enabled_only=True) if w["kind"] == "dj"]
    festivals = [name for name, day in festival_list(db) if not day or day <= date.today().isoformat()]
    added, failed = 0, []
    if not (djs or festivals):
        return added, failed
    channels = dict(CHANNELS)
    for channel in (db.meta("channels") or "").splitlines():
        channels.setdefault(channel, channel)
    for channel, label in channels.items():
        try:
            root = ET.fromstring(read(channel))
            if root.tag.split("}")[-1] != "feed":
                raise ValueError("Invalid feed")
        except (OSError, HTTPException, ET.ParseError, ValueError):
            failed.append(label)
            continue
        for entry in root.findall("{*}entry"):
            vid = entry.findtext("{*}videoId", "")
            title = entry.findtext("{*}title", "")
            link = entry.find("{*}link")
            if not re.fullmatch(r"[\w-]{11}", vid) or PROMO.search(title):
                continue
            if link is not None and "/shorts/" in link.get("href", ""):
                continue
            dj = matches(title, djs)
            festival = matches(title, festivals)
            if not (dj or festival):
                continue
            try:
                published = date.fromisoformat(entry.findtext("{*}published", "")[:10])
            except ValueError:
                continue
            tracks = chapters(entry.findtext("{*}group/{*}description", ""))
            if not PERFORMANCE.search(title) and not festival and len(tracks) < 2:
                continue
            summary = SetSummary("youtube:" + vid, "https://www.youtube.com/watch?v=" + vid,
                                 title, published, [], sum(not t.is_id for t in tracks), len(tracks))
            via = f"dj:{dj}" if dj else f"festival:{festival}"
            added += record(db, summary, tracks, via)
    return added, failed


def festival_list(db):
    return [tuple(row.split("|", 1)) for row in (db.meta("festivals") or "").splitlines() if "|" in row]


feed_lock = threading.Lock()


def refresh(db):
    if not feed_lock.acquire(blocking=False):
        return
    try:
        added, failed = scan(db)
        status = f"{now()[:16].replace('T', ' ')} UTC · {added} new tracklists"
        if failed:
            status += " · Unavailable: " + ", ".join(failed)
        db.set_meta("feed_status", status)
    finally:
        feed_lock.release()
