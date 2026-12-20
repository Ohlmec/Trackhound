import json

import pytest

from app import beatport as bp
from app import bpimport, organizer
from app.db import DB

URL = "https://www.beatport.com/library/playlists/4242"

# Shape of a rendered playlist page: artwork link + title link per row, artist links, a header.
DOM = """<html><head><title>Friday Picks | Beatport</title></head><body>
<header><a href="/track/old-promo/1">Promo banner</a></header>
<h1>Friday Picks</h1>
<div class="rows">
 <div class="row">
  <a href="/track/eternity/111"><img src="a.jpg"></a>
  <div><a href="/track/eternity/111"><span>Eternity</span> <span>Extended Mix</span></a></div>
  <div><a href="/artist/anyma/1">Anyma</a>, <a href="/artist/chris-avantgarde/2">Chris Avantgarde</a></div>
  <a href="/label/afterlife/9">Afterlife</a>
 </div>
 <div class="row">
  <div><a href="/track/hit/222"><span>Hit</span> <span>Original Mix</span></a></div>
  <div><a href="/artist/shared/3">Shared</a></div>
 </div>
 <div class="row">
  <div><a href="/track/hit/222"><span>Hit</span></a></div>
 </div>
</div></body></html>"""


def api_track(tid, name, mix, artists, length_ms=420000):
    return {"id": tid, "name": name, "mix_name": mix, "artists": [{"name": a} for a in artists],
            "length_ms": length_ms, "bpm": 124, "key": {"name": "A Minor"}, "slug": name.lower(),
            "release": {"name": "EP", "label": {"name": "Afterlife"}}, "genre": {"name": "Melodic House & Techno"}}


def test_read_dom():
    name, tracks = bpimport.read_page(DOM)
    assert name == "Friday Picks"
    got = [(t["id"], t["title"], t["mix"], t["artists"]) for t in tracks]
    assert got == [(111, "Eternity", "Extended Mix", ["Anyma", "Chris Avantgarde"]),
                       (222, "Hit", "Original Mix", ["Shared"])]


def test_read_embedded_next_data():
    data = {"props": {"pageProps": {"dehydratedState": {"queries": [{"state": {"data": {"results": [
        {"track": api_track(111, "Eternity", "Extended Mix", ["Anyma"])}]}}}]}}}}
    html = DOM.replace("</body>", f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></body>')
    _, tracks = bpimport.read_page(html)
    t = next(t for t in tracks if t["id"] == 111)
    assert t["api"] and t["api"].length_s == 420 and t["api"].label == "Afterlife"


def test_import_merge_and_resolve(tmp_path):
    db = DB(tmp_path / "x.db")
    r = bpimport.import_page(db, URL + "?page=1", DOM)
    assert r["kind"] == "beatport" and r["added"] == 2 and r["tracks"] == 2
    s = db.get_set(r["set_id"])
    assert s["tl_id"] == "bp-playlist-4242" and s["title"] == "Beatport playlist - Friday Picks"
    assert organizer.set_folder(s["title"], s["found_via"]) == "Beatport playlist - Friday Picks"
    # page 2 adds to page 1, no duplicates
    page2 = DOM.replace("/track/eternity/111", "/track/new-one/333").replace("Eternity", "New One")
    r2 = bpimport.import_page(db, URL + "?page=2", page2)
    assert r2["set_id"] == r["set_id"] and r2["added"] == 1 and r2["tracks"] == 3

    class FakeBP:
        calls = []

        def track(self, tid):
            self.calls.append(tid)
            if tid == 1:
                raise bp.BeatportError("Beatport GET /catalog/tracks/1/ returned HTTP 500")
            if tid == 333:
                return None
            return bp.BPTrack.from_api(api_track(tid, {111: "Eternity", 222: "Hit"}[tid],
                                                 "Extended Mix" if tid == 111 else "Original Mix",
                                                 ["Anyma", "Chris Avantgarde"] if tid == 111 else ["Shared"]))

    assert bpimport.resolve(db, FakeBP(), r["set_id"]) == 2
    rows = {t["title"]: t for t in db.tracks_for([r["set_id"]])}
    assert rows["Eternity"]["duration_s"] == 420 and rows["Eternity"]["artist"] == "Anyma, Chris Avantgarde"
    m = db.beatport_match(db.track_key("Anyma, Chris Avantgarde", "Eternity", "Extended Mix"))
    assert m["bp_id"] == 111 and m["length_s"] == 420
    # queued downloads land in the playlist folder
    db.queue_downloads(db.tracks_for([r["set_id"]]))
    assert len(db.downloads("pending")) == 3


@pytest.mark.parametrize("url", ["https://evil.example/library/playlists/1", "http://www.beatport.com/x"])
def test_rejects_other_hosts(tmp_path, url):
    with pytest.raises(bpimport.BeatportImportError):
        bpimport.import_page(DB(tmp_path / "x.db"), url, DOM)


def test_empty_page(tmp_path):
    with pytest.raises(bpimport.BeatportImportError):
        bpimport.import_page(DB(tmp_path / "x.db"), URL, "<html><h1>Loading</h1></html>")
