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
        self.call("POST", f"{self.API}/transfers/downloads/{urllib.parse.quote(username)}",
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


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").translate(_TRANSLIT))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _words(text: str) -> list[str]:
    return [w for w in norm(text).split() if len(w) > 1 or w.isdigit()]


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


def query_for(artist: str, title: str, mix: str | None, with_mix: bool = True) -> str:
    title = re.sub(r"\(.*?\)|\[.*?\]", " ", title)  # drop "(feat. X)" etc.
    parts = _words(first_artist(artist)) + _words(title)
    if with_mix:
        parts += mix_keywords(mix)
    return " ".join(dict.fromkeys(parts))


@dataclass
class Candidate:
    username: str
    filename: str
    size: int
    fmt: str  # "FLAC" or "MP3 320"
    length: int | None
    score: tuple = field(default_factory=tuple)


def _ext(f: dict) -> str:
    ext = (f.get("extension") or "").lower().lstrip(".")
    if not ext and "." in f.get("filename", ""):
        ext = f["filename"].rsplit(".", 1)[-1].lower()
    return ext


def _format(f: dict) -> tuple[int, str] | None:
    """(tier, label). FLAC first, MP3 at 320 second, everything else rejected."""
    ext = _ext(f)
    if ext == "flac":
        return 0, "FLAC"
    if ext == "mp3":
        br = f.get("bitRate")
        if not br and f.get("length") and f.get("size"):
            br = f["size"] * 8 / f["length"] / 1000  # estimate kbps from size
        if br and br >= 315:
            return 1, "MP3 320"
    return None


def choose(responses: list[dict], artist: str, title: str, mix: str | None,
           ref_length: int | None = None, skip_users: set[str] | None = None) -> Candidate | None:
    """Best acceptable file, or None. ref_length (seconds) rejects edits when known."""
    skip_users = skip_users or set()
    t_words = set(_words(re.sub(r"\(.*?\)|\[.*?\]", " ", title)))
    a_words = set(_words(first_artist(artist)))
    m_words = set(mix_keywords(mix))
    mix_n = norm(mix or "")
    wants_edit = "edit" in mix_n or "radio" in mix_n
    wants_remix = bool(m_words)
    title_n = norm(title)
    want_part = part_number(title, mix)
    best: Candidate | None = None
    for r in responses:
        user = r.get("username", "")
        if not user or user in skip_users:
            continue
        for f in r.get("files", []) or []:
            if f.get("isLocked"):
                continue
            fmt = _format(f)
            if not fmt:
                continue
            path = f.get("filename", "")
            base_n = norm(re.split(r"[\\/]", path)[-1].rsplit(".", 1)[0])
            path_w = set(norm(path).split())
            base_w = set(base_n.split())
            if not t_words <= base_w or not (a_words & path_w):
                continue
            have_part = part_number(re.split(r"[\\/]", path)[-1])
            if have_part != want_part and (want_part or have_part):
                continue
            if wants_remix and not m_words <= base_w:
                continue
            if not wants_remix and re.search(r"\b(remix|rework|bootleg|flip)\b", base_n) \
                    and not re.search(r"\b(remix|rework|bootleg|flip)\b", title_n):
                continue
            if not wants_edit and re.search(r"\b(radio edit|radio mix|edit)\b", base_n) \
                    and "edit" not in title_n:
                continue
            length = f.get("length")
            if ref_length and length and abs(length - ref_length) > 10:
                continue
            if not ref_length and length and not wants_edit:
                if length < (240 if "extended" in mix_n else 150):
                    continue
            bonus = 1 if (not wants_edit and re.search(r"\b(extended|original mix|club mix)\b", base_n)) else 0
            score = (fmt[0], -bonus, 0 if r.get("hasFreeUploadSlot") else 1,
                     r.get("queueLength", 0) or 0, -(r.get("uploadSpeed", 0) or 0))
            cand = Candidate(user, path, int(f.get("size") or 0), fmt[1], length, score)
            if best is None or cand.score < best.score:
                best = cand
    return best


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
