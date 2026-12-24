"""Works through pending downloads: search slskd, pick the best file, enqueue it."""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter
from typing import Callable

from . import quality
from . import slskd as sk
from .db import DB

log = logging.getLogger("downloader")
_lock = threading.Lock()


def is_running() -> bool:
    return _lock.locked()


def find_and_queue(client: sk.Slskd, row, sleep: Callable[[float], None] = time.sleep,
                   ref_length: int | None = None, versions: str = "ask",
                   lossy: bool = False) -> dict:
    """Search for one track and enqueue the best file. Returns fields for db.update_download.

    ref_length is the official length (from Beatport) when known; it rejects edits.
    versions says what to do when only another version (single, radio edit) turns up:
    'any' takes it, 'ask' holds it for your OK (state 'review'), 'strict' skips it.
    lossy=True settles for anything 192 kbps and up once no search turned up a
    FLAC or MP3 320."""
    skip = {u for u in (row["skip_users"] or "").split(",") if u}
    artist, title, mix = row["artist"], row["title"], row["mix"]
    queries = list(dict.fromkeys([sk.query_for(artist, title, mix),
                                  sk.query_for(artist, title, mix, with_mix=False)]))
    why: Counter = Counter()
    seen: list[tuple[str, list[dict]]] = []

    def attempt(q: str) -> sk.Candidate | None:
        responses = client.search(q, sleep=sleep)
        seen.append((q, responses))
        return sk.choose(responses, artist, title, mix, skip_users=skip, ref_length=ref_length)

    for q in queries:
        best = attempt(q)
        if best:
            return enqueue(client, best, f"Found with \"{q}\"")
    # Then the title alone. Short titles only when the artist searches got nothing back
    # at all: the Soulseek server drops searches for some artist names (Swedish House Mafia).
    tq = sk.title_query(title, short_ok=not any(r for _, r in seen))
    if tq and tq not in queries:
        queries.append(tq)
        best = attempt(tq)
        if best:
            return enqueue(client, best, f"Found with \"{tq}\"")
    # No FLAC or 320 from any search. Judge everything seen once more, now with
    # 192 kbps and up (when allowed), and note why files were turned down.
    best = sk.choose([r for _, rs in seen for r in rs], artist, title, mix, skip_users=skip,
                     ref_length=ref_length, why=why, lossy=lossy)
    if best:
        return enqueue(client, best, f"No FLAC or MP3 320, took {best.fmt}")
    # Nothing matched exactly. Look for another version of the same track (the single
    # or radio edit when Beatport's ref is the extended mix). Remixes and wrong parts
    # are still refused. Reuses the results already fetched.
    for q, responses in (seen if versions != "strict" else []):
        best = sk.choose(responses, artist, title, mix, skip_users=skip, ref_length=ref_length,
                         strict=False, lossy=lossy)
        if not best:
            continue
        note = other_version_note(best.length, ref_length)
        if versions == "any":
            return enqueue(client, best, f"Found with \"{q}\" ({note})")
        offer = {"source": "soulseek", "username": best.username, "filename": best.filename,
                 "size": best.size, "fmt": best.fmt, "length": best.length, "ref": ref_length}
        return {"state": "review", "offer": json.dumps(offer),
                "message": f"Only another version on Soulseek ({note}). Needs your OK."}
    wanted = f"FLAC, MP3 320 or {sk.MIN_KBPS}k+" if lossy else "FLAC or MP3 320"
    return {"state": "not_found",
            "message": f"No {wanted} match for \"{queries[0]}\" ({sk.explain(why)})"}


def enqueue(client: sk.Slskd, best: sk.Candidate, message: str) -> dict:
    client.enqueue(best.username, best.filename, best.size)
    return {"state": "queued", "username": best.username, "filename": best.filename,
            "fmt": best.fmt, "size": best.size, "percent": 0, "offer": None, "message": message}


def other_version_note(length: int | None, ref_length: int | None) -> str:
    note = f"other version, {sk.mmss(length)}" if length else "other version"
    return note + (f" vs Beatport {sk.mmss(ref_length)}" if ref_length else "")


def run(db: DB, client: sk.Slskd, gap: int = 3, sleep: Callable[[float], None] = time.sleep,
        length_for: Callable[[object], int | None] | None = None, versions: str = "ask",
        lossy: bool = False) -> int:
    """Process every pending row once. Returns how many were queued.

    length_for(row) can look up the official length (e.g. on Beatport) for rows
    that don't have one cached yet."""
    if not _lock.acquire(blocking=False):
        return 0
    queued = 0
    try:
        for row in db.downloads("pending"):
            db.update_download(row["id"], state="searching")
            try:
                bp = db.beatport_match(row["track_key"])
                ref = bp["length_s"] if bp else (length_for(row) if length_for else None)
                # A second look for a suspect FLAC or 320 is after a real one, not something lower.
                upgrade_only = row["quality_retry"] == 1 and not quality.is_lossy_label(row["fmt"])
                fields = find_and_queue(client, row, sleep=sleep, ref_length=ref,
                                        versions=sk.versions_for(row, versions),
                                        lossy=lossy and not upgrade_only)
            except sk.SoulseekError as e:
                log.warning("slskd error on %s - %s: %s", row["artist"], row["title"], e)
                db.update_download(row["id"], state="error", message=str(e)[:300])
                continue
            if fields["state"] in ("not_found", "review") and row["quality_retry"] == 1:
                # Re-search for a suspect file found nothing better: keep what's filed.
                fields = {"state": "done", "quality_retry": 2,
                          "offer": None, "message": f"Suspect ({row['cutoff_khz']} kHz). No better copy found, kept it."}
            db.update_download(row["id"], **fields)
            queued += fields["state"] == "queued"
            sleep(gap)
    finally:
        _lock.release()
    return queued


def refresh(db: DB, client: sk.Slskd) -> None:
    """Pull transfer states from slskd. Failed transfers go back to pending, skipping that user."""
    transfers = client.downloads()
    for row in db.downloads("queued"):
        t = transfers.get((row["username"], row["filename"]))
        if not t:
            continue
        outcome = sk.transfer_outcome(t.get("state"))
        if outcome == "done":
            db.update_download(row["id"], state="done", percent=100, message=t.get("state"))
        elif outcome == "failed":
            skip = ",".join(filter(None, [row["skip_users"], row["username"]]))
            db.update_download(row["id"], state="pending", skip_users=skip,
                               message=f"{row['username']}: {t.get('state')}, trying another user")
        else:
            db.update_download(row["id"], percent=t.get("percentComplete") or 0, message=t.get("state"))
