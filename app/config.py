"""Settings, all overridable with environment variables (see docker-compose.yml)."""
from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path(os.environ.get("DATA_DIR", "./data"))
    # Weekly scan schedule, cron style. Default: Monday 06:00 local time.
    scan_day: str = os.environ.get("SCAN_DAY", "mon")
    scan_hour: int = _int("SCAN_HOUR", 6)
    timezone: str = os.environ.get("TZ", "UTC")
    # How many days of sets the main page shows by default.
    lookback_days: int = _int("LOOKBACK_DAYS", 7)
    # Default cap for how many sets one genre entry can add per scan.
    genre_cap: int = _int("GENRE_CAP", 15)
    # MixesDB lags behind, so look further back there.
    mixesdb_lookback_days: int = _int("MIXESDB_LOOKBACK_DAYS", 60)
    mixesdb_delay_seconds: int = _int("MIXESDB_DELAY_SECONDS", 5)

    # Soulseek via slskd behind gluetun (VPN). Keys live in .env only.
    slskd_url: str = os.environ.get("SLSKD_URL", "http://gluetun:5030")
    slskd_api_key: str = os.environ.get("SLSKD_API_KEY", "")
    gluetun_url: str = os.environ.get("GLUETUN_URL", "http://gluetun:8000")
    gluetun_api_key: str = os.environ.get("GLUETUN_API_KEY", "")
    # The music folder as the scanner container sees it (same folder slskd writes to).
    music_path: Path = Path(os.environ.get("MUSIC_PATH", "/music"))
    # Owner for files and folders written to the music folder (your user on the host).
    # Defaults match docker-compose: 1000:1000, the first user on most Linux systems.
    puid: int | None = _int("PUID", 1000)
    pgid: int | None = _int("PGID", 1000)
    # Rewrite tags on downloads when they're filed (strip junk, write Beatport/tracklist data).
    clean_tags: bool = os.environ.get("CLEAN_TAGS", "1") != "0"
    # Your existing library, mounted read-only under /library (see docker-compose).
    # Tracks you already own in good quality aren't downloaded.
    library_path: Path = Path(os.environ.get("LIBRARY_PATH", "/library"))
    # Check downloads for fake quality (spectral cutoff) and look for a better copy.
    check_quality: bool = os.environ.get("CHECK_QUALITY", "1") != "0"
    # When Soulseek has no FLAC or MP3 320: take any format from 192 kbps up there
    # before trying SoundCloud and YouTube.
    soulseek_lossy: bool = os.environ.get("SOULSEEK_LOSSY", "1") != "0"
    # Pause between Soulseek searches, to be a polite client.
    slskd_search_gap: int = _int("SLSKD_SEARCH_GAP", 3)

    # SoundCloud fallback for tracks Soulseek can't find (yt-dlp, home IP).
    # By default it takes only the uploader's own downloads. SOUNDCLOUD_STREAMS=1 also
    # saves the ~128-160k stream, which is against SoundCloud's terms; off by default.
    soundcloud: bool = os.environ.get("SOUNDCLOUD", "1") != "0"
    soundcloud_streams: bool = os.environ.get("SOUNDCLOUD_STREAMS", "0") == "1"
    soundcloud_gap: int = _int("SOUNDCLOUD_GAP", 5)
    # YouTube Music as the last backup (lossy ~128k, flagged). Against YouTube's terms: off.
    youtube: bool = os.environ.get("YOUTUBE", "0") == "1"
    # When no file matches Beatport's length (or the tracklist named no edit), another
    # version of the same track (single, radio edit) can stand in. ask = hold it on the
    # Downloads page for an OK, 1 = take it, 0 = never.
    versions: str = {"1": "any", "0": "strict"}.get(os.environ.get("ANY_VERSION", "ask").strip().lower(), "ask")

    # Beatport playlists: THROWAWAY account only, never your main/Link account.
    beatport_username: str = os.environ.get("BEATPORT_USERNAME", "")
    beatport_password: str = os.environ.get("BEATPORT_PASSWORD", "")
    beatport_client_id: str = os.environ.get("BEATPORT_CLIENT_ID", "")

    # Load the starter watchlist into a new, empty database. 0 = start empty.
    seed_watchlist: bool = os.environ.get("SEED_WATCHLIST", "1") != "0"
    # Password for the web UI (HTTP basic auth, any user name). Blank = no password,
    # fine on a home network; set one before exposing the port anywhere else.
    ui_password: str = os.environ.get("UI_PASSWORD", "")

    @property
    def beatport_enabled(self) -> bool:
        return bool(self.beatport_username and self.beatport_password)

    @property
    def beatport_token_file(self) -> Path:
        return self.data_dir / "beatport_token.json"

    @property
    def soulseek_enabled(self) -> bool:
        return bool(self.slskd_api_key)

    @property
    def downloads_enabled(self) -> bool:
        return self.soulseek_enabled or self.soundcloud or self.youtube

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scanner.db"


