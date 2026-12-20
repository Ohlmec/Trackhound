"""Spotify playlists in, with no Spotify account or API key.

Two ways in:
- The Send to Trackhound bookmark on an open.spotify.com playlist or album page. The
  bookmark fetches that playlist's public embed page in your own browser (same site,
  so no login) and sends it here. The embed lists the first 100 tracks.
- A CSV file from Exportify (exportify.net) or a similar tool, for longer playlists
  or private ones. Columns are matched by name, so Trackhound's own Soulseek CSV
  (Artist,Title,...) works too.

Either way the playlist becomes a set like any other: matched, deduped against your
library, and queued for download. With the Beatport lookup set up, each track's
name, mix and length are replaced by Beatport's, so Soulseek gets searched for the
exact version.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
from datetime import date
from urllib.parse import urlparse

from . import beatport as bp
from .db import DB
from .parser import SetSummary, Track

log = logging.getLogger("spotify")

HOSTS = {"open.spotify.com"}
FOUND_VIA = "spotify playlist"
_PATH = re.compile(r"^/(?:intl-[a-z-]+/)?(?:embed/)?(playlist|album)/([A-Za-z0-9]+)")
# "Title - Extended Mix", "Title - Kevin de Vries Remix", "Title - 2019 Remaster"
_DASH_MIX = re.compile(r"^(?P<title>.+?)\s+-\s+(?P<mix>[^-]*\b(?:mix|remix|edit|rework|version|dub|vip|bootleg|"
                       r"remaster(?:ed)?|instrumental|acoustic|live)\b[^-]*)$", re.I)
_PAREN_MIX = re.compile(r"^(?P<title>.+?)\s*\((?P<mix>[^()]*\b(?:mix|remix|edit|rework|version|dub|vip|bootleg)\b"
                        r"[^()]*)\)$", re.I)


class SpotifyImportError(ValueError):
    pass


def is_spotify(url: str) -> bool:
    p = urlparse(url or "")
    return p.scheme == "https" and p.hostname in HOSTS


def split_mix(title: str) -> tuple[str, str | None]:
    """'Ivory - Kevin de Vries Remix' -> ('Ivory', 'Kevin de Vries Remix')."""
    title = (title or "").strip()
    for rx in (_DASH_MIX, _PAREN_MIX):
        m = rx.match(title)
        if m:
            return m.group("title").strip(), m.group("mix").strip()
    return title, None


def _artists(text: str) -> str:
    parts = [a.strip() for a in re.split(r"\s*[,;]\s*|\u00a0?\u2022\u00a0?", text or "") if a.strip()]
    return ", ".join(dict.fromkeys(parts)) or "Unknown"


# --- reading -----------------------------------------------------------------

def read_embed(html: str) -> tuple[str, list[dict]]:
    """(name, tracks) from an open.spotify.com/embed/... page. Track: title, artists, duration_s."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html or "", re.S)
    if not m:
        raise SpotifyImportError("That wasn't a Spotify playlist page. Open the playlist and send again.")
    try:
        entity = json.loads(m.group(1))["props"]["pageProps"]["state"]["data"]["entity"]
    except (ValueError, KeyError, TypeError):
        raise SpotifyImportError("Couldn't read the playlist from that page (Spotify may have changed it).")
    tracks = []
    for t in entity.get("trackList") or []:
        if not t.get("title") or t.get("entityType", "track") != "track":
            continue
        dur = t.get("duration")
        tracks.append({"title": t["title"], "artists": t.get("subtitle") or "",
                       "duration_s": round(dur / 1000) if dur else None, "uri": t.get("uri")})
    return entity.get("name") or entity.get("title") or "Spotify playlist", tracks


_COLS = {
    "title": ("track name", "title", "name", "track", "song"),
    "artists": ("artist name(s)", "artist names", "artists", "artist"),
    "duration_ms": ("track duration (ms)", "duration (ms)", "duration_ms"),
    "length_s": ("length", "duration", "duration_s"),
    "uri": ("track uri", "spotify uri", "uri"),
}


def read_csv(data: bytes) -> list[dict]:
    """Tracks from an Exportify-style CSV (or any CSV with title and artist columns)."""
    text = data.decode("utf-8-sig", errors="replace")
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise SpotifyImportError("That CSV is empty.")
    header = [h.strip().lower() for h in rows[0]]
    col = {k: next((header.index(n) for n in names if n in header), None) for k, names in _COLS.items()}
    if col["title"] is None or col["artists"] is None:
        raise SpotifyImportError("Couldn't find the track name and artist columns in that CSV.")

    def cell(r, k):
        i = col[k]
        return r[i].strip() if i is not None and i < len(r) else ""

    tracks = []
    for r in rows[1:]:
        title = cell(r, "title")
        if not title:
            continue
        dur = None
        if cell(r, "duration_ms").isdigit():
            dur = round(int(cell(r, "duration_ms")) / 1000)
        elif cell(r, "length_s").isdigit():
            dur = int(cell(r, "length_s"))
        tracks.append({"title": title, "artists": cell(r, "artists"), "duration_s": dur or None,
                       "uri": cell(r, "uri") or None})
    if not tracks:
        raise SpotifyImportError("No tracks in that CSV.")
    return tracks


