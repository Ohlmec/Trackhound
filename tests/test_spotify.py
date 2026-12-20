import json

import pytest

from app import beatport as bp
from app import spotify
from app.db import DB

PL = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=abc"


def embed(name, tracks):
    data = {"props": {"pageProps": {"state": {"data": {"entity": {
        "type": "playlist", "name": name, "trackList": [
            {"uri": f"spotify:track:id{i}", "title": t, "subtitle": a, "duration": ms, "entityType": "track"}
            for i, (t, a, ms) in enumerate(tracks)]}}}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


def test_split_mix():
    assert spotify.split_mix("Ivory - Kevin de Vries Remix") == ("Ivory", "Kevin de Vries Remix")
    assert spotify.split_mix("Eternity - Extended Mix") == ("Eternity", "Extended Mix")
    assert spotify.split_mix("Say Less (Original Mix)") == ("Say Less", "Original Mix")
    assert spotify.split_mix("Blue - Da Ba Dee") == ("Blue - Da Ba Dee", None)
    assert spotify.split_mix("Around") == ("Around", None)


def test_import_page_and_merge(tmp_path):
    db = DB(tmp_path / "s.db")
    html = embed("Deep Picks", [("Ivory - Kevin de Vries Remix", "Folamour, Kevin de Vries", 401000),
                                ("Eternity", "Anyma", 300500)])
    r = spotify.import_page(db, PL, html)
    assert r["kind"] == "spotify" and r["tracks"] == 2 and r["added"] == 2 and not r["capped"]
    s = db.get_set(r["set_id"])
    assert s["title"] == "Spotify playlist - Deep Picks" and s["url"] == "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
    rows = db.tracks_for([r["set_id"]])
    assert (rows[0]["artist"], rows[0]["title"], rows[0]["mix"], rows[0]["duration_s"]) == \
        ("Folamour, Kevin de Vries", "Ivory", "Kevin de Vries Remix", 401)
    assert rows[1]["track_url"] == "https://open.spotify.com/track/id1"
    # Sending again adds nothing new.
    again = spotify.import_page(db, PL, html)
    assert again["set_id"] == r["set_id"] and again["added"] == 0 and again["tracks"] == 2


def test_import_page_errors(tmp_path):
    db = DB(tmp_path / "s.db")
    with pytest.raises(spotify.SpotifyImportError):
        spotify.import_page(db, "https://open.spotify.com/track/abc", embed("x", [("a", "b", 1000)]))
    with pytest.raises(spotify.SpotifyImportError):
        spotify.import_page(db, PL, "<html>login</html>")
    with pytest.raises(spotify.SpotifyImportError):
        spotify.import_page(db, "https://evil.example/playlist/x", embed("x", [("a", "b", 1000)]))


EXPORTIFY = (
    "Track URI,Track Name,Artist URI(s),Artist Name(s),Album Name,Track Duration (ms),ISRC\n"
    'spotify:track:aaa,Ivory - Kevin de Vries Remix,"spotify:artist:1,spotify:artist:2","Folamour,Kevin de Vries",Ivory,401000,X\n'
    "spotify:track:bbb,Eternity,spotify:artist:3,Anyma,Eternity,300500,Y\n"
    ",,,,,,\n"
)


def test_import_exportify_csv(tmp_path):
    db = DB(tmp_path / "s.db")
    r = spotify.import_csv(db, "Deep_Picks.csv", ("\ufeff" + EXPORTIFY).encode())
    assert r["title"] == "Spotify playlist - Deep Picks" and r["tracks"] == 2
    rows = db.tracks_for([r["set_id"]])
    assert rows[0]["artist"] == "Folamour, Kevin de Vries" and rows[0]["mix"] == "Kevin de Vries Remix"
    assert rows[1]["duration_s"] == 300 and rows[1]["track_url"] == "https://open.spotify.com/track/bbb"


def test_import_plain_csv(tmp_path):
    db = DB(tmp_path / "s.db")
    r = spotify.import_csv(db, "list.csv", b"Artist,Title,Album,Length\nAnyma,Eternity,,300\n")
    rows = db.tracks_for([r["set_id"]])
    assert (rows[0]["artist"], rows[0]["title"], rows[0]["duration_s"]) == ("Anyma", "Eternity", 300)
    with pytest.raises(spotify.SpotifyImportError):
        spotify.import_csv(db, "bad.csv", b"foo,bar\n1,2\n")


def T(i, name, mix, artists, length_ms):
    return bp.BPTrack.from_api({"id": i, "name": name, "slug": name.lower(), "mix_name": mix,
                                "artists": [{"name": a} for a in artists], "length_ms": length_ms,
                                "bpm": 124, "key": {"name": "A Minor"}})


class FakeBP:
    def __init__(self, catalog):
        self.catalog, self.queries = catalog, []

    def search_tracks(self, q, per_page=10):
        self.queries.append(q)
        if q.startswith("Broken"):
            raise bp.BeatportError("HTTP 500")
        return self.catalog.get(q.split()[0], [])


def test_resolve_uses_beatport_as_truth(tmp_path):
    db = DB(tmp_path / "s.db")
    html = embed("x", [("Eternity", "Anyma", 412000), ("Ivory - Kevin de Vries Remix", "Folamour", 401000),
                       ("Hit", "Broken", 200000), ("Nope", "Nobody", 200000)])
    r = spotify.import_page(db, PL, html)
    fake = FakeBP({
        "Anyma": [T(1, "Eternity", "Radio Edit", ["Anyma"], 200_000), T(2, "Eternity", "Extended Mix", ["Anyma"], 411_000)],
        "Folamour": [T(5, "Ivory", "Kevin de Vries Remix", ["Folamour", "Kevin de Vries"], 650_000)],
    })
    assert spotify.resolve(db, fake, r["set_id"]) == 1
    rows = db.tracks_for([r["set_id"]])
    # No mix on Spotify, but the length says it's the extended: Beatport's names win.
    assert (rows[0]["mix"], rows[0]["duration_s"]) == ("Extended Mix", 411)
    assert "beatport.com/track/" in rows[0]["track_url"]
    # Beatport's version is 4 minutes longer than what's on the playlist: keep Spotify's.
    assert rows[1]["mix"] == "Kevin de Vries Remix" and rows[1]["duration_s"] == 401
    assert rows[2]["title"] == "Hit" and rows[3]["title"] == "Nope"
    assert db.beatport_match(db.track_key("Anyma", "Eternity", "Extended Mix"))["bp_id"] == 2
