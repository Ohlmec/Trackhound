from pathlib import Path

import pytest

from app import exports, importer
from app.db import DB
from app.parser import ChallengeError

FIX = Path(__file__).parent / "fixtures"
TL_URL = "https://www.1001tracklists.com/tracklist/jh7wjf1/anyma-wanderlust-paris-france-2026-12-12.html"


def test_import_tracklist(tmp_path):
    db = DB(tmp_path / "x.db")
    r = importer.import_page(db, TL_URL + "?ref=x", (FIX / "tracklist_page.html").read_text(encoding="utf-8"))
    assert r["kind"] == "tracklist" and r["tracks"] == 5
    s = db.get_set(r["set_id"])
    assert s["tl_id"] == "jh7wjf1"
    assert s["title"] == "Anyma @ Wanderlust Paris, France"
    assert s["set_date"] == "2026-12-12"
    assert s["genres"] == "Melodic House Techno"
    assert s["url"] == TL_URL
    assert s["tracks_fetched_at"]

    rows = db.tracks_for([r["set_id"]])
    slsk = exports.soulseek_csv(rows).splitlines()
    assert slsk[0] == "Artist,Title,Album,Length"
    assert "Noir & Haze,Around (Seth Hills & Victor Garde Remix),," in slsk
    assert not any(line.startswith("ID,") for line in slsk)
    assert "beatport.com/search?q=SLVR+Say+Less" in exports.full_csv(rows)


def test_import_list_then_tracklist_fills_pending(tmp_path):
    db = DB(tmp_path / "x.db")
    r = importer.import_page(db, "https://www.1001tracklists.com/artist/anyma/tracklists.html",
                             (FIX / "dj_page.html").read_text(encoding="utf-8"), lookback_days=100000)
    assert (r["listed"], r["added"]) == (2, 2)
    assert len(db.sets_missing_tracks()) == 2
    importer.import_page(db, TL_URL, (FIX / "tracklist_page.html").read_text(encoding="utf-8"))
    assert len(db.sets_missing_tracks()) == 1


@pytest.mark.parametrize("url", [
    "https://evil.example/tracklist/x/y.html",
    "http://www.1001tracklists.com/tracklist/x/y.html",
    "https://www.1001tracklists.com/user/someone/index.html",
])
def test_import_rejects(tmp_path, url):
    with pytest.raises(importer.ImportError_):
        importer.import_page(DB(tmp_path / "x.db"), url, "<html></html>")


def test_import_captcha(tmp_path):
    with pytest.raises(ChallengeError):
        importer.import_page(DB(tmp_path / "x.db"), TL_URL, (FIX / "captcha_1001.html").read_text())
