import shutil
import subprocess
from datetime import date

import pytest

from app import downloader, organizer, quality
from app.db import DB
from app.parser import SetSummary, Track

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def ff(*args):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *map(str, args)], check=True)


@needs_ffmpeg
def test_cutoff_spots_transcodes(tmp_path):
    src = tmp_path / "real.flac"
    ff("-f", "lavfi", "-i", "anoisesrc=c=pink:r=44100:a=0.3:d=40", "-ac", "2", src)  # stereo: LAME low-passes 128k at ~16 kHz
    ff("-i", src, "-b:a", "128k", tmp_path / "m128.mp3")
    ff("-i", tmp_path / "m128.mp3", "-b:a", "320k", tmp_path / "fake320.mp3")
    ff("-i", tmp_path / "m128.mp3", tmp_path / "fake.flac")
    ff("-i", src, "-b:a", "320k", tmp_path / "real320.mp3")
    # gentle natural roll-off must not look like an encoder's brick wall
    ff("-i", src, "-af", "lowpass=f=6000,lowpass=f=6000", tmp_path / "soft.flac")
    j = lambda name, fmt: quality.judge(tmp_path / name, fmt)  # noqa: E731
    assert j("real.flac", "FLAC").status == "ok"
    assert j("soft.flac", "FLAC").status == "ok"
    assert j("real320.mp3", "MP3 320").status == "ok"
    v = j("fake.flac", "FLAC")
    assert v.status == "suspect" and 15 < v.cutoff_khz < 18 and "MP3" in v.note
    assert j("fake320.mp3", "MP3 320").status == "suspect"
    ff("-i", src, "-c:a", "aac", "-b:a", "256k", tmp_path / "real.m4a")
    ff("-i", src, "-q:a", "0", tmp_path / "v0.mp3")
    ff("-i", tmp_path / "m128.mp3", "-c:a", "aac", "-b:a", "256k", tmp_path / "fake.m4a")
    assert j("real.m4a", "AAC 256").status == "ok"
    assert j("v0.mp3", "MP3 245").status == "ok"
    assert j("fake.m4a", "AAC 256").status == "suspect"
    assert j("fake.m4a", "ALAC").status == "suspect"
    assert j("m128.mp3", "AAC 160 (SC stream)").status == "unknown"  # not claiming 320


@needs_ffmpeg
def test_silence_is_unknown(tmp_path):
    ff("-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "20", tmp_path / "s.flac")
    assert quality.judge(tmp_path / "s.flac", "FLAC").status == "unknown"


def _one(tmp_path):
    db = DB(tmp_path / "s.db")
    a = db.add_set(SetSummary("a", "u", "Anyma @ Afterlife", date(2026, 12, 10), [], 1, 1), "dj:Anyma")
    db.save_tracks(a, [Track(1, "Anyma", "Eternity", None, None, False)])
    db.queue_downloads(db.tracks_for([a]))
    return db, db.downloads()[0]["id"]


def _land(db, did, music, remote, user, content):
    folder, name = remote.split("/")[-2:]
    p = music / "complete" / folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    db.update_download(did, state="done", username=user, filename=remote, fmt="FLAC")


class Checker:
    """Judges by file content: b"fake" is suspect at 16 kHz, b"real" ok, b"meh" suspect at 16.2."""

    def __call__(self, path, fmt):
        data = path.read_bytes()
        if data == b"real":
            return quality.Verdict("ok", 22.0, "Checked: 22.0 kHz")
        k = 16.2 if data == b"meh" else 16.0
        return quality.Verdict("suspect", k, f"Suspect: FLAC cuts off at {k} kHz, likely made from an MP3")


def test_suspect_is_kept_and_replaced_by_better(tmp_path):
    db, did = _one(tmp_path)
    music = tmp_path / "music"
    _land(db, did, music, "Music/A/Anyma - Eternity.flac", "faker", b"fake")
    assert organizer.organize(db, music, retag=False, check=Checker()) == 1
    row = db.downloads()[0]
    filed = music / "complete" / "Anyma - Afterlife" / "01 Anyma - Eternity.flac"
    assert filed.read_bytes() == b"fake"  # kept meanwhile
    assert row["state"] == "pending" and row["quality"] == "suspect" and row["quality_retry"] == 1
    assert "faker" in row["skip_users"] and row["sc_checked"] == 1

    _land(db, did, music, "Other/B/Anyma - Eternity.flac", "gooduser", b"real")
    organizer.organize(db, music, retag=False, check=Checker())
    row = db.downloads()[0]
    assert filed.read_bytes() == b"real" and row["quality"] == "ok" and row["quality_retry"] == 2
    assert not (music / "complete" / "B").exists()
    assert organizer.organize(db, music, retag=False, check=Checker()) == 0  # settled


def test_suspect_kept_when_retry_is_no_better(tmp_path):
    db, did = _one(tmp_path)
    music = tmp_path / "music"
    _land(db, did, music, "Music/A/Anyma - Eternity.flac", "faker", b"fake")
    organizer.organize(db, music, retag=False, check=Checker())
    _land(db, did, music, "Other/B/Anyma - Eternity.flac", "alsofake", b"fake")
    organizer.organize(db, music, retag=False, check=Checker())
    row = db.downloads()[0]
    filed = music / "complete" / "Anyma - Afterlife" / "01 Anyma - Eternity.flac"
    assert filed.exists() and not (music / "complete" / "B").exists()
    assert row["state"] == "done" and row["quality_retry"] == 2 and "kept it" in row["message"]


def test_retry_finding_nothing_keeps_file(tmp_path):
    db, did = _one(tmp_path)
    music = tmp_path / "music"
    _land(db, did, music, "Music/A/Anyma - Eternity.flac", "faker", b"fake")
    organizer.organize(db, music, retag=False, check=Checker())

    class NoHits:
        def search(self, q, sleep=None):
            return []

    downloader.run(db, NoHits(), gap=0, sleep=lambda s: None)
    row = db.downloads()[0]
    assert row["state"] == "done" and row["quality_retry"] == 2 and "No better copy" in row["message"]
    assert db.soundcloud_candidates() == []  # a suspect FLAC beats a 128k stream
