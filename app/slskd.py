"""Soulseek via slskd, with the listen port kept in sync with gluetun's forwarded port.

slskd runs inside gluetun's network stack (your VPN). This app stays on the home
connection and talks to both over the compose network at http://gluetun:5030 / :8000.

API references (Dec 2026):
- slskd: POST /api/v0/searches, GET /api/v0/searches/{id}[/responses],
  POST /api/v0/transfers/downloads/{user}, GET /api/v0/transfers/downloads/,
  PATCH /api/v0/options {"soulseek": {"listenPort": N}} (run-time, lost on restart).
- gluetun control server: GET /v1/portforward -> {"port": N}, X-API-Key auth.
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
import urllib.parse
import urllib.request
import uuid
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger("slskd")

Opener = Callable[[urllib.request.Request, float], bytes]


def _default_opener(req: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed internal URLs)
        return r.read()


class SoulseekError(RuntimeError):
    pass


class _Http:
    def __init__(self, base: str, api_key: str, opener: Opener | None = None, timeout: float = 15):
        self.base = base.rstrip("/")
        self.api_key = api_key
        self.opener = opener or _default_opener
        self.timeout = timeout

    def call(self, method: str, path: str, body=None, params: dict | None = None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("X-API-Key", self.api_key)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            raw = self.opener(req, self.timeout)
        except Exception as e:  # network errors, HTTP errors
            raise SoulseekError(f"{method} {path} failed: {e}") from e
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None


class Gluetun(_Http):
    def forwarded_port(self) -> int | None:
        data = self.call("GET", "/v1/portforward") or {}
        port = data.get("port")
        return int(port) if port else None


class Slskd(_Http):
    API = "/api/v0"

    def search(self, text: str, timeout_ms: int = 15000, wait_s: float = 30,
               sleep: Callable[[float], None] = time.sleep) -> list[dict]:
        sid = str(uuid.uuid4())
        self.call("POST", f"{self.API}/searches", {
            "id": sid, "searchText": text, "searchTimeout": timeout_ms,
            "filterResponses": True, "responseLimit": 100, "fileLimit": 10000,
        })
        deadline = time.monotonic() + wait_s
        while True:
            state = self.call("GET", f"{self.API}/searches/{sid}") or {}
            if state.get("isComplete") or time.monotonic() > deadline:
                break
            sleep(1.5)
        responses = self.call("GET", f"{self.API}/searches/{sid}/responses") or []
        try:
            self.call("DELETE", f"{self.API}/searches/{sid}")
        except SoulseekError:
            pass
        return responses

    def enqueue(self, username: str, filename: str, size: int) -> None:
        self.call("POST", f"{self.API}/transfers/downloads/{urllib.parse.quote(username, safe='')}",
                  [{"filename": filename, "size": size}])

    def downloads(self) -> dict[tuple[str, str], dict]:
        """(username, filename) -> transfer file dict with state/percentComplete."""
        out: dict[tuple[str, str], dict] = {}
        for user in self.call("GET", f"{self.API}/transfers/downloads/") or []:
            for d in user.get("directories", []) or []:
                for f in d.get("files", []) or []:
                    out[(f.get("username") or user.get("username"), f.get("filename"))] = f
        return out

    def listen_port(self) -> int | None:
        opts = self.call("GET", f"{self.API}/options") or {}
        return (opts.get("soulseek") or {}).get("listenPort")

    def set_listen_port(self, port: int) -> None:
        self.call("PATCH", f"{self.API}/options", {"soulseek": {"listenPort": port}})


def sync_port(gluetun: Gluetun, slskd: Slskd) -> str:
    """Point slskd's listen port at the VPN's forwarded port. Safe to run often."""
    port = gluetun.forwarded_port()
    if not port:
        return "no forwarded port yet"
    try:
        current = slskd.listen_port()
    except SoulseekError:
        current = None
    if current == port:
        return f"port {port} already set"
    slskd.set_listen_port(port)
    return f"listen port set to {port}"


# --- matching ---------------------------------------------------------------

GENERIC_MIX = {"remix", "mix", "edit", "rework", "dub", "version", "extended", "original", "vip",
               "bootleg", "flip", "club", "radio", "the", "and", "feat", "ft", "re", "instrumental"}
_SPLIT_ARTISTS = re.compile(r"\s*(?:,|&| x | vs\.? | feat\.? | ft\.? | and )\s*", re.I)
AUDIO_EXT = {"flac", "mp3"}


_TRANSLIT = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "AE", "ß": "ss", "ł": "l", "Ł": "L",
                           "đ": "d", "Đ": "D", "œ": "oe", "Œ": "OE", "þ": "th"})


# Apostrophes inside a word join it up: "Don't" -> "dont", "Rock'n'Roll" -> "rocknroll".
# Splitting there instead turned "Don't" into "don" + "t", and the lone "t" got dropped.
_APOS = "'’‘`´ʼ"
_INNER_APOS = re.compile(rf"(?<=\w)[{_APOS}](?=\w)")
_APOS_WORD = re.compile(rf"\w+(?:[{_APOS}]\w+)+")


def norm(text: str) -> str:
    text = _INNER_APOS.sub("", text or "")
    text = unicodedata.normalize("NFKD", text.translate(_TRANSLIT))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _words(text: str) -> list[str]:
    return [w for w in norm(text).split() if len(w) > 1 or w.isdigit()]


def has_words(want: set[str], have: set[str], have_n: str) -> bool:
    """Every wanted word is in have. A word of 3+ letters may also sit inside the
    run-together text, so "dont" still matches a file named "Don_t" or "Don t"."""
    compact = have_n.replace(" ", "")
    return all(w in have or (len(w) >= 3 and w in compact) for w in want)


# "Artist-Album-08-Title": a track number set off by separators, with a name before it.
_TRACK_NO = re.compile(r"[-_]\s*(?:\d{1,2}[-.])?\d{2}(?=[\s._-])")


def title_in(want: set[str], base: str, phrase: str = "") -> bool:
    """The title is in a file name (no folder, no extension), and not just as the album's
    name: "Artist_More Than You Know_08_On My Way" is On My Way.

    phrase is the title as written. Its words have to be together and in order, so
    "Stay With Me - 03 - You're Not a Popstar" isn't With You. "and" may be "&"."""
    base_n = norm(base)
    if not has_words(want, set(base_n.split()), base_n):
        return False
    phrase = re.sub(r"\b(?:feat|ft|featuring)\b\.?.*", " ", phrase, flags=re.I)  # often moved elsewhere
    together = "".join(w for w in norm(phrase).split() if w != "and")
    if together and not _spelled(together, [w for w in base_n.split() if w != "and"]):
        return False
    for m in _TRACK_NO.finditer(base):
        after = norm(base[m.end():])
        # Only a real name after the number counts, not "Title - 08 - Extended Mix" or a key.
        if not any(len(w) >= 2 and w.isalpha() and w not in GENERIC_MIX for w in after.split()):
            continue
        before = norm(base[:m.start()])
        if has_words(want, set(before.split()), before) and not has_words(want, set(after.split()), after):
            return False
    return True


