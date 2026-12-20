"""Beatport playlists on a THROWAWAY account, via Beatport's unofficial v4 API.

Never point this at your main Beatport (Link) account. The v4 API is what
beatport.com itself uses; it has no public developer program, so the client id is
read from the API docs page, the same way beets-beatport4 does it.

Endpoints (Dec 2026, confirmed against several open-source clients):
  POST /v4/auth/login/                  {"username","password"} -> session cookie
  GET  /v4/auth/o/authorize/?response_type=code&client_id=..&redirect_uri=..
  POST /v4/auth/o/token/?grant_type=authorization_code|refresh_token&...
  GET  /v4/catalog/search/?q=..&type=tracks&per_page=N -> {"tracks": [...]}
  POST /v4/my/playlists/                {"name"} -> {"id", ...}
  POST /v4/my/playlists/{id}/tracks/bulk/  {"track_ids": [...]}
"""
from __future__ import annotations

import http.cookiejar
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .slskd import first_artist, mix_keywords, norm, part_number, strip_part

log = logging.getLogger("beatport")

API = "https://api.beatport.com/v4"
REDIRECT_URI = f"{API}/auth/o/post-message/"
SCRIPT_SRC_RE = re.compile(r"src=.(/[^\"' >]*\.js)")
CLIENT_ID_RE = re.compile(r"API_CLIENT_ID: ?['\"]([^'\"]+)['\"]")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


class BeatportError(RuntimeError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # keep the 302 so we can read Location
        return None


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes

    def json(self):
        try:
            return json.loads(self.body or b"null")
        except ValueError:
            return None


Transport = Callable[[str, str, dict, bytes | None], Response]


def _make_transport() -> Transport:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), _NoRedirect)

    def send(method: str, url: str, headers: dict, data: bytes | None) -> Response:
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with opener.open(req, timeout=30) as r:
                return Response(r.status, dict(r.headers), r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, dict(e.headers or {}), e.read() or b"")
        except OSError as e:
            raise BeatportError(f"{method} {url} failed: {e}") from e

    return send


@dataclass
class BPTrack:
    id: int
    name: str
    mix: str | None
    artists: list[str]
    length_s: int | None
    bpm: int | None
    key: str | None
    slug: str | None = None
    label: str | None = None
    genre: str | None = None
    release: str | None = None
    date: str | None = None

    @property
    def url(self) -> str:
        return track_url(self.id, self.slug)

    @classmethod
    def from_api(cls, d: dict) -> "BPTrack":
        length = (d.get("length_ms") or 0) // 1000 or None
        key = (d.get("key") or {}).get("name") if isinstance(d.get("key"), dict) else d.get("key")
        rel = d.get("release") or {}
        lab = rel.get("label") or d.get("label") or {}
        gen = d.get("genre") or {}
        return cls(int(d["id"]), d.get("name", ""), d.get("mix_name"),
                   [a.get("name", "") for a in d.get("artists", []) or []], length, d.get("bpm"), key,
                   d.get("slug"), lab.get("name") if isinstance(lab, dict) else None,
                   gen.get("name") if isinstance(gen, dict) else None, rel.get("name"),
                   d.get("publish_date") or d.get("new_release_date"))


def track_url(track_id: int, slug: str | None = None) -> str:
    """Direct beatport.com page for a track. Open it signed in to your MAIN account to add it."""
    return f"https://www.beatport.com/track/{slug or 'track'}/{track_id}"