@dataclass(frozen=True)
class Field:
    """A setting you can change on the Settings page. The .env value is the default."""
    name: str
    group: str
    label: str
    help: str
    kind: str = "bool"            # bool | int | choice
    choices: tuple[tuple[str, str], ...] = ()
    lo: int = 0
    hi: int = 10_000


DAYS = tuple((d, d.capitalize()) for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"))

EDITABLE: tuple[Field, ...] = (
    Field("scan_day", "Weekly scan", "Scan day", "Day of the weekly MixesDB scan.", "choice", DAYS),
    Field("scan_hour", "Weekly scan", "Scan hour", "Hour of the scan, local time (0-23).", "int", lo=0, hi=23),
    Field("lookback_days", "Weekly scan", "Home page days", "How many days of sets the home page shows.", "int", lo=1, hi=365),
    Field("genre_cap", "Weekly scan", "Sets per genre", "Default cap on sets one genre adds per scan.", "int", lo=1, hi=200),
    Field("mixesdb_lookback_days", "Weekly scan", "MixesDB lookback (days)",
          "MixesDB lags weeks behind, so it looks further back.", "int", lo=7, hi=365),
    Field("mixesdb_delay_seconds", "Weekly scan", "MixesDB delay (s)", "Pause between MixesDB requests.", "int", lo=1, hi=60),
    Field("versions", "Downloads", "Other versions",
          "When there's no exact match but the single or radio edit turns up.", "choice",
          (("ask", "Ask me (Needs your OK)"), ("any", "Take it"), ("strict", "Never"))),
    Field("soulseek_lossy", "Downloads", "Accept 192 kbps and up",
          "When Soulseek has no FLAC or MP3 320, take any format from 192 kbps up there before trying the fallbacks."),
    Field("check_quality", "Downloads", "Fake-quality check",
          "Check Soulseek files for a transcode cutoff and look for a better copy."),
    Field("clean_tags", "Downloads", "Clean up tags", "Rewrite tags from Beatport or the tracklist when filing."),
    Field("slskd_search_gap", "Downloads", "Soulseek search gap (s)", "Pause between Soulseek searches.", "int", lo=1, hi=60),
    Field("soundcloud", "Fallbacks", "SoundCloud", "Try SoundCloud for what Soulseek can't find (uploader downloads)."),
    Field("soundcloud_streams", "Fallbacks", "SoundCloud streams",
          "Also save the ~128-160k stream when there's no download. Against SoundCloud's terms; flagged low quality."),
    Field("youtube", "Fallbacks", "YouTube Music",
          "Very last resort, ~128k AAC, flagged low quality. Against YouTube's terms."),
    Field("soundcloud_gap", "Fallbacks", "Fallback gap (s)", "Pause between SoundCloud/YouTube lookups.", "int", lo=1, hi=60),
)
EDITABLE_NAMES = {f.name for f in EDITABLE}


def parse(field: Field, raw: str | None):
    """Form/DB text -> typed value, or ValueError."""
    if field.kind == "bool":
        return raw in ("1", "on", "true", "True")
    if field.kind == "int":
        v = int(raw or "")
        if not field.lo <= v <= field.hi:
            raise ValueError(f"{field.label} must be {field.lo}-{field.hi}")
        return v
    if raw not in {c for c, _ in field.choices}:
        raise ValueError(f"{field.label}: pick one of the options")
    return raw


class LiveSettings:
    """The settings everyone reads: .env defaults with Settings-page overrides on top.

    apply() swaps in a new frozen Settings, so a job that already started keeps the
    values it began with and the next one sees the change."""

    def __init__(self, base: Settings):
        self.base = base
        self._current = base
        self.overrides: dict[str, object] = {}

    def apply(self, raw: dict[str, str]) -> None:
        by_name = {f.name: f for f in EDITABLE}
        vals: dict[str, object] = {}
        for k, v in raw.items():
            if k in by_name:
                try:
                    vals[k] = parse(by_name[k], v)
                except ValueError:
                    continue  # a bad stored value falls back to .env
        self.overrides = vals
        self._current = dataclasses.replace(self.base, **vals)

    def __getattr__(self, name: str):
        return getattr(self._current, name)


settings = LiveSettings(Settings())
