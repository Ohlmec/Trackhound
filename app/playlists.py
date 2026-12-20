"""Build a Beatport playlist (throwaway account) from picked tracks."""
from __future__ import annotations

import logging
import threading

from . import beatport as bp
from .db import DB

log = logging.getLogger("playlists")
_lock = threading.Lock()


def is_running() -> bool:
    return _lock.locked()


def length_for(db: DB, client: bp.Beatport, row) -> int | None:
    """Look a download row up on Beatport (cached). Never raises: a failure just means no length."""
    key = db.track_key(row["artist"], row["title"], row["mix"])
    try:
        hit = bp.match(client.search_tracks(bp.query_for(row["artist"], row["title"], row["mix"])),
                       row["artist"], row["title"], row["mix"])
    except bp.BeatportError as e:
        log.info("Beatport length lookup failed: %s", e)
        return None
    db.save_beatport_match(key, hit)
    return hit.length_s if hit else None


def match_rows(db: DB, client: bp.Beatport, rows) -> tuple[list[int], int]:
    """Match every non-ID track (cached), return (beatport ids in order, missing count)."""
    ids: list[int] = []
    missing = 0
    seen: set[str] = set()
    for r in rows:
        if r["is_id"]:
            continue
        key = db.track_key(r["artist"], r["title"], r["mix"])
        if key in seen:
            continue
        seen.add(key)
        cached = db.beatport_match(key)
        if cached and cached["bp_id"]:
            ids.append(cached["bp_id"])
            continue
        hit = bp.match(client.search_tracks(bp.query_for(r["artist"], r["title"], r["mix"])),
                       r["artist"], r["title"], r["mix"])
        db.save_beatport_match(key, hit)
        if hit:
            ids.append(hit.id)
        else:
            missing += 1
    return list(dict.fromkeys(ids)), missing


def match_only(db: DB, client: bp.Beatport, rows) -> tuple[int, int] | None:
    """Look tracks up on Beatport without making a playlist. Returns (found, missing)."""
    if not _lock.acquire(blocking=False):
        return None
    try:
        ids, missing = match_rows(db, client, rows)
        return len(ids), missing
    except bp.BeatportError as e:
        log.warning("Beatport matching failed: %s", e)
        return None
    finally:
        _lock.release()


def links(db: DB, rows) -> list[dict]:
    """Matched tracks in set order, deduped: what to add to a playlist on the MAIN account."""
    matches = db.beatport_matches()
    out, seen = [], set()
    for r in rows:
        if r["is_id"]:
            continue
        m = matches.get(db.track_key(r["artist"], r["title"], r["mix"]))
        if not m or not m["bp_id"] or m["bp_id"] in seen:
            continue
        seen.add(m["bp_id"])
        out.append({"url": bp.track_url(m["bp_id"], m["slug"]), "artist": r["artist"], "title": r["title"],
                    "mix": m["mix"], "set_title": r["set_title"]})
    return out


def build(db: DB, client: bp.Beatport, rows, name: str) -> int | None:
    """Create the playlist and fill it. Returns the run id, or None if one is already running."""
    if not _lock.acquire(blocking=False):
        return None
    run = db.add_playlist_run(name)
    try:
        ids, missing = match_rows(db, client, rows)
        if not ids:
            db.finish_playlist_run(run, "empty", missing=missing, message="No tracks matched on Beatport.")
            return run
        playlist_id = client.create_playlist(name)
        client.add_tracks(playlist_id, ids)
        db.finish_playlist_run(run, "done", playlist_id, len(ids), missing)
    except bp.BeatportError as e:
        log.warning("Beatport playlist failed: %s", e)
        db.finish_playlist_run(run, "error", message=str(e)[:300])
    finally:
        _lock.release()
    return run
