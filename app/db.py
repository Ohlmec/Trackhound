"""SQLite storage. One file, no ORM."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterator

from .parser import SetSummary, Track

SCHEMA = """
CREATE TABLE IF NOT EXISTS discoveries (
    source_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    source_date TEXT NOT NULL,
    via TEXT NOT NULL,
    dismissed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS watch (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('dj', 'genre')),
    slug TEXT NOT NULL,
    name TEXT NOT NULL,
    cap INTEGER,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_checked TEXT,
    last_listed INTEGER,
    mixesdb TEXT,
    UNIQUE (kind, slug)
);
CREATE TABLE IF NOT EXISTS sets (
    id INTEGER PRIMARY KEY,
    tl_id TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    set_date TEXT,
    genres TEXT NOT NULL DEFAULT '',
    tracks_ided INTEGER,
    tracks_total INTEGER,
    play_time TEXT,
    found_via TEXT NOT NULL DEFAULT '',
    found_at TEXT NOT NULL,
    tracks_fetched_at TEXT,
    picked INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY,
    set_id INTEGER NOT NULL REFERENCES sets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    mix TEXT,
    label TEXT,
    is_id INTEGER NOT NULL,
    cue TEXT,
    track_url TEXT,
    genre TEXT,
    duration_s INTEGER,
    UNIQUE (set_id, position)
);
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY,
    track_key TEXT NOT NULL UNIQUE,
    artist TEXT NOT NULL,
    title TEXT NOT NULL,
    mix TEXT,
    set_title TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    username TEXT,
    filename TEXT,
    fmt TEXT,
    size INTEGER,
    percent REAL,
    skip_users TEXT NOT NULL DEFAULT '',
    message TEXT,
    source TEXT,
    flag TEXT,
    source_url TEXT,
    sc_checked INTEGER,
    quality TEXT,
    cutoff_khz REAL,
    quality_retry INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS download_sets (
    download_id INTEGER NOT NULL REFERENCES downloads(id) ON DELETE CASCADE,
    set_id INTEGER NOT NULL REFERENCES sets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    path TEXT,
    PRIMARY KEY (download_id, set_id)
);
CREATE TABLE IF NOT EXISTS beatport_matches (
    track_key TEXT PRIMARY KEY,
    bp_id INTEGER,
    name TEXT,
    mix TEXT,
    artists TEXT,
    length_s INTEGER,
    bpm INTEGER,
    musical_key TEXT,
    slug TEXT,
    label TEXT,
    genre TEXT,
    release TEXT,
    release_date TEXT,
    checked_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS beatport_playlists (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    bp_id INTEGER,
    status TEXT NOT NULL,
    found INTEGER NOT NULL DEFAULT 0,
    missing INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS library_files (
    path TEXT PRIMARY KEY,
    mtime INTEGER NOT NULL,
    size INTEGER NOT NULL,
    artist TEXT,
    title TEXT,
    mix TEXT,
    length_s INTEGER,
    kbps INTEGER,
    ext TEXT,
    good INTEGER NOT NULL DEFAULT 0,
    title_key TEXT
);
CREATE INDEX IF NOT EXISTS library_title ON library_files (title_key);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS scan_runs (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL,
    new_sets INTEGER NOT NULL DEFAULT 0,
    message TEXT
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class DB:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(watch)")}
        if "mixesdb" not in cols:
            c.execute("ALTER TABLE watch ADD COLUMN mixesdb TEXT")
            from .mixesdb import GENRE_MAP
            c.execute("UPDATE watch SET mixesdb = name WHERE kind = 'dj'")
            for slug, cat in GENRE_MAP.items():
                c.execute("UPDATE watch SET mixesdb = ? WHERE kind = 'genre' AND slug = ?", (cat, slug))
        bp_cols = {r["name"] for r in c.execute("PRAGMA table_info(beatport_matches)")}
        for col in ("slug", "label", "genre", "release", "release_date"):
            if bp_cols and col not in bp_cols:
                c.execute(f"ALTER TABLE beatport_matches ADD COLUMN {col} TEXT")
        # Matches made before "Part N" was checked may be the wrong part; look them up again.
        if bp_cols and c.execute("PRAGMA user_version").fetchone()[0] < 1:
            import re as _re
            part = _re.compile(r"\b(?:part|pt)\.?\s*([0-9]+|i{1,3}|iv|v)\b")
            for (key,) in c.execute("SELECT track_key FROM beatport_matches").fetchall():
                if part.search(key):
                    c.execute("DELETE FROM beatport_matches WHERE track_key = ?", (key,))
            c.execute("PRAGMA user_version = 1")
        dl_cols = {r["name"] for r in c.execute("PRAGMA table_info(downloads)")}
        for col, typ in (("source", "TEXT"), ("flag", "TEXT"), ("source_url", "TEXT"), ("sc_checked", "INTEGER"),
                         ("quality", "TEXT"), ("cutoff_khz", "REAL"), ("quality_retry", "INTEGER"),
                         ("yt_checked", "INTEGER"), ("offer", "TEXT"), ("version_ok", "INTEGER")):
            if col not in dl_cols:
                c.execute(f"ALTER TABLE downloads ADD COLUMN {col} {typ}")
        if c.execute("PRAGMA user_version").fetchone()[0] < 2:
            # Link downloads made before per-set folders to the sets they came from.
            c.execute(
                "INSERT OR IGNORE INTO download_sets (download_id, set_id, position) "
                "SELECT d.id, t.set_id, t.position FROM downloads d JOIN tracks t "
                "ON lower(trim(t.artist)) || '|' || lower(trim(t.title)) || '|' || lower(trim(coalesce(t.mix, ''))) = d.track_key")
            c.execute("PRAGMA user_version = 2")
        # Fix seeded DJs whose MixesDB names differ, but only if still at the old default.
        from .seed import MIXESDB_NAMES
        for slug, cat in MIXESDB_NAMES.items():
            c.execute("UPDATE watch SET mixesdb = ? WHERE kind = 'dj' AND slug = ? AND mixesdb = name", (cat, slug))

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        try:
            yield c
            c.commit()
        finally:
            c.close()

    # --- watchlist ---------------------------------------------------------
    def add_watch(self, kind: str, slug: str, name: str, cap: int | None = None,
                  mixesdb: str | None = None) -> None:
        """Add or update a watch entry. `mixesdb` is the MixesDB category name (None = skip MixesDB)."""
        with self.conn() as c:
            c.execute(
                "INSERT INTO watch (kind, slug, name, cap, mixesdb) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (kind, slug) DO UPDATE SET name = excluded.name, cap = excluded.cap, "
                "mixesdb = excluded.mixesdb, enabled = 1",
                (kind, slug, name, cap, mixesdb),
            )

    def set_watch_mixesdb(self, watch_id: int, value: str | None) -> None:
        with self.conn() as c:
            c.execute("UPDATE watch SET mixesdb = ? WHERE id = ?", (value or None, watch_id))

    def remove_watch(self, watch_id: int) -> None:
        with self.conn() as c:
            c.execute("DELETE FROM watch WHERE id = ?", (watch_id,))

    def mark_checked(self, watch_id: int, listed: int) -> None:
        with self.conn() as c:
            c.execute("UPDATE watch SET last_checked = ?, last_listed = ? WHERE id = ?", (now(), listed, watch_id))

    def watchlist(self, enabled_only: bool = False) -> list[sqlite3.Row]:
        q = "SELECT * FROM watch"
        if enabled_only:
            q += " WHERE enabled = 1"
        q += " ORDER BY kind, name COLLATE NOCASE"
        with self.conn() as c:
            return c.execute(q).fetchall()

    # --- sets --------------------------------------------------------------
    def has_set(self, tl_id: str) -> bool:
        with self.conn() as c:
            return c.execute("SELECT 1 FROM sets WHERE tl_id = ?", (tl_id,)).fetchone() is not None

    def add_set(self, s: SetSummary, found_via: str) -> int:
        with self.conn() as c:
            return self.insert_set(c, s, found_via)

    @staticmethod
    def insert_set(c, s, found_via):
        cur = c.execute(
            "INSERT INTO sets (tl_id, url, title, set_date, genres, tracks_ided, tracks_total, play_time, found_via, found_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (tl_id) DO NOTHING",
            (
                s.tl_id, s.url, s.title,
                s.set_date.isoformat() if s.set_date else None,
                ", ".join(s.genres), s.tracks_ided, s.tracks_total, s.play_time,
                found_via, now(),
            ),
        )
        if cur.rowcount:
            return cur.lastrowid
        return c.execute("SELECT id FROM sets WHERE tl_id = ?", (s.tl_id,)).fetchone()["id"]

    def save_tracks(self, set_id: int, tracks: list[Track]) -> None:
        with self.conn() as c:
            return self.replace_tracks(c, set_id, tracks)

    @staticmethod
    def replace_tracks(c, set_id, tracks):
        c.execute("DELETE FROM tracks WHERE set_id = ?", (set_id,))
        c.executemany(
            "INSERT INTO tracks (set_id, position, artist, title, mix, label, is_id, cue, track_url, genre, duration_s) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (set_id, t.position, t.artist, t.title, t.mix, t.label, int(t.is_id),
                 t.cue, t.track_url, t.genre, t.duration_s)
                for t in tracks
            ],
        )
        c.execute("UPDATE sets SET tracks_fetched_at = ? WHERE id = ?", (now(), set_id))

    def sets_missing_tracks(self) -> list[sqlite3.Row]:
        """1001Tracklists sets still waiting for their tracklist page."""
        with self.conn() as c:
            return c.execute(
                "SELECT * FROM sets WHERE tracks_fetched_at IS NULL AND url LIKE '%1001tracklists.com/tracklist/%' "
                "ORDER BY set_date DESC"
            ).fetchall()

    def recent_sets(self, since: date, genre: str | None = None, include_hidden: bool = False) -> list[sqlite3.Row]:
        q = (
            "SELECT s.*, (SELECT COUNT(*) FROM tracks t WHERE t.set_id = s.id) AS n_tracks "
            "FROM sets s WHERE (s.set_date >= ? OR s.set_date IS NULL OR s.found_at >= ?)"
        )
        args: list = [since.isoformat(), since.isoformat()]
        if not include_hidden:
            q += " AND s.hidden = 0"
        if genre:
            q += " AND s.genres LIKE ?"
            args.append(f"%{genre}%")
        q += " ORDER BY s.set_date DESC, s.id DESC"
        with self.conn() as c:
            return c.execute(q, args).fetchall()

    def get_set(self, set_id: int) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("SELECT * FROM sets WHERE id = ?", (set_id,)).fetchone()

    def tracks_for(self, set_ids: list[int]) -> list[sqlite3.Row]:
        if not set_ids:
            return []
        marks = ",".join("?" * len(set_ids))
        with self.conn() as c:
            return c.execute(
                f"SELECT t.*, s.title AS set_title FROM tracks t JOIN sets s ON s.id = t.set_id "
                f"WHERE t.set_id IN ({marks}) ORDER BY s.set_date DESC, t.set_id, t.position",
                set_ids,
            ).fetchall()

    def set_flag(self, set_id: int, flag: str, value: bool) -> None:
        if flag not in ("picked", "hidden"):
            raise ValueError(flag)
        with self.conn() as c:
            c.execute(f"UPDATE sets SET {flag} = ? WHERE id = ?", (int(value), set_id))

    def picked_ids(self) -> list[int]:
        with self.conn() as c:
            return [r["id"] for r in c.execute("SELECT id FROM sets WHERE picked = 1 AND hidden = 0")]

    def all_genres(self) -> list[str]:
        with self.conn() as c:
            rows = c.execute("SELECT genres FROM sets").fetchall()
        found = {g.strip() for r in rows for g in r["genres"].split(",") if g.strip()}
        return sorted(found, key=str.lower)

    # --- scan runs ---------------------------------------------------------
    def start_run(self) -> int:
        with self.conn() as c:
            return c.execute(
                "INSERT INTO scan_runs (started_at, status) VALUES (?, 'running')", (now(),)
            ).lastrowid

    def finish_run(self, run_id: int, status: str, new_sets: int, message: str = "") -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE scan_runs SET finished_at = ?, status = ?, new_sets = ?, message = ? WHERE id = ?",
                (now(), status, new_sets, message, run_id),
            )

    # --- downloads -----------------------------------------------------------
    @staticmethod
    def track_key(artist: str, title: str, mix: str | None) -> str:
        return "|".join(x.strip().lower() for x in (artist, title, mix or ""))

    def queue_downloads(self, rows) -> int:
        """Add non-ID tracks as pending downloads. Already-known tracks are skipped."""
        added = 0
        with self.conn() as c:
            for r in rows:
                if r["is_id"]:
                    continue
                key = self.track_key(r["artist"], r["title"], r["mix"])
                cur = c.execute(
                    "INSERT OR IGNORE INTO downloads (track_key, artist, title, mix, set_title, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (key, r["artist"], r["title"], r["mix"], r["set_title"], now(), now()),
                )
                added += cur.rowcount
                if "set_id" in r.keys():
                    did = c.execute("SELECT id FROM downloads WHERE track_key = ?", (key,)).fetchone()[0]
                    c.execute("INSERT OR IGNORE INTO download_sets (download_id, set_id, position) VALUES (?, ?, ?)",
                              (did, r["set_id"], r["position"]))
        return added

    def downloads(self, state: str | None = None) -> list[sqlite3.Row]:
        with self.conn() as c:
            if state:
                return c.execute("SELECT * FROM downloads WHERE state = ? ORDER BY id", (state,)).fetchall()
            return c.execute("SELECT * FROM downloads ORDER BY updated_at DESC, id DESC").fetchall()

    def update_download(self, download_id: int, **fields) -> None:
        allowed = {"state", "username", "filename", "fmt", "size", "percent", "skip_users", "message",
                   "source", "flag", "source_url", "sc_checked", "yt_checked", "quality", "cutoff_khz", "quality_retry",
                   "offer", "version_ok"}
        fields = {k: v for k, v in fields.items() if k in allowed}
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields) + ", updated_at = ?"
        with self.conn() as c:
            c.execute(f"UPDATE downloads SET {sets} WHERE id = ?", (*fields.values(), now(), download_id))

    def download(self, download_id: int) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("SELECT * FROM downloads WHERE id = ?", (download_id,)).fetchone()

    def review_count(self) -> int:
        with self.conn() as c:
            return c.execute("SELECT COUNT(*) FROM downloads WHERE state = 'review'").fetchone()[0]

    def download_targets(self, download_id: int) -> list[sqlite3.Row]:
        """Every set a download belongs to, with the set's title and how it was found."""
        with self.conn() as c:
            return c.execute(
                "SELECT ds.*, s.title, s.found_via FROM download_sets ds JOIN sets s ON s.id = ds.set_id "
                "WHERE ds.download_id = ? ORDER BY s.set_date, s.id", (download_id,)).fetchall()

    def track_label(self, track_key: str) -> str | None:
        """Label from any tracklist row for this track (fallback when there's no Beatport match)."""
        with self.conn() as c:
            r = c.execute(
                "SELECT label FROM tracks WHERE label IS NOT NULL AND label != '' AND "
                "lower(trim(artist)) || '|' || lower(trim(title)) || '|' || lower(trim(coalesce(mix, ''))) = ? LIMIT 1",
                (track_key,)).fetchone()
            return r[0] if r else None

    def filed_paths(self) -> list[str]:
        with self.conn() as c:
            return [r[0] for r in c.execute("SELECT path FROM download_sets WHERE path IS NOT NULL")]

    def filed_set_ids(self) -> list[int]:
        with self.conn() as c:
            return [r[0] for r in c.execute("SELECT DISTINCT set_id FROM download_sets WHERE path IS NOT NULL")]

    def filed_for_set(self, set_id: int) -> list[sqlite3.Row]:
        """Filed files of one set in set order, with what's needed for a playlist line."""
        with self.conn() as c:
            return c.execute(
                "SELECT ds.position, ds.path, d.artist, d.title, d.mix, b.length_s "
                "FROM download_sets ds JOIN downloads d ON d.id = ds.download_id "
                "LEFT JOIN beatport_matches b ON b.track_key = d.track_key AND b.bp_id IS NOT NULL "
                "WHERE ds.set_id = ? AND ds.path IS NOT NULL ORDER BY ds.position", (set_id,)).fetchall()

    def set_download_path(self, download_id: int, set_id: int, path: str | None) -> None:
        with self.conn() as c:
            c.execute("UPDATE download_sets SET path = ? WHERE download_id = ? AND set_id = ?",
                      (path, download_id, set_id))

    def retry_downloads(self, states: tuple[str, ...] = ("not_found", "failed", "error")) -> int:
        marks = ",".join("?" * len(states))
        with self.conn() as c:
            return c.execute(f"UPDATE downloads SET state = 'pending', message = NULL, offer = NULL, sc_checked = NULL, yt_checked = NULL, updated_at = ? "
                             f"WHERE state IN ({marks})", (now(), *states)).rowcount

    def soundcloud_candidates(self, include_pending: bool = False) -> list[sqlite3.Row]:
        """Rows Soulseek gave up on (or never tried, if Soulseek is off) and SoundCloud hasn't tried."""
        states = ("not_found", "pending") if include_pending else ("not_found",)
        marks = ",".join("?" * len(states))
        with self.conn() as c:
            return c.execute(f"SELECT * FROM downloads WHERE state IN ({marks}) AND sc_checked IS NULL "
                             "ORDER BY id", states).fetchall()

    def youtube_candidates(self, soundcloud_on: bool, include_pending: bool = False) -> list[sqlite3.Row]:
        """Rows nothing else found, after SoundCloud had its turn (when it's on)."""
        states = ("not_found", "pending") if include_pending else ("not_found",)
        marks = ",".join("?" * len(states))
        after_sc = "AND sc_checked IS NOT NULL " if soundcloud_on else ""
        with self.conn() as c:
            return c.execute(f"SELECT * FROM downloads WHERE state IN ({marks}) AND yt_checked IS NULL "
                             f"{after_sc}ORDER BY id", states).fetchall()

    def download_counts(self) -> dict[str, int]:
        with self.conn() as c:
            return {r[0]: r[1] for r in c.execute("SELECT state, COUNT(*) FROM downloads GROUP BY state")}

    # --- library -------------------------------------------------------------
    def library_mtimes(self) -> dict[str, tuple[int, int]]:
        with self.conn() as c:
            return {r[0]: (r[1], r[2]) for r in c.execute("SELECT path, mtime, size FROM library_files")}

    def save_library_file(self, path: str, mtime: int, size: int, e, ext: str, good: bool, title_key: str) -> None:
        with self.conn() as c:
            c.execute("INSERT OR REPLACE INTO library_files (path, mtime, size, artist, title, mix, length_s, kbps, "
                      "ext, good, title_key) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (path, mtime, size, e.artist, e.title, e.mix, e.length_s, e.kbps, ext, int(good), title_key))

    def delete_library_files(self, paths: list[str]) -> None:
        with self.conn() as c:
            c.executemany("DELETE FROM library_files WHERE path = ?", [(p,) for p in paths])

    def rekey_library(self, key_fn) -> int:
        """Recompute every title_key from the stored title (after the matching rules change)."""
        with self.conn() as c:
            rows = c.execute("SELECT path, title FROM library_files").fetchall()
            c.executemany("UPDATE library_files SET title_key = ? WHERE path = ?",
                          [(key_fn(r[1] or ""), r[0]) for r in rows])
        return len(rows)

    def library_count(self) -> int:
        with self.conn() as c:
            return c.execute("SELECT COUNT(*) FROM library_files").fetchone()[0]

    def library_by_title(self, title_key: str) -> list[sqlite3.Row]:
        if not title_key:
            return []
        with self.conn() as c:
            return c.execute("SELECT * FROM library_files WHERE title_key = ?", (title_key,)).fetchall()

    def set_meta(self, key: str, value: str) -> None:
        with self.conn() as c:
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def app_settings(self) -> dict[str, str]:
        """Settings-page overrides (raw text); anything missing falls back to .env."""
        with self.conn() as c:
            return {r[0]: r[1] for r in c.execute("SELECT key, value FROM app_settings")}

    def save_app_settings(self, values: dict[str, str | None]) -> None:
        """None removes an override (back to the .env value)."""
        with self.conn() as c:
            for k, v in values.items():
                if v is None:
                    c.execute("DELETE FROM app_settings WHERE key = ?", (k,))
                else:
                    c.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)", (k, v))

    def meta(self, key: str) -> str | None:
        with self.conn() as c:
            r = c.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return r[0] if r else None

    # --- beatport ------------------------------------------------------------
    def beatport_match(self, track_key: str) -> sqlite3.Row | None:
        with self.conn() as c:
            return c.execute("SELECT * FROM beatport_matches WHERE track_key = ?", (track_key,)).fetchone()

    def save_beatport_match(self, track_key: str, t) -> None:
        """t is a beatport.BPTrack, or None when nothing matched."""
        with self.conn() as c:
            c.execute(
                "INSERT INTO beatport_matches (track_key, bp_id, name, mix, artists, length_s, bpm, musical_key, slug, "
                "label, genre, release, release_date, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (track_key) DO UPDATE SET "
                "bp_id = excluded.bp_id, name = excluded.name, mix = excluded.mix, artists = excluded.artists, "
                "length_s = excluded.length_s, bpm = excluded.bpm, musical_key = excluded.musical_key, "
                "slug = excluded.slug, label = excluded.label, genre = excluded.genre, release = excluded.release, "
                "release_date = excluded.release_date, checked_at = excluded.checked_at",
                (track_key, t and t.id, t and t.name, t and t.mix, t and ", ".join(t.artists),
                 t and t.length_s, t and t.bpm, t and t.key, t and t.slug, t and t.label, t and t.genre,
                 t and t.release, t and t.date, now()),
            )

    def beatport_matches(self) -> dict[str, sqlite3.Row]:
        with self.conn() as c:
            return {r["track_key"]: r for r in c.execute("SELECT * FROM beatport_matches")}

    def add_playlist_run(self, name: str) -> int:
        with self.conn() as c:
            return c.execute("INSERT INTO beatport_playlists (name, status, created_at) VALUES (?, 'running', ?)",
                             (name, now())).lastrowid

    def finish_playlist_run(self, run_id: int, status: str, bp_id: int | None = None, found: int = 0,
                            missing: int = 0, message: str = "") -> None:
        with self.conn() as c:
            c.execute("UPDATE beatport_playlists SET status = ?, bp_id = ?, found = ?, missing = ?, message = ? "
                      "WHERE id = ?", (status, bp_id, found, missing, message, run_id))

    def playlist_runs(self, n: int = 5) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("SELECT * FROM beatport_playlists ORDER BY id DESC LIMIT ?", (n,)).fetchall()

    def last_runs(self, n: int = 5) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute("SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?", (n,)).fetchall()
