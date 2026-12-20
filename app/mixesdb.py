"""MixesDB source, through its public MediaWiki API.

MixesDB robots.txt allows the API with a crawl-delay of 4 seconds. Each watch
entry costs one category request, plus one request per 50 new pages for the
tracklists, so a weekly run is a few dozen calls.

Pages are titled "YYYY-MM-DD - Artist - Show" and tracklists are wikitext
lines like "# [12:30] Artist - Title (Mix) [Label]".
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date

from .parser import SetSummary, Track, split_title

log = logging.getLogger(__name__)

API_URL = "https://www.mixesdb.com/w/api.php"
PAGE_URL = "https://www.mixesdb.com/w/"
USER_AGENT = "Trackhound/1.0 (personal weekly digest; https://github.com/Ohlmec/Trackhound)"

# MixesDB genre categories, used to tag sets found through a DJ entry.
KNOWN_GENRES = {
    "Afro House", "Ambient", "Breaks", "Deep House", "Disco", "Downtempo", "Drum & Bass",
    "Dub", "Dubstep", "Electro", "Electronica", "Funk", "Garage", "Hard Techno", "House",
    "Indie Dance", "Minimal", "Progressive", "Progressive House", "Tech House", "Techno",
    "Trance",
}

# 1001Tracklists genre slug -> MixesDB category. None: MixesDB has no match.
GENRE_MAP = {
    "melodic-house-techno": None,
    "progressive-house": "Progressive House",
    "nu-disco-disco": "Disco",
    "funky-groove-house": "House",
    "deep-house": "Deep House",
    "tech-house": "Tech House",
    "techno": "Techno",
    "trance": "Trance",
    "house": "House",
    "afro-house": "Afro House",
    "indie-dance": "Indie Dance",
    "minimal-deeptech": "Minimal",
    "drum-n-bass": "Drum & Bass",
    "breaks": "Breaks",
}

_TITLE_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s+-\s+")
_LINE = re.compile(r"^#\s*(?:\[(?P<cue>[^\]]*)\])?\s*(?P<body>.*)$")
_LABEL = re.compile(r"\s*\[(?P<label>[^\[\]]+)\]\s*$")
_CATEGORY = re.compile(r"\[\[Category:([^\]|]+)")


@dataclass
class Page:
    page_id: int
    title: str
    set_date: date | None

    @property
    def url(self) -> str:
        return PAGE_URL + urllib.parse.quote(self.title.replace(" ", "_"))


def page_date(title: str) -> date | None:
    m = _TITLE_DATE.match(title)
    if not m:
        return None
    try:
        return date.fromisoformat(m.group(1))
    except ValueError:
        return None


def set_title(title: str) -> str:
    """'2026-12-16 - L3ni - Glitterbox Radio Show 493' -> 'L3ni - Glitterbox Radio Show 493'."""
    return _TITLE_DATE.sub("", title, count=1)


def categories(wikitext: str) -> list[str]:
    return [c.strip() for c in _CATEGORY.findall(wikitext)]


def parse_tracklist(wikitext: str) -> list[Track]:
    """Pull tracks out of a page's wikitext. Unknown tracks ("?") are kept as IDs."""
    start = wikitext.find("== Tracklist ==")
    if start < 0:
        return []
    tracks: list[Track] = []
    for raw in wikitext[start:].splitlines()[1:]:
        raw = raw.strip()
        if re.match(r"^==[^=]", raw) or raw.startswith("[[Category:"):
            break  # next top-level section or the category footer ("=== CD2 ===" is fine)
        if not raw.startswith("#"):
            continue
        m = _LINE.match(raw)
        if not m:
            continue
        cue = (m.group("cue") or "").strip() or None
        body = m.group("body").replace("''", "").strip()
        body = re.sub(r"^\+\s*", "", body)            # "+ Acapella" overlays
        body = re.sub(r"\s*=\s*\d+:\d+\s*$", "", body)  # stray "= 3:12"
        label = None
        lm = _LABEL.search(body)
        if lm:
            label = lm.group("label").strip()
            body = body[: lm.start()].strip()
        if body in ("", "?", "??", "???") or " - " not in body:
            tracks.append(Track(len(tracks) + 1, "ID", "ID", None, None, True, cue))
            continue
        artist, full = body.split(" - ", 1)
        title, mix = split_title(full)
        is_id = title.upper() in ("ID", "?") or artist.upper() in ("ID", "?")
        tracks.append(Track(len(tracks) + 1, artist.strip(), title, mix, label, is_id, cue))
    return tracks


