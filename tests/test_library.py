import shutil
import subprocess
from datetime import date

import pytest

from app import library
from app.beatport import BPTrack
from app.db import DB
from app.parser import SetSummary, Track


def test_split_and_filename():
    assert library.split_mix("Eternity (Extended Mix)") == ("Eternity", "Extended Mix")
    assert library.split_mix("Hello (feat. Someone)") == ("Hello (feat. Someone)", None)
    assert library.from_filename("01 Anyma - Eternity (Extended Mix)") == ("Anyma", "Eternity (Extended Mix)")
    assert library.from_filename("Just A Title") == ("", "Just A Title")


def lib_row(artist, title, mix=None, length=420, kbps=1000, ext="flac", good=True, path="/library/1/x"):
    return {"artist": artist, "title": title, "mix": mix, "length_s": length, "kbps": kbps, "ext": ext,
            "good": int(good), "path": path}


def test_same_track_rules():
    st = library.same_track
    assert st(lib_row("Anyma", "Eternity", "Extended Mix"), "Anyma", "Eternity", "Extended Mix")
    assert st(lib_row("Anyma, Chris Avantgarde", "Eternity", "Original Mix"), "Anyma", "Eternity", None)
    assert not st(lib_row("Someone Else", "Eternity"), "Anyma", "Eternity", None)
    assert not st(lib_row("Anyma", "Eternity", "Joe Remix"), "Anyma", "Eternity", None)       # a remix
    assert st(lib_row("Anyma", "Eternity", "Joe Remix"), "Anyma", "Eternity", "Joe Remix")
    assert not st(lib_row("Anyma", "Eternity"), "Anyma", "Eternity", "Joe Remix")
    assert not st(lib_row("Anyma", "Eternity", "Radio Edit"), "Anyma", "Eternity", None)      # edit
    assert not st(lib_row("Anyma", "Eternity", length=180), "Anyma", "Eternity", None, ref_length=420)
    assert not st(lib_row("Mau P", "Doin' Alright", "Part 1"), "Mau P", "Doin' Alright", "Part 2")


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def ff(*a):
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *map(str, a)], check=True)


@needs_ffmpeg
def test_scan_and_mark_owned(tmp_path):
    root = tmp_path / "library" / "1"
    (root / "djtt" / "Anyma").mkdir(parents=True)
    (root / "_Serato_").mkdir()
    ff("-f", "lavfi", "-i", "sine=d=2", "-metadata", "artist=Anyma", "-metadata", "title=Eternity (Extended Mix)",
       root / "djtt" / "Anyma" / "eternity.flac")
    ff("-f", "lavfi", "-i", "sine=d=2", "-b:a", "128k", root / "djtt" / "05 Shared - Hit.mp3")  # no tags: name
    ff("-f", "lavfi", "-i", "sine=d=2", root / "_Serato_" / "ignored.flac")
    (root / "djtt" / "Anyma" / "eternity.serato-stems").write_bytes(b"stems")
    db = DB(tmp_path / "s.db")
    r = library.scan(db, [root])
    assert r["total"] == 2 and r["added"] == 2
    assert library.scan(db, [root])["added"] == 0  # incremental

    a = db.add_set(SetSummary("a", "u", "Set", date(2026, 12, 10), [], 3, 3), "dj:Anyma")
    db.save_tracks(a, [Track(1, "Anyma", "Eternity", "Extended Mix", None, False),
                       Track(2, "Shared", "Hit", None, None, False),
                       Track(3, "Nobody", "New", None, None, False)])
    db.queue_downloads(db.tracks_for([a]))
    # Beatport says the extended is 7 minutes; our 2 s test file would fail the length check
    db.save_beatport_match(db.track_key("Anyma", "Eternity", "Extended Mix"), None)
    assert library.mark_owned(db) == 1
    rows = {r["artist"]: r for r in db.downloads()}
    assert rows["Anyma"]["state"] == "owned" and "djtt/Anyma/eternity.flac" in rows["Anyma"]["message"]
    assert rows["Shared"]["state"] == "pending" and rows["Shared"]["message"].startswith("Upgrading")
    assert rows["Nobody"]["state"] == "pending" and not rows["Nobody"]["message"]

    (root / "djtt" / "Anyma" / "eternity.flac").unlink()
    assert library.scan(db, [root])["removed"] == 1


def test_length_check_uses_beatport(tmp_path):
    db = DB(tmp_path / "s.db")
    from types import SimpleNamespace
    e = SimpleNamespace(artist="Anyma", title="Eternity", mix="Extended Mix", length_s=200, kbps=1000)
    db.save_library_file("/library/1/a.flac", 1, 1, e, "flac", True, library._title_key("Eternity"))
    a = db.add_set(SetSummary("a", "u", "Set", date(2026, 12, 10), [], 1, 1), "dj:Anyma")
    db.save_tracks(a, [Track(1, "Anyma", "Eternity", "Extended Mix", None, False)])
    db.queue_downloads(db.tracks_for([a]))
    db.save_beatport_match(db.track_key("Anyma", "Eternity", "Extended Mix"),
                           BPTrack(1, "Eternity", "Extended Mix", ["Anyma"], 420, 124, "A Minor"))
    assert library.mark_owned(db) == 0  # library copy is 3+ minutes too short: an edit


def test_multi_artist_any_order():
    st = library.same_track
    for lib_artist in ("Gary Gritness, Kassian", "Kassian, Gary Gritness", "Kassian & Gary Gritness",
                       "Kassian x Gary Gritness", "Kassian"):
        assert st(lib_row(lib_artist, "Hollow"), "Gary Gritness, Kassian", "Hollow", None), lib_artist
    assert st(lib_row("Gary Gritness", "Hollow"), "Kassian feat. Gary Gritness", "Hollow", None)
    assert not st(lib_row("Somebody", "Hollow"), "Gary Gritness, Kassian", "Hollow", None)
    assert library.artists_of("A & B x C feat. D") == ["A", "B", "C", "D"]


def test_title_tag_with_artist_is_split(tmp_path):
    import shutil, subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    p = tmp_path / "x.flac"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=d=1",
                    "-metadata", "title=Gary Gritness, Kassian - Hollow (Extended Mix)", str(p)], check=True)
    e = library.read_file(p)
    assert (e.artist, e.title, e.mix) == ("Gary Gritness, Kassian", "Hollow", "Extended Mix")


def test_not_found_rows_checked_too(tmp_path):
    from types import SimpleNamespace
    db = DB(tmp_path / "s.db")
    e = SimpleNamespace(artist="Kassian, Gary Gritness", title="Hollow", mix=None, length_s=400, kbps=1000)
    db.save_library_file("/library/1/h.flac", 1, 1, e, "flac", True, library._title_key("Hollow"))
    a = db.add_set(SetSummary("a", "u", "Set", date(2026, 12, 10), [], 1, 1), "dj:X")
    db.save_tracks(a, [Track(1, "Gary Gritness, Kassian", "Hollow", None, None, False)])
    db.queue_downloads(db.tracks_for([a]))
    db.update_download(db.downloads()[0]["id"], state="not_found")
    assert library.mark_owned(db) == 1 and db.downloads()[0]["state"] == "owned"


def test_duplicated_feat_in_title():
    assert library._title_key("Hollow (feat. Bonn) (feat. Bonn)") == library._title_key("Hollow")
    assert library.split_mix("Hollow (feat. Bonn) (feat. Bonn) (Extended Mix)")[1] == "Extended Mix"
