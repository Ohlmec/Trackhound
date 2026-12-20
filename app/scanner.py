"""The weekly scan: watchlist -> MixesDB -> new sets with tracklists -> SQLite.

1001Tracklists pages come in separately, through the Send to Trackhound button."""
from __future__ import annotations

import logging
import re
import sqlite3
import unicodedata
import threading
from datetime import date, timedelta
from typing import Callable

from .config import Settings
from .db import DB
from . import discovery, mixesdb
from .mixesdb import MixesDBClient, Page

log = logging.getLogger(__name__)

_lock = threading.Lock()


def slug_from_input(kind: str, text: str) -> str:
    """Accept a pasted 1001Tracklists URL or a plain name and return a slug."""
    text = text.strip()
    m = re.search(r"1001tracklists\.com/(?:artist|dj|genre)/([^/?#]+)", text)
    if m:
        return m.group(1)
    # 1001Tracklists slugs look like "anyma", "noir-&-haze", "melodic-house-techno".
    slug = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[\s/]+", "-", slug)
    slug = re.sub(r"[^a-z0-9&'-]+", "", slug)
    return re.sub(r"-{2,}", "-", slug).strip("-")


def is_running() -> bool:
    return _lock.locked()


def _scan_mixesdb(db: DB, client: MixesDBClient, settings: Settings) -> int:
    """MixesDB scan over the watchlist entries that have a MixesDB category."""
    cutoff = date.today() - timedelta(days=settings.mixesdb_lookback_days)
    wanted: dict[str, tuple[Page, sqlite3.Row]] = {}
    for w in db.watchlist(enabled_only=True):
        if not w["mixesdb"]:
            continue
        pages = mixesdb.recent_pages_for(client, w["mixesdb"])
        recent = [p for p in pages if p.set_date and p.set_date >= cutoff]
        if w["kind"] == "genre":
            recent = recent[: (w["cap"] or settings.genre_cap)]
        db.mark_checked(w["id"], len(pages))
        for p in recent:
            if not db.has_set(f"mixesdb:{p.page_id}") and p.title not in wanted:
                wanted[p.title] = (p, w)

    # Recheck pages even after they fall off the category's latest results.
    active = {f"{w['kind']}:{w['name']}": w for w in db.watchlist(enabled_only=True) if w["mixesdb"]}
    for item in discovery.pending(db, "mixesdb:"):
        w = active.get(item["via"].removesuffix(" (MixesDB)"))
        day = date.fromisoformat(item["source_date"])
        if w and day >= cutoff:
            title = f"{day} - {item['title']}"
            wanted.setdefault(title, (Page(int(item["source_id"].split(":")[1]), title, day), w))
    new_sets = 0
    texts = client.wikitext(list(wanted)) if wanted else {}
    for title, (page, w) in wanted.items():
        text = texts.get(title, "")
        tracks = mixesdb.parse_tracklist(text)
        hint = mixesdb.split_categories(w["mixesdb"])[0] if w["kind"] == "genre" else None
        new_sets += discovery.record(db, mixesdb.summary_for(page, text, hint), tracks,
                                     f"{w['kind']}:{w['name']} (MixesDB)")
    return new_sets


def run_scan(
    db: DB,
    settings: Settings,
    mixesdb_factory: Callable[[], MixesDBClient] | None = None,
) -> dict:
    """Run one scan over all sources. Returns a summary dict. Safe to call from a thread."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "new_sets": 0, "message": "A scan is already running."}
    run_id = db.start_run()
    new_sets = 0
    status = "ok"
    notes: list[str] = []
    try:
        client = (mixesdb_factory or (lambda: MixesDBClient(settings.mixesdb_delay_seconds)))()
        try:
            new_sets += _scan_mixesdb(db, client, settings)
        except Exception as e:
            status = "error" if status == "ok" else status
            notes.append(f"MixesDB failed: {type(e).__name__}: {e}")
            log.exception("MixesDB scan failed")
    except Exception as e:  # keep the app alive, record what happened
        status = "error"
        notes.append(f"{type(e).__name__}: {e}")
        log.exception("Scan failed")
    finally:
        message = " ".join(notes)
        db.finish_run(run_id, status, new_sets, message)
        _lock.release()
    return {"status": status, "new_sets": new_sets, "message": message}
