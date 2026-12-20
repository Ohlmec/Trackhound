import os
from datetime import date

from app import organizer
from app.db import DB
from app.parser import SetSummary, Track


def _setup(tmp_path):
    db = DB(tmp_path / "s.db")
    a = db.add_set(SetSummary("a", "u", "Anyma @ Afterlife, Tulum", date(2026, 12, 10), [], 2, 2), "dj:Anyma")
    b = db.add_set(SetSummary("b", "u", "L3ni - Glitterbox: Radio/Show 493", date(2026, 12, 12), [], 2, 2), "genre:Disco")
    db.save_tracks(a, [Track(1, "Anyma", "Eternity", "Extended Mix", None, False), Track(2, "Shared", "Hit", None, None, False)])
    db.save_tracks(b, [Track(7, "Shared", "Hit", None, None, False)])
    db.queue_downloads(db.tracks_for([a, b]))
    return db, a, b


def _finish(db, artist, remote, music, content=b"audio"):
    row = next(r for r in db.downloads() if r["artist"] == artist)
    folder, name = remote.replace("\\", "/").split("/")[-2:]
    path = music / "complete" / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    db.update_download(row["id"], state="done", username="u", filename=remote)
    return path


def test_names():
    assert organizer.safe_name('AC/DC: "Live"? ') == "AC DC Live"
    assert organizer.set_folder("Anyma @ Afterlife, Tulum", "dj:Anyma") == "Anyma - Afterlife, Tulum"
    assert organizer.track_filename(3, "A", "B", "Extended Mix", "FLAC") == "03 A - B (Extended Mix).flac"


def test_files_into_set_folders(tmp_path):
    db, a, b = _setup(tmp_path)
    music = tmp_path / "music"
    src1 = _finish(db, "Anyma", "@@peer\\Music\\Anyma - Genesys\\01 Anyma - Eternity (Extended Mix).flac", music)
    src2 = _finish(db, "Shared", "Music/VA/Shared - Hit.mp3", music, b"x" * 10)
    assert organizer.organize(db, music) == 3
    c = music / "complete"
    f1 = c / "Anyma - Afterlife, Tulum" / "01 Anyma - Eternity (Extended Mix).flac"
    f2 = c / "Anyma - Afterlife, Tulum" / "02 Shared - Hit.mp3"
    f3 = c / "L3ni - Glitterbox Radio Show 493" / "07 Shared - Hit.mp3"
    assert f1.read_bytes() == b"audio" and not src1.exists() and not src1.parent.exists()
    assert f2.exists() and f3.exists() and os.stat(f2).st_ino == os.stat(f3).st_ino  # hard link
    assert not src2.exists()
    assert "In " in next(r for r in db.downloads() if r["artist"] == "Shared")["message"]
    assert organizer.organize(db, music) == 0  # idempotent
    m3u = c / "Anyma - Afterlife, Tulum" / "Anyma - Afterlife, Tulum.m3u8"
    assert m3u.read_text(encoding="utf-8") == (
        "#EXTM3U\n#EXTINF:-1,Anyma - Eternity (Extended Mix)\n01 Anyma - Eternity (Extended Mix).flac\n"
        "#EXTINF:-1,Shared - Hit\n02 Shared - Hit.mp3\n")
    assert (c / "L3ni - Glitterbox Radio Show 493" / "L3ni - Glitterbox Radio Show 493.m3u8").exists()


def test_new_set_gets_link_later(tmp_path):
    db, a, b = _setup(tmp_path)
    music = tmp_path / "music"
    _finish(db, "Shared", "Music/VA/Shared - Hit.mp3", music)
    organizer.organize(db, music)
    c2 = db.add_set(SetSummary("c", "u", "Folamour - Boiler Room", date(2026, 12, 14), [], 1, 1), "dj:Folamour")
    db.save_tracks(c2, [Track(4, "Shared", "Hit", None, None, False)])
    db.queue_downloads(db.tracks_for([c2]))
    assert organizer.organize(db, music) == 1
    assert (music / "complete" / "Folamour - Boiler Room" / "04 Shared - Hit.mp3").exists()


def test_missing_file_waits(tmp_path):
    db, a, b = _setup(tmp_path)
    row = next(r for r in db.downloads() if r["artist"] == "Anyma")
    db.update_download(row["id"], state="done", filename="Music/X/Anyma - Eternity.flac")
    (tmp_path / "music" / "complete").mkdir(parents=True)
    assert organizer.organize(db, tmp_path / "music") == 0


def test_remote_numbered_file_not_mistaken_for_filed(tmp_path):
    # A peer's "01 ..." file in its own folder must still be picked up
    db, a, b = _setup(tmp_path)
    music = tmp_path / "music"
    _finish(db, "Anyma", "Music/Anyma - Genesys/01 Anyma - Eternity (Extended Mix).flac", music)
    row = next(r for r in db.downloads() if r["artist"] == "Anyma")
    db.update_download(row["id"], filename="Music/Other/01 Anyma - Eternity (Extended Mix).flac")  # folder differs
    assert organizer.organize(db, music) == 1


def test_old_downloads_linked_to_sets(tmp_path):
    import sqlite3
    db, a, b = _setup(tmp_path)
    with sqlite3.connect(tmp_path / "s.db") as c:
        c.execute("DELETE FROM download_sets")
        c.execute("PRAGMA user_version = 1")
    db = DB(tmp_path / "s.db")
    row = next(r for r in db.downloads() if r["artist"] == "Shared")
    assert sorted((t["set_id"], t["position"]) for t in db.download_targets(row["id"])) == [(a, 2), (b, 7)]


def test_filed_files_get_owner_and_modes(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(organizer.os, "chown", lambda p, u, g: calls.append((str(p), u, g)))
    db, a, b = _setup(tmp_path)
    music = tmp_path / "music"
    _finish(db, "Anyma", "Music/Anyma - Genesys/Anyma - Eternity (Extended Mix).flac", music)
    organizer.organize(db, music, uid=1001, gid=100)
    f = music / "complete" / "Anyma - Afterlife, Tulum" / "01 Anyma - Eternity (Extended Mix).flac"
    assert (str(f), 1001, 100) in calls and (str(f.parent), 1001, 100) in calls
    assert oct(f.stat().st_mode & 0o777) == "0o664" and oct(f.parent.stat().st_mode & 0o777) == "0o775"


def test_filing_retags_with_beatport_data(tmp_path):
    from mutagen.flac import FLAC
    from app.beatport import BPTrack
    from tests.test_tagger import make_flac
    db, a, b = _setup(tmp_path)
    music = tmp_path / "music"
    src = _finish(db, "Anyma", "Music/G/Anyma - Eternity (Extended Mix).flac", music)
    make_flac(src)
    f = FLAC(src); f["COMMENT"] = "junk"; f.save()
    db.save_beatport_match(db.track_key("Anyma", "Eternity", "Extended Mix"),
                           BPTrack(2, "Eternity", "Extended Mix", ["Anyma"], 412, 124, "A Minor", "eternity",
                                   "Afterlife", "Melodic House & Techno", "Genesys II", "2026-11-20"))
    organizer.organize(db, music)
    f = FLAC(music / "complete" / "Anyma - Afterlife, Tulum" / "01 Anyma - Eternity (Extended Mix).flac")
    assert f["LABEL"] == ["Afterlife"] and f["BPM"] == ["124"] and "COMMENT" not in f