_DASH = re.compile(r"[\s_]+[-\u2013\u2014][\s_]+")
_FILLER = re.compile(r"\d+[ab]?|\d+bpm")
_SITE = re.compile(r"\bwww\.|\w\.(?:com|net|org|info|ru)\b", re.I)


def _sections(name: str) -> list[str]:
    """"01 - Artist - Title - Extended Mix" -> ["Artist", "Title"]: the parts between
    dashes, without the ones that are only a number, a key, a mix name or a website."""
    return [p for p in _DASH.split(name)
            if not _SITE.search(p) and any(w not in GENERIC_MIX and not _FILLER.fullmatch(w) for w in norm(p).split())]


def sections_fit(path: str, artist: str, title: str) -> bool:
    """For files named "Artist - Title" (or "Title - Artist", or with an album between):
    the artist and the title each have to be in their own part. True for any other name,
    which this can't judge. A part may name any credited artist, since peers often list
    the lead one as a "feat."; an "Album - Title" file needs a folder named after them."""
    *folders, name = re.split(r"[\\/]", path)
    parts = _sections(name.rsplit(".", 1)[0])
    if len(parts) < 2 or _DASH.search(title):
        return True
    credited = [a for a in _SPLIT_ARTISTS.split(artist) if norm(a)] or [artist]
    title = re.sub(r"\b(?:feat|ft|featuring)\b\.?.*", " ", title, flags=re.I)
    want = set(_words(title))

    def has_artist(part: str) -> bool:
        return any(artist_in(a, part) for a in credited)

    if has_artist(parts[0]) and title_in(want, parts[-1], title):
        return True
    if has_artist(parts[-1]) and title_in(want, parts[0], title):
        return True
    names = {norm(a) for a in credited}
    own_folder = any(norm(p) in names for f in folders for p in _DASH.split(f))
    return own_folder and not has_artist(name) and title_in(want, parts[-1], title)


