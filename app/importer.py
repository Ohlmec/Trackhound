"""Import a 1001Tracklists page that the user's own browser sent us.

The "Send to Trackhound" bookmarklet posts the HTML of the page you're looking at.
That keeps 1001Tracklists traffic to normal human browsing.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from urllib.parse import urlparse

from .db import DB
from .parser import SetSummary, parse_set_list, parse_tracklist

ALLOWED_HOSTS = {"www.1001tracklists.com", "1001tracklists.com"}
_TL_ID = re.compile(r"^/tracklist/([^/]+)/")
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})\s*$")
_DESC_GENRE = re.compile(r"with \d+ (.+?) tracks", re.I)


class ImportError_(ValueError):
    pass


def import_page(db: DB, url: str, html: str, lookback_days: int = 30) -> dict:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ImportError_("Only 1001Tracklists pages can be sent.")
    path = parsed.path

    m = _TL_ID.match(path)
    if m:
        detail = parse_tracklist(html)
        if not detail.tracks:
            raise ImportError_("No tracks found on that page.")
        title = detail.title
        dm = _DATE.search(title)
        set_date = date.fromisoformat(dm.group(1)) if dm else None
        if dm:
            title = title[: dm.start()].strip()
        gm = _DESC_GENRE.search(html)
        genres = [gm.group(1)] if gm else []
        tl_id = m.group(1)
        clean_url = f"https://www.1001tracklists.com{path}"
        set_id = db.add_set(SetSummary(tl_id, clean_url, title, set_date, genres,
                                       sum(1 for t in detail.tracks if not t.is_id), len(detail.tracks)),
                            found_via="sent from browser")
        db.save_tracks(set_id, detail.tracks)
        return {"kind": "tracklist", "title": title, "tracks": len(detail.tracks), "set_id": set_id}

    if path.startswith(("/artist/", "/dj/", "/genre/")):
        sets = parse_set_list(html)
        cutoff = date.today() - timedelta(days=lookback_days)
        added = 0
        for s in sets:
            if s.set_date and s.set_date < cutoff:
                continue
            if not db.has_set(s.tl_id):
                db.add_set(s, found_via="sent from browser")
                added += 1
        return {"kind": "list", "listed": len(sets), "added": added}

    raise ImportError_("Send a DJ page, a genre page, or a tracklist page.")