class Beatport:
    def __init__(self, username: str, password: str, token_file: Path, client_id: str = "",
                 transport: Transport | None = None, gap: float = 1.0,
                 sleep: Callable[[float], None] = time.sleep):
        self.username, self.password = username, password
        self.token_file = token_file
        self.client_id = client_id
        self.send = transport or _make_transport()
        self.gap, self.sleep = gap, sleep
        self.token: dict | None = self._load_token()

    # --- auth ---------------------------------------------------------------
    def _load_token(self) -> dict | None:
        try:
            return json.loads(self.token_file.read_text())
        except (OSError, ValueError):
            return None

    def _save_token(self, data: dict) -> None:
        data = dict(data)
        data.setdefault("expires_at", time.time() + int(data.get("expires_in", 600)))
        self.token = data
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(data))
        try:
            os.chmod(self.token_file, 0o600)
        except OSError:
            pass

    def _fetch_client_id(self) -> str:
        page = self.send("GET", f"{API}/docs/", {"User-Agent": UA}, None)
        for src in SCRIPT_SRC_RE.findall(page.body.decode("utf-8", "replace")):
            js = self.send("GET", "https://api.beatport.com" + src, {"User-Agent": UA}, None)
            m = CLIENT_ID_RE.search(js.body.decode("utf-8", "replace"))
            if m:
                return m.group(1)
        raise BeatportError("Couldn't find Beatport's API client id on the docs page. "
                            "Set BEATPORT_CLIENT_ID in .env if this keeps happening.")

    def login(self) -> None:
        if not self.username or not self.password:
            raise BeatportError("BEATPORT_USERNAME / BEATPORT_PASSWORD aren't set.")
        if not self.client_id:
            self.client_id = self._fetch_client_id()
        h = {"User-Agent": UA, "Content-Type": "application/json", "Accept": "application/json"}
        r = self.send("POST", f"{API}/auth/login/", h,
                      json.dumps({"username": self.username, "password": self.password}).encode())
        data = r.json() or {}
        if r.status >= 400 or "username" not in data:
            raise BeatportError(f"Beatport login failed (HTTP {r.status}). Check the throwaway username/password.")
        q = urllib.parse.urlencode({"response_type": "code", "client_id": self.client_id,
                                    "redirect_uri": REDIRECT_URI})
        r = self.send("GET", f"{API}/auth/o/authorize/?{q}", {"User-Agent": UA}, None)
        loc = r.headers.get("Location") or r.headers.get("location") or ""
        code = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query).get("code")
        if not code:
            raise BeatportError(f"Beatport didn't return an auth code (HTTP {r.status}).")
        self._token_request({"grant_type": "authorization_code", "code": code[0]})

    def _token_request(self, params: dict) -> None:
        q = urllib.parse.urlencode({**params, "client_id": self.client_id, "redirect_uri": REDIRECT_URI})
        r = self.send("POST", f"{API}/auth/o/token/?{q}", {"User-Agent": UA, "Accept": "application/json"}, b"")
        data = r.json() or {}
        if r.status >= 400 or "access_token" not in data:
            raise BeatportError(f"Beatport token request failed (HTTP {r.status}).")
        self._save_token(data)

    def _ensure_token(self) -> None:
        if self.token and self.token.get("expires_at", 0) > time.time() + 30:
            return
        if self.token and self.token.get("refresh_token"):
            try:
                if not self.client_id:
                    self.client_id = self._fetch_client_id()
                self._token_request({"grant_type": "refresh_token", "refresh_token": self.token["refresh_token"]})
                return
            except BeatportError:
                log.info("Beatport token refresh failed; logging in again")
        self.login()

    def _api(self, method: str, path: str, params: dict | None = None, body=None, retry: bool = True):
        self._ensure_token()
        url = f"{API}/{path.lstrip('/')}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        h = {"User-Agent": UA, "Accept": "application/json",
             "Authorization": f"Bearer {self.token['access_token']}"}
        data = None
        if body is not None:
            h["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        self.sleep(self.gap)
        r = self.send(method, url, h, data)
        if r.status == 401 and retry:
            self.token = None
            return self._api(method, path, params, body, retry=False)
        if r.status >= 400:
            raise BeatportError(f"Beatport {method} /{path.lstrip('/')} returned HTTP {r.status}")
        return r.json()

    # --- catalog and playlists ------------------------------------------------
    def search_tracks(self, query: str, per_page: int = 10) -> list[BPTrack]:
        data = self._api("GET", "catalog/search/", {"q": query, "type": "tracks", "per_page": per_page}) or {}
        return [BPTrack.from_api(t) for t in data.get("tracks", []) or []]

    def track(self, track_id: int) -> BPTrack | None:
        """One catalog track by id (for playlists sent from the browser)."""
        try:
            data = self._api("GET", f"catalog/tracks/{int(track_id)}/")
        except BeatportError as e:
            if "404" in str(e):
                return None
            raise
        return BPTrack.from_api(data) if data and data.get("id") else None

    def create_playlist(self, name: str) -> int:
        data = self._api("POST", "my/playlists/", body={"name": name}) or {}
        if "id" not in data:
            raise BeatportError("Beatport didn't return a playlist id.")
        return int(data["id"])

    def add_tracks(self, playlist_id: int, track_ids: list[int]) -> None:
        for i in range(0, len(track_ids), 100):
            self._api("POST", f"my/playlists/{playlist_id}/tracks/bulk/", body={"track_ids": track_ids[i:i + 100]})


# --- matching -----------------------------------------------------------------

_GENERIC_ORIGINAL = {"", "original mix", "original", "extended mix", "extended"}


def _title(text: str) -> str:
    return norm(re.sub(r"\(.*?\)|\[.*?\]", " ", text or ""))


def match(candidates: list[BPTrack], artist: str, title: str, mix: str | None) -> BPTrack | None:
    """Best catalog hit for a tracklist entry, or None when nothing is close enough."""
    want_title = _title(title)
    want_artist = set(norm(first_artist(artist)).split())
    want_mix = norm(strip_part(mix))
    want_keys = set(mix_keywords(mix))
    want_part = part_number(title, mix)
    best, best_score = None, None
    for c in candidates:
        if _title(c.name) != want_title:
            continue
        if part_number(c.name, c.mix) != want_part:
            continue  # "Part 2" must not match "Part 1" (or the plain track)
        artists = set(norm(" ".join(c.artists)).split())
        if not want_artist & artists:
            continue
        have_mix = norm(strip_part(c.mix))
        if want_keys:
            if not want_keys <= set(have_mix.split()):
                continue
            score = 0
        else:
            if have_mix not in _GENERIC_ORIGINAL:
                continue  # wanted the original, this is a remix or edit
            # Extended beats Original beats anything else when unspecified
            score = 0 if (want_mix and want_mix == have_mix) else (1 if "extended" in have_mix else 2)
        if best_score is None or score < best_score:
            best, best_score = c, score
    return best


def query_for(artist: str, title: str, mix: str | None) -> str:
    keys = " ".join(mix_keywords(mix))
    return " ".join(filter(None, [first_artist(artist), re.sub(r"\(.*?\)|\[.*?\]", " ", title).strip(), keys]))