_PART_RE = re.compile(r"\b(?:part|pt)\.?\s*([0-9]+|i{1,3}|iv|v)\b", re.I)
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5"}


def part_number(*texts: str | None) -> str | None:
    """'Doin' Alright (Part 2)' -> '2'; 'Pt. II' -> '2'; none -> None."""
    for t in texts:
        m = _PART_RE.search(t or "")
        if m:
            n = m.group(1).lower()
            return _ROMAN.get(n, n)
    return None


def strip_part(text: str | None) -> str:
    return _PART_RE.sub(" ", text or "")


def mix_keywords(mix: str | None) -> list[str]:
    """'Kevin de Vries Remix' -> ['kevin', 'de', 'vries']; 'Extended Mix' -> []."""
    return [w for w in _words(_PART_RE.sub(" ", mix or "")) if w not in GENERIC_MIX]


def first_artist(artist: str) -> str:
    return _SPLIT_ARTISTS.split(artist or "")[0].strip() or artist


def _spelled(word: str, tokens: list[str]) -> bool:
    """word is one of the tokens, or several in a row run together ("O Donovan")."""
    for i in range(len(tokens)):
        run = ""
        for t in tokens[i:]:
            run += t
            if run == word:
                return True
            if len(run) >= len(word):
                break
    return False


def artist_in(artist: str, text: str) -> bool:
    """The lead artist is named in text (a file path, an upload title...).

    Every word has to be there, in any order: one word alone let "House" in an album name
    pass for Swedish House Mafia. Whole words only, so "ZAC" isn't found in "Zachary",
    except that a long full name may sit inside a longer one (upload accounts). "The" and
    "DJ" may be missing, three or more words may be initials ("SHM"), and first names may
    be an initial ("E. Prydz")."""
    lead = first_artist(artist)
    text_n = norm(text)
    have = text_n.split()
    names = norm(lead).split()
    if not names:  # nothing in Latin letters to compare
        return bool(lead.strip()) and lead.strip().casefold() in text.casefold()
    joined = "".join(names)
    if all(_spelled(w, have) for w in set(names) - {"the", "dj"} or names) or _spelled(joined, have):
        return True
    if len(joined) >= 8 and joined in "".join(have):
        return True
    if len(names) >= 3 and "".join(w[0] for w in names) in have:
        return True
    if len(names) < 2 or len(names[-1]) < 3:
        return False
    first = " ".join(f"(?:{w}|{w[0]})" for w in names[:-1])
    return re.search(rf"\b{first} {names[-1]}\b", text_n) is not None


def _title_words(title: str) -> list[str]:
    """Title words for a Soulseek search. Words with an apostrophe are left out: peers
    index "Don't" as "don"+"t", "dont" or "don't" depending on their client, so any
    spelling we send misses some of them. The matcher still checks those words."""
    title = re.sub(r"\(.*?\)|\[.*?\]", " ", title)  # drop "(feat. X)" etc.
    title = re.sub(r"\b(?:feat|ft|featuring)\b\.?.*", " ", title, flags=re.I)
    words = _words(_APOS_WORD.sub(" ", title))
    return words or _words(title)


def query_for(artist: str, title: str, mix: str | None, with_mix: bool = True) -> str:
    parts = _words(first_artist(artist)) + _title_words(title)
    if with_mix:
        parts += mix_keywords(mix)
    return " ".join(dict.fromkeys(parts))


