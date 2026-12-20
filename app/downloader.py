"""Works through pending downloads: search slskd, pick the best file, enqueue it."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from . import slskd as sk
from .db import DB

log = logging.getLogger("downloader")
_lock = threading.Lock()


def is_running() -> bool:
    return _lock.locked()


def find_and_queue(client: sk.Slskd, row, sleep: Callable[[float], None] = time.sleep,
                   ref_length: int | None = None) -> dict:
    """Search for one track and enqueue the best file. Returns fields for db.update_download.

    ref_length is the official length (from Beatport) when known; it rejects edits."""
    skip = {u for u in (row["skip_users"] or "").split(",") if u}
    queries = [sk.query_for(row["artist"], row["title"], row["mix"])]
    plain = sk.query_for(row["artist"], row["title"], row["mix"], with_mix=False)
    if plain != queries[0]:
        queries.append(plain)
    for q in queries:
        responses = client.search(q, sleep=sleep)
        best = sk.choose(responses, row["artist"], row["title"], row["mix"], skip_users=skip,
                         ref_length=ref_length)
        if best:
            client.enqueue(best.username, best.filename, best.size)
            return {"state": "queued", "username": best.username, "filename": best.filename,
                    "fmt": best.fmt, "size": best.size, "percent": 0,
                    "message": f"Found with \"{q}\""}
    return {"state": "not_found", "message": f"No FLAC or MP3 320 match for \"{queries[0]}\""}


def run(db: DB, client: sk.Slskd, gap: int = 3, sleep: Callable[[float], None] = time.sleep,
        length_for: Callable[[object], int | None] | None = None) -> int:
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
                fields = find_and_queue(client, row, sleep=sleep, ref_length=ref)
            except sk.SoulseekError as e:
                log.warning("slskd error on %s - %s: %s", row["artist"], row["title"], e)
                db.update_download(row["id"], state="error", message=str(e)[:300])
                continue
            if fields["state"] == "not_found" and row["quality_retry"] == 1:
                # Re-search for a suspect file found nothing better: keep what's filed.
                fields = {"state": "done", "quality_retry": 2,
                          "message": f"Suspect ({row['cutoff_khz']} kHz). No better copy found, kept it."}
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
