from datetime import date
from pathlib import Path

import pytest

from app.parser import ChallengeError, parse_set_list, parse_tracklist, split_title

FIX = Path(__file__).parent / "fixtures"


def read(name):
    return (FIX / name).read_text(encoding="utf-8")


def test_set_list():
    sets = parse_set_list(read("dj_page.html"))
    assert len(sets) == 2
    a, b = sets
    assert a.tl_id == "jh7wjf1"
    assert a.url == "https://www.1001tracklists.com/tracklist/jh7wjf1/anyma-wanderlust-paris-france-2026-12-12.html"
    assert a.title == "Anyma @ Wanderlust Paris, France"
    assert a.set_date == date(2026, 12, 12)
    assert a.genres == ["Melodic House/Techno"]
    assert (a.tracks_ided, a.tracks_total) == (13, 16)
    assert (b.tracks_ided, b.tracks_total) == (37, 37)  # "all/37"
    assert b.genres == ["Melodic House/Techno", "Progressive House"]
    assert b.play_time == "53m"


def test_tracklist():
    d = parse_tracklist(read("tracklist_page.html"))
    assert d.title == "Anyma @ Wanderlust Paris, France 2026-12-12"
    t = d.tracks
    assert len(t) == 5
    assert (t[0].artist, t[0].title, t[0].is_id) == ("Cassian", "ID", True)
    assert (t[1].artist, t[1].title, t[1].mix, t[1].label) == ("SLVR", "Say Less", None, "ÆDEN")
    assert t[1].cue == "12:30" and t[1].duration_s == 252 and t[1].genre == "Techno"
    assert t[1].track_url == "https://www.1001tracklists.com/track/cpm1jg7p/slvr-say-less/index.html"
    assert (t[2].artist, t[2].title, t[2].mix) == ("Noir & Haze", "Around", "Seth Hills & Victor Garde Remix")
    assert t[2].label == "DIRTY STUFF"
    assert t[3].is_id and t[3].artist == "ID"
    assert (t[4].artist, t[4].title, t[4].mix) == ("Eric Prydz vs. Pink Floyd", "Proper Education", "KAF3R Remix")


def test_challenge_detected():
    with pytest.raises(ChallengeError):
        parse_set_list(read("challenge_page.html"))


@pytest.mark.parametrize("raw,expected", [
    ("Around (Seth Hills Remix)", ("Around", "Seth Hills Remix")),
    ("Say Less", ("Say Less", None)),
    ("Strobe (Extended Mix)", ("Strobe", "Extended Mix")),
    ("Song (feat. Someone)", ("Song (feat. Someone)", None)),
])
def test_split_title(raw, expected):
    assert split_title(raw) == expected


def test_1001_captcha_detected():
    with pytest.raises(ChallengeError):
        parse_set_list(read("captcha_1001.html"))
    with pytest.raises(ChallengeError):
        parse_tracklist(read("captcha_1001.html"))