def title_query(title: str, short_ok: bool = False) -> str | None:
    """Last-try search on the title alone (artist folders and tags vary a lot).
    Normally only for titles of two or more words, since one word alone pulls in too
    much. short_ok lifts that when the artist searches got no results at all, which is
    what the Soulseek server does for artist names it filters (Swedish House Mafia)."""
    words = list(dict.fromkeys(_title_words(strip_part(title))))
    if short_ok:
        return " ".join(words) if words and sum(map(len, words)) >= 3 else None
    return " ".join(words) if len(words) >= 2 and sum(map(len, words)) >= 8 else None


@dataclass
class Candidate:
    username: str
    filename: str
    size: int
    fmt: str  # "FLAC", "MP3 320", or with lossy=True "AAC 256", "MP3 192", "WAV"...
    length: int | None
    score: tuple = field(default_factory=tuple)


def _ext(f: dict) -> str:
    ext = (f.get("extension") or "").lower().lstrip(".")
    if not ext and "." in f.get("filename", ""):
        ext = f["filename"].rsplit(".", 1)[-1].lower()
    return ext


# With the 192+ tier on, any audio format counts from this bitrate up (average for VBR).
MIN_KBPS = 192
ALAC_MIN_KBPS = 400  # an .m4a above this is Apple Lossless, not AAC
OTHER_LOSSLESS = {"wav": "WAV", "aiff": "AIFF", "aif": "AIFF", "alac": "ALAC"}
# How far a kbit goes next to MP3: AAC 192 holds up against roughly MP3 250. Opus and WMA
# are marked down because most DJ software can't play them.
CODECS = {"mp3": ("MP3", 1.0), "m4a": ("AAC", 1.3), "aac": ("AAC", 1.3), "ogg": ("OGG", 1.2),
          "opus": ("OPUS", 0.5), "wma": ("WMA", 0.5)}


def _kbps(f: dict) -> float | None:
    """The bitrate the peer reports (the average, for VBR), or an estimate from size and
    length. None when the peer sent too little to tell."""
    if f.get("bitRate"):
        return f["bitRate"]
    if f.get("length") and f.get("size"):
        return f["size"] * 8 / f["length"] / 1000
    return None


