"""Import a Beatport playlist that the user's own browser sent us.

The same "Send to Trackhound" bookmark works on beatport.com: on a playlist page it
posts the page you're looking at. Nothing here logs into or calls Beatport as your
main account; the page is only read. Track details are then looked up by Beatport
track id with the throwaway account (when set up), which gives exact names, mixes
and lengths for Soulseek matching and tagging.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from . import beatport as bp
from .db import DB
from .parser import SetSummary, Track

log = logging.getLogger("bpimport")

HOSTS = {"www.beatport.com", "beatport.com"}
_TRACK_HREF = re.compile(r"/track/([^/?#]+)/(\d+)")
_PLAYLIST_ID = re.compile(r"/playlists?/(?:[^/]+/)?(\d+)")
FOUND_VIA = "beatport playlist"


class BeatportImportError(ValueError):
    pass


def is_beatport(url: str) -> bool:
    p = urlparse(url or "")
    return p.scheme == "https" and p.hostname in HOSTS


# --- reading the page --------------------------------------------------------

def _walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def _api_tracks(soup: BeautifulSoup) -> dict[int, bp.BPTrack]:
    """Track objects embedded in the page's Next.js data, keyed by id (may be empty)."""
    out: dict[int, bp.BPTrack] = {}
    for script in soup.find_all("script"):
        text = script.string or ""
        if script.get("id") != "__NEXT_DATA__" and "mix_name" not in text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        for d in _walk(data):
            if "mix_name" in d and "name" in d and str(d.get("id", "")).isdigit() and d.get("artists") is not None:
                try:
                    t = bp.BPTrack.from_api(d)
                except (KeyError, TypeError, ValueError, AttributeError):
                    continue
                out.setdefault(t.id, t)
    return out


def _row_for(a):
    """Smallest ancestor of a track link that holds artist links and no other track."""
    tid = _TRACK_HREF.search(a.get("href", "")).group(2)
    node = a
    for _ in range(8):
        node = node.parent
        if node is None or node.name in ("body", "html"):
            return None
        ids = {m.group(2) for x in node.find_all("a", href=True) if (m := _TRACK_HREF.search(x["href"]))}
        if len(ids) > 1 or (ids and tid not in ids):
            return None
        if node.find("a", href=re.compile(r"/artist/")):
            return node
    return None


def _dom_track(a) -> tuple[str, str | None, list[str]]:
    """(title, mix, artists) from the link and its row, best effort."""
    parts = [s.get_text(" ", strip=True) for s in a.find_all(["span", "div"], recursive=False)]
    parts = [p for p in parts if p]
    if len(parts) >= 2:
        title, mix = parts[0], parts[-1]
    else:
        title, mix = a.get_text(" ", strip=True), None
    row = _row_for(a)
    artists: list[str] = []
    if row is not None:
        for x in row.find_all("a", href=re.compile(r"/artist/")):
            name = x.get_text(" ", strip=True)
            if name and name not in artists:
                artists.append(name)
    return title, mix, artists


def playlist_name(soup: BeautifulSoup) -> str:
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)
    t = soup.title.get_text(strip=True) if soup.title else ""
    return re.split(r"\s+[|:]\s+Beatport|\s+::\s+", t)[0].strip() or "Beatport playlist"


def read_page(html: str) -> tuple[str, list[dict]]:
    """(playlist name, tracks in page order). Each track: id, slug, title, mix, artists, api (BPTrack|None)."""
    soup = BeautifulSoup(html, "lxml")
    embedded = _api_tracks(soup)
    seen: set[int] = set()
    tracks: list[dict] = []
    for a in soup.find_all("a", href=True):
        m = _TRACK_HREF.search(a["href"])
        if not m:
            continue
        tid = int(m.group(2))
        if tid in seen:
            continue
        title, mix, artists = _dom_track(a)
        if tid not in embedded and (not title or not artists):
            continue  # artwork link (text link comes next) or a promo/banner link outside the list
        seen.add(tid)
        tracks.append({"id": tid, "slug": m.group(1), "title": title, "mix": mix,
                       "artists": artists, "api": embedded.get(tid)})
    return playlist_name(soup), tracks


# --- saving ------------------------------------------------------------------

def _to_track(pos: int, t: dict) -> Track:
    api: bp.BPTrack | None = t.get("api")
    if api:
        return Track(pos, ", ".join(api.artists) or "Unknown", api.name, api.mix, api.label, False,
                     track_url=bp.track_url(api.id, api.slug), genre=api.genre, duration_s=api.length_s)
    return Track(pos, ", ".join(t["artists"]) or "Unknown", t["title"], t["mix"], None, False,
                 track_url=bp.track_url(t["id"], t["slug"]))


def import_page(db: DB, url: str, html: str) -> dict:
    if not is_beatport(url):
        raise BeatportImportError("Only beatport.com pages can be sent here.")
    name, found = read_page(html)
    if not found:
        raise BeatportImportError("No tracks found on that page. Open a playlist and let it load, then send again.")
    path = urlparse(url).path
    m = _PLAYLIST_ID.search(path)
    key = f"bp-playlist-{m.group(1)}" if m else "bp-page-" + re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")
    title = f"Beatport playlist - {name}"
    set_id = db.add_set(SetSummary(key, url.split("#")[0], title, date.today(), []), found_via=FOUND_VIA)

    # Merge with what's already saved, so sending page 2 of a long playlist adds to page 1.
    existing = db.tracks_for([set_id])
    have = {int(mm.group(2)) for r in existing if r["track_url"] and (mm := _TRACK_HREF.search(r["track_url"]))}
    tracks = [Track(r["position"], r["artist"], r["title"], r["mix"], r["label"], bool(r["is_id"]),
                    r["cue"], r["track_url"], r["genre"], r["duration_s"]) for r in existing]
    pos = max((t.position for t in tracks), default=0)
    added = 0
    for t in found:
        if t["id"] in have:
            continue
        pos += 1
        tracks.append(_to_track(pos, t))
        if t.get("api"):
            db.save_beatport_match(db.track_key(*_names(tracks[-1])), t["api"])
        added += 1
    db.save_tracks(set_id, tracks)
    n = len(tracks)
    with db.conn() as c:
        c.execute("UPDATE sets SET tracks_ided = ?, tracks_total = ? WHERE id = ?", (n, n, set_id))
    return {"kind": "beatport", "title": title, "name": name, "tracks": n, "added": added, "set_id": set_id,
            "needs_lookup": sum(1 for t in found if not t.get("api"))}


def _names(t: Track) -> tuple[str, str, str | None]:
    return t.artist, t.title, t.mix


def resolve(db: DB, client: bp.Beatport, set_id: int) -> int:
    """Replace page-scraped names with exact Beatport data (throwaway account, by track id).
    Returns how many tracks were updated. Never raises on Beatport errors."""
    rows = db.tracks_for([set_id])
    tracks: list[Track] = []
    updated = 0
    for r in rows:
        t = Track(r["position"], r["artist"], r["title"], r["mix"], r["label"], bool(r["is_id"]),
                  r["cue"], r["track_url"], r["genre"], r["duration_s"])
        m = _TRACK_HREF.search(r["track_url"] or "")
        if m and not r["duration_s"]:
            try:
                api = client.track(int(m.group(2)))
            except bp.BeatportError as e:
                log.info("Beatport lookup failed for %s: %s", r["track_url"], e)
                api = None
            if api:
                t = _to_track(r["position"], {"api": api})
                db.save_beatport_match(db.track_key(t.artist, t.title, t.mix), api)
                updated += 1
        tracks.append(t)
    if updated:
        db.save_tracks(set_id, tracks)
    return updated
