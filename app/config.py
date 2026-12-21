"""Settings, all overridable with environment variables (see docker-compose.yml)."""
from __future__ import annotations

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
    # Check FLAC/320 downloads for fake quality (spectral cutoff) and look for a better copy.
    check_quality: bool = os.environ.get("CHECK_QUALITY", "1") != "0"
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


settings = Settings()
