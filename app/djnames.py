"""Work out who played a set, for the DJ column."""
from __future__ import annotations

import re

from .slskd import norm

_SPLITS = (" @ ", " - ", " – ", " — ", " live at ", " at ")


def split_title(title: str) -> tuple[str, str]:
    """'Anyma @ Afterlife, Tulum' -> ('Anyma', 'Afterlife, Tulum').
    'L3ni - Glitterbox Radio Show 493' -> ('L3ni', 'Glitterbox Radio Show 493'). No match -> ('', title)."""
    t = title or ""
    best = None
    for sep in _SPLITS:
        i = t.lower().find(sep)
        if i > 0 and (best is None or i < best[0]):
            best = (i, sep)
    if not best:
        return "", t
    i, sep = best
    return t[:i].strip(), t[i + len(sep):].strip()


def _found_dj(found_via: str | None) -> str:
    m = re.match(r"dj:(.+?)(?: \(MixesDB\))?$", found_via or "")
    return m.group(1).strip() if m else ""


def dj_for(title: str, found_via: str | None) -> tuple[str, str]:
    """(dj, rest of title). The title's artist part wins when it includes the watchlist DJ
    (so b2b sets keep both names); otherwise the watchlist DJ wins."""
    artist, rest = split_title(title)
    watched = _found_dj(found_via)
    if watched and (not artist or norm(watched) not in norm(artist)):
        # Title didn't name them up front: keep the full title, show the watchlist DJ.
        return watched, title
    return artist, rest if artist else title