# --- saving ------------------------------------------------------------------

def save(db: DB, key: str, url: str, name: str, found: list[dict]) -> dict:
    """Save as a set (merging with an earlier send of the same playlist)."""
    title = f"Spotify playlist - {name}"
    set_id = db.add_set(SetSummary(key, url, title, date.today(), []), found_via=FOUND_VIA)
    existing = db.tracks_for([set_id])
    tracks = [Track(r["position"], r["artist"], r["title"], r["mix"], r["label"], bool(r["is_id"]),
                    r["cue"], r["track_url"], r["genre"], r["duration_s"]) for r in existing]
    have = {(r["track_url"] or f"{r['artist']}|{r['title']}|{r['mix']}").lower() for r in existing}
    pos = max((t.position for t in tracks), default=0)
    added = 0
    for f in found:
        t_title, mix = split_mix(f["title"])
        artist = _artists(f["artists"])
        link = _track_link(f.get("uri"))
        ident = (link or f"{artist}|{t_title}|{mix}").lower()
        if ident in have:
            continue
        have.add(ident)
        pos += 1
        tracks.append(Track(pos, artist, t_title, mix, None, False, track_url=link, duration_s=f.get("duration_s")))
        added += 1
    db.save_tracks(set_id, tracks)
    n = len(tracks)
    with db.conn() as c:
        c.execute("UPDATE sets SET tracks_ided = ?, tracks_total = ? WHERE id = ?", (n, n, set_id))
    return {"kind": "spotify", "title": title, "name": name, "tracks": n, "added": added, "set_id": set_id}


def _track_link(uri: str | None) -> str | None:
    m = re.match(r"spotify:track:([A-Za-z0-9]+)$", uri or "")
    return f"https://open.spotify.com/track/{m.group(1)}" if m else None


def import_page(db: DB, url: str, html: str) -> dict:
    if not is_spotify(url):
        raise SpotifyImportError("Only open.spotify.com pages can be sent here.")
    m = _PATH.match(urlparse(url).path)
    if not m:
        raise SpotifyImportError("Open a Spotify playlist or album, then send it.")
    name, found = read_embed(html)
    if not found:
        raise SpotifyImportError("No tracks found in that playlist.")
    kind, sid = m.groups()
    res = save(db, f"spotify-{kind}-{sid}", f"https://open.spotify.com/{kind}/{sid}", name, found)
    res["capped"] = len(found) >= 100
    return res


def import_csv(db: DB, filename: str, data: bytes) -> dict:
    found = read_csv(data)
    name = re.sub(r"\.csv$", "", (filename or "playlist").rsplit("/", 1)[-1], flags=re.I).replace("_", " ").strip()
    key = "spotify-csv-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return save(db, key, "", name or "playlist", found)


def resolve(db: DB, client: bp.Beatport, set_id: int) -> int:
    """Use Beatport as the source of truth: swap each track's names, mix and length for
    the Beatport match (throwaway account, cached). Unmatched tracks keep Spotify's data.
    Returns how many tracks were updated. Never raises on Beatport errors."""
    tracks: list[Track] = []
    updated = 0
    for r in db.tracks_for([set_id]):
        t = Track(r["position"], r["artist"], r["title"], r["mix"], r["label"], bool(r["is_id"]),
                  r["cue"], r["track_url"], r["genre"], r["duration_s"])
        if "beatport.com" not in (r["track_url"] or ""):
            hit = None
            try:
                cands = client.search_tracks(bp.query_for(t.artist, t.title, t.mix))
                hit = bp.match(cands, t.artist, t.title, t.mix)
                if hit is None and t.mix is None:
                    # Spotify often leaves "Extended Mix" off; take the extended when the
                    # length says that's what this is, else the original.
                    hit = _by_length(cands, t)
            except bp.BeatportError as e:
                log.info("Beatport lookup failed for %s - %s: %s", t.artist, t.title, e)
            if hit and (not t.duration_s or not hit.length_s or abs(hit.length_s - t.duration_s) <= 10):
                t = Track(r["position"], ", ".join(hit.artists) or t.artist, hit.name, hit.mix, hit.label, False,
                          track_url=hit.url, genre=hit.genre, duration_s=hit.length_s)
                db.save_beatport_match(db.track_key(t.artist, t.title, t.mix), hit)
                updated += 1
        tracks.append(t)
    if updated:
        db.save_tracks(set_id, tracks)
    return updated


def _by_length(cands: list[bp.BPTrack], t: Track) -> bp.BPTrack | None:
    if not t.duration_s:
        return None
    for mix in ("Extended Mix", "Original Mix"):
        hit = bp.match(cands, t.artist, t.title, mix)
        if hit and hit.length_s and abs(hit.length_s - t.duration_s) <= 10:
            return hit
    return None
