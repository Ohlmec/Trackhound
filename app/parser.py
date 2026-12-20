"""Parse 1001Tracklists HTML into plain data.

Selectors were checked against live pages on 2026-12-20. If the site changes
its markup, this is the only file that should need fixing; the fixtures in
tests/fixtures show what the markup looked like when this was written.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.1001tracklists.com"

CHALLENGE_MARKERS = (
    # Cloudflare interstitial / Turnstile
    "just a moment",
    "please wait, you will be forwarded",
    "challenges.cloudflare.com",
    "cf-turnstile",
    "verify you are human",
    # 1001Tracklists' own image captcha (served with HTTP 401, has a cSalt field)
    'name="csalt"',
    "name='csalt'",
)

# HTTP statuses that mean "you're blocked", not "page missing".
BLOCKED_STATUSES = {401, 403, 429}

_CAPTCHA_FORM_RE = re.compile(r"<form\b(?:(?!</form>).)*captcha(?:(?!</form>).)*</form>", re.I | re.S)


@dataclass
class SetSummary:
    """One row from a DJ or genre listing page."""

    tl_id: str
    url: str
    title: str
    set_date: date | None
    genres: list[str] = field(default_factory=list)
    tracks_ided: int | None = None
    tracks_total: int | None = None
    play_time: str | None = None


@dataclass
class Track:
    position: int
    artist: str
    title: str
    mix: str | None
    label: str | None
    is_id: bool
    cue: str | None = None
    track_url: str | None = None
    genre: str | None = None
    duration_s: int | None = None

    @property
    def display(self) -> str:
        name = f"{self.artist} - {self.title}"
        if self.mix:
            name += f" ({self.mix})"
        return name


@dataclass
class SetDetail:
    title: str
    tracks: list[Track]


class ChallengeError(RuntimeError):
    """The site served an anti-bot page or captcha instead of content."""


def is_challenge(html: str) -> bool:
    lower = html.lower()
    if any(marker in lower[:20000] for marker in CHALLENGE_MARKERS):
        return True
    if "csalt" in lower:
        return True
    return bool(_CAPTCHA_FORM_RE.search(html))


def _soup(html: str) -> BeautifulSoup:
    if is_challenge(html):
        raise ChallengeError("1001Tracklists showed a captcha or challenge page")
    return BeautifulSoup(html, "lxml")


def _text(el: Tag | None) -> str:
    if el is None:
        return ""
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip()


def _field(item: Tag, title: str) -> Tag | None:
    return item.find("div", attrs={"title": title})


def parse_set_list(html: str) -> list[SetSummary]:
    """Parse a DJ page (/artist/<slug>/tracklists.html) or genre page."""
    soup = _soup(html)
    out: list[SetSummary] = []
    for item in soup.select("div.bItm[data-id]"):
        link = item.select_one(".bTitle a[href*='/tracklist/']")
        if link is None:
            continue
        date_text = _text(_field(item, "tracklist date"))
        try:
            set_date = date.fromisoformat(date_text)
        except ValueError:
            set_date = None

        genres_text = _text(_field(item, "musicstyle(s)"))
        genres = [g.strip() for g in genres_text.split(",") if g.strip()]

        ided = total = None
        counts = _text(_field(item, "IDed tracks / total tracks"))
        m = re.match(r"(all|\d+)\s*/\s*(\d+)", counts.replace(" ", ""))
        if m:
            total = int(m.group(2))
            ided = total if m.group(1) == "all" else int(m.group(1))

        play_time = _text(_field(item, "play time")) or None

        out.append(
            SetSummary(
                tl_id=item["data-id"],
                url=urljoin(BASE_URL, link["href"]),
                title=_text(link),
                set_date=set_date,
                genres=genres,
                tracks_ided=ided,
                tracks_total=total,
                play_time=play_time,
            )
        )
    return out


_MIX_RE = re.compile(r"^(?P<title>.*?)\s*\((?P<mix>[^()]*(?:Remix|Mix|Edit|Rework|Dub|Bootleg|Version|Flip|VIP)[^()]*)\)\s*$", re.I)
_DURATION_RE = re.compile(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?")


def split_title(full_title: str) -> tuple[str, str | None]:
    """'Around (Seth Hills Remix)' -> ('Around', 'Seth Hills Remix')."""
    m = _MIX_RE.match(full_title.strip())
    if m:
        return m.group("title").strip(), m.group("mix").strip()
    return full_title.strip(), None


def _meta(scope: Tag, prop: str) -> str | None:
    tag = scope.find("meta", attrs={"itemprop": prop})
    if tag and tag.get("content"):
        return tag["content"].strip()
    return None


def _duration(value: str | None) -> int | None:
    if not value:
        return None
    m = _DURATION_RE.fullmatch(value)
    if not m:
        return None
    h, mi, s = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + s


def parse_tracklist(html: str) -> SetDetail:
    """Parse a single tracklist page (/tracklist/<id>/<slug>.html)."""
    soup = _soup(html)
    h1 = soup.select_one("h1#pageTitle")
    title = _text(h1) or (_text(soup.title) if soup.title else "")

    tracks: list[Track] = []
    for pos, row in enumerate(soup.select("div.tlpItem"), start=1):
        scope = row.find(attrs={"itemprop": "tracks"}) or row
        name = _meta(scope, "name")
        artist = _meta(scope, "byArtist")

        if not name:
            name = _text(row.select_one(".trackValue"))
        if artist and name.startswith(artist + " - "):
            full_title = name[len(artist) + 3 :]
        elif " - " in name:
            artist, full_title = name.split(" - ", 1)
        else:
            artist, full_title = artist or name, ""

        title_part, mix = split_title(full_title)
        is_id = row.get("data-isid") == "true" or title_part.upper() == "ID" or artist.upper() == "ID"

        label_el = row.select_one(".trackLabel")
        label = _text(label_el) or None

        cue_el = row.select_one(".cue")
        cue = _text(cue_el) or None

        url = _meta(scope, "url")
        tracks.append(
            Track(
                position=pos,
                artist=artist.strip(),
                title=title_part,
                mix=mix,
                label=label,
                is_id=is_id,
                cue=cue,
                track_url=urljoin(BASE_URL, url) if url else None,
                genre=_meta(scope, "genre"),
                duration_s=_duration(_meta(scope, "duration")),
            )
        )
    return SetDetail(title=title, tracks=tracks)