def _format(f: dict, lossy: bool = False) -> tuple[int, str] | None:
    """(tier, label), lower tier is better, None = rejected. FLAC, then MP3 320. With
    lossy also anything else from MIN_KBPS up: other lossless first, then by how good it
    should sound, in steps of 32 kbps so near-equal files are settled by upload slots."""
    ext = _ext(f)
    if ext == "flac":
        return 0, "FLAC"
    br = _kbps(f)
    if ext == "mp3" and br and br >= 315:
        return 1, "MP3 320"
    if not lossy:
        return None
    if ext in OTHER_LOSSLESS:
        return 2, OTHER_LOSSLESS[ext]
    if ext not in CODECS or not br or br < MIN_KBPS:
        return None
    if ext == "m4a" and br >= ALAC_MIN_KBPS:
        return 2, "ALAC"
    codec, weight = CODECS[ext]
    return 50 - int(min(br, 512) * weight // 32), f"{codec} {round(br)}"


def choose(responses: list[dict], artist: str, title: str, mix: str | None,
           ref_length: int | None = None, skip_users: set[str] | None = None,
           strict: bool = True, why: Counter | None = None,
           lossy: bool = False) -> Candidate | None:
    """Best acceptable file, or None. ref_length (seconds) rejects edits when known.

    strict=False is the second try when nothing fit: the length no longer has to match
    Beatport (which prefers the extended mix) and radio edits are allowed, so a famous
    track still lands as its single version. The longer, the better.
    lossy=True also accepts any format from MIN_KBPS up, ranked under FLAC and 320.
    why, if given, counts the reason each file was turned down."""
    skip_users = skip_users or set()
    why = why if why is not None else Counter()
    plain_title = re.sub(r"\(.*?\)|\[.*?\]", " ", title)
    t_words = set(_words(plain_title))
    m_words = set(mix_keywords(mix))
    mix_n = norm(mix or "")
    wants_edit = "edit" in mix_n or "radio" in mix_n or not strict
    wants_remix = bool(m_words)
    title_n = norm(title)
    want_part = part_number(title, mix)
    best: Candidate | None = None
    for r in responses:
        user = r.get("username", "")
        if not user or user in skip_users:
            continue
        if "/" in user:
            # slskd's API takes the user name in the URL path, and ASP.NET doesn't decode
            # %2F there, so a download from this peer can't be requested at all.
            why["user name has a /"] += len(r.get("files") or [])
            continue
        for f in r.get("files", []) or []:
            if f.get("isLocked"):
                why["locked"] += 1
                continue
            fmt = _format(f, lossy)
            if not fmt:
                why["under 192k or unknown" if lossy else "not FLAC/MP3 320"] += 1
                continue
            path = f.get("filename", "")
            base_n = norm(re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0])
            base_w = set(base_n.split())
            if not title_in(t_words, re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0], plain_title):
                why["title differs"] += 1
                continue
            if not artist_in(artist, path):
                why["artist missing"] += 1
                continue
            if not sections_fit(path, artist, plain_title):
                why["artist or title in the wrong place"] += 1
                continue
            have_part = part_number(re.split(r"[\\/]", path)[-1])
            if have_part != want_part and (want_part or have_part):
                why["wrong part"] += 1
                continue
            if wants_remix and not has_words(m_words, base_w, base_n):
                why["wrong mix"] += 1
                continue
            if not wants_remix and re.search(r"\b(remix|rework|bootleg|flip)\b", base_n) \
                    and not re.search(r"\b(remix|rework|bootleg|flip)\b", title_n):
                why["a remix"] += 1
                continue
            if not wants_edit and re.search(r"\b(radio edit|radio mix|edit)\b", base_n) \
                    and "edit" not in title_n:
                why["an edit"] += 1
                continue
            length = f.get("length")
            if strict and ref_length and length and abs(length - ref_length) > 10:
                why["length differs from Beatport"] += 1
                continue
            if length and not (mix_n and ("edit" in mix_n or "radio" in mix_n)):
                floor = 240 if "extended" in mix_n else 150
                if (strict and not ref_length or not strict) and length < floor:
                    why["too short"] += 1
                    continue
            bonus = 1 if (not ("edit" in mix_n or "radio" in mix_n)
                          and re.search(r"\b(extended|original mix|club mix)\b", base_n)) else 0
            # relaxed: prefer the long version, and a plain title over one marked as an edit
            longer = 0 if strict else (-(length or 0) // 30, 1 if re.search(r"\bedit\b", base_n) else 0)
            score = (fmt[0], -bonus, longer, 0 if r.get("hasFreeUploadSlot") else 1,
                     r.get("queueLength", 0) or 0, -(r.get("uploadSpeed", 0) or 0))
            cand = Candidate(user, path, int(f.get("size") or 0), fmt[1], length, score)
            if best is None or cand.score < best.score:
                best = cand
    return best


def versions_for(row, default: str) -> str:
    """'any', 'strict' or 'ask' for one download row: your call on that row wins."""
    try:
        ok = row["version_ok"]
    except (KeyError, IndexError):
        ok = None
    return {1: "any", 0: "strict"}.get(ok, default)


def mmss(s: float | None) -> str:
    s = round(s or 0)  # SoundCloud's lengths have decimals
    return f"{s // 60}:{s % 60:02d}" if s else "?"


def explain(why: Counter, top: int = 3) -> str:
    """'48 files: 30 not FLAC/MP3 320, 12 title differs' style summary, or ''."""
    total = sum(why.values())
    if not total:
        return "no results"
    parts = ", ".join(f"{n} {k}" for k, n in why.most_common(top))
    return f"{total} files seen: {parts}"


SUCCEEDED = "Succeeded"
FAILED_WORDS = ("Errored", "Rejected", "TimedOut", "Cancelled", "Failed", "Aborted")


def transfer_outcome(state: str | None) -> str | None:
    """'done', 'failed' or None (still going) from a slskd transfer state string."""
    if not state:
        return None
    if SUCCEEDED in state:
        return "done"
    if any(w in state for w in FAILED_WORDS):
        return "failed"
    return None
