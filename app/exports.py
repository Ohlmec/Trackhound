"""Turn picked sets into files: a full CSV, a Soulseek-ready CSV, and Beatport search links.

Beatport links are plain search URLs. Nothing here logs in to Beatport.
"""
from __future__ import annotations

import csv
import io
from urllib.parse import quote_plus


def search_query(row) -> str:
    q = f"{row['artist']} {row['title']}"
    if row["mix"]:
        q += f" {row['mix']}"
    return q


def beatport_search_url(row) -> str:
    return f"https://www.beatport.com/search?q={quote_plus(search_query(row))}"


def _usable(rows, include_ids: bool):
    seen = set()
    for r in rows:
        if r["is_id"] and not include_ids:
            continue
        key = (r["artist"].lower(), r["title"].lower(), (r["mix"] or "").lower())
        if key in seen:
            continue
        seen.add(key)
        yield r


def full_csv(rows, include_ids: bool = False) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Set", "Position", "Artist", "Title", "Mix", "Label", "Cue", "Beatport search", "1001Tracklists"])
    for r in _usable(rows, include_ids):
        w.writerow([r["set_title"], r["position"], r["artist"], r["title"], r["mix"] or "",
                    r["label"] or "", r["cue"] or "", beatport_search_url(r), r["track_url"] or ""])
    return buf.getvalue()


def soulseek_csv(rows) -> str:
    """Artist,Title,Album,Length columns, the format sldl/Sockseek auto-detects.

    Title carries the mix name because DJ tracks are mostly told apart by it.
    Length is left blank: 1001Tracklists durations are often wrong.
    """
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Artist", "Title", "Album", "Length"])
    for r in _usable(rows, include_ids=False):
        title = r["title"] + (f" ({r['mix']})" if r["mix"] else "")
        w.writerow([r["artist"], title, "", ""])
    return buf.getvalue()


def text_list(rows) -> str:
    lines = []
    current = None
    for r in _usable(rows, include_ids=True):
        if r["set_title"] != current:
            current = r["set_title"]
            lines.append(f"\n# {current}")
        name = f"{r['artist']} - {r['title']}" + (f" ({r['mix']})" if r["mix"] else "")
        lines.append(f"{r['position']:02d}. {name}" + (f" [{r['label']}]" if r["label"] else ""))
    return "\n".join(lines).strip() + "\n"