class MixesDBClient:
    def __init__(self, delay_seconds: float = 5.0, opener=None):
        self.delay = delay_seconds
        self._last = 0.0
        self._open = opener or self._urlopen

    @staticmethod
    def _urlopen(url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode("utf-8")

    def _get(self, **params) -> dict:
        wait = self._last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        params["format"] = "json"
        url = API_URL + "?" + urllib.parse.urlencode(params)
        log.info("MixesDB %s", params.get("cmtitle") or params.get("list") or "pages")
        try:
            return json.loads(self._open(url))
        finally:
            self._last = time.monotonic()

    def recent_pages(self, category: str, limit: int = 25) -> list[Page]:
        """Newest pages added to a category (a DJ or a genre)."""
        data = self._get(action="query", list="categorymembers", cmtitle=f"Category:{category}",
                         cmsort="timestamp", cmdir="desc", cmlimit=limit, cmnamespace=0, cmprop="ids|title")
        members = data.get("query", {}).get("categorymembers", [])
        return [Page(m["pageid"], m["title"], page_date(m["title"])) for m in members]

    def wikitext(self, titles: list[str]) -> dict[str, str]:
        """Wikitext for up to 50 titles per request."""
        out: dict[str, str] = {}
        for i in range(0, len(titles), 50):
            chunk = titles[i : i + 50]
            data = self._get(action="query", prop="revisions", rvprop="content", rvslots="main",
                             titles="|".join(chunk))
            for p in data.get("query", {}).get("pages", {}).values():
                revs = p.get("revisions") or []
                if revs:
                    out[p["title"]] = revs[0].get("slots", {}).get("main", {}).get("*", "")
        return out


def split_categories(value: str | None) -> list[str]:
    """'Dimitri Vegas, Like Mike' -> ['Dimitri Vegas', 'Like Mike']."""
    return [c.strip() for c in (value or "").split(",") if c.strip()]


def strip_accents(text: str) -> str:
    """'Hernán Cattáneo' -> 'Hernan Cattaneo'. MixesDB usually files names without accents."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def recent_pages_for(client: "MixesDBClient", value: str | None) -> list[Page]:
    """Newest pages across every category in a watch entry, deduped, accent-stripped retry when empty."""
    seen: dict[int, Page] = {}
    for cat in split_categories(value):
        pages = client.recent_pages(cat)
        plain = strip_accents(cat)
        if not pages and plain != cat:
            pages = client.recent_pages(plain)
        for p in pages:
            seen.setdefault(p.page_id, p)
    return sorted(seen.values(), key=lambda p: (p.set_date or date.min), reverse=True)


def summary_for(page: Page, wikitext: str, genre_hint: str | None) -> SetSummary:
    genres = [c for c in categories(wikitext) if c in KNOWN_GENRES]
    if genre_hint and genre_hint not in genres:
        genres.insert(0, genre_hint)
    tracks = parse_tracklist(wikitext)
    known = sum(1 for t in tracks if not t.is_id)
    return SetSummary(
        tl_id=f"mixesdb:{page.page_id}",
        url=page.url,
        title=set_title(page.title),
        set_date=page.set_date,
        genres=genres,
        tracks_ided=known if tracks else None,
        tracks_total=len(tracks) or None,
    )
