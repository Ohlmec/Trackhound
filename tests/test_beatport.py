import json
import time
import urllib.parse

from app import beatport as bp
from app import downloader, playlists
from app import slskd as sk
from app.db import DB


def T(i, name, mix, artists, length_ms=420_000, bpm=124):
    return {"id": i, "name": name, "slug": name.lower(), "mix_name": mix, "artists": [{"name": a} for a in artists],
            "length_ms": length_ms, "bpm": bpm, "key": {"name": "A Minor"}}


CATALOG = {
    "anyma eternity": [T(1, "Eternity", "Radio Edit", ["Anyma"], 200_000),
                       T(2, "Eternity", "Extended Mix", ["Anyma"], 412_000),
                       T(3, "Eternity", "Original Mix", ["Anyma"], 380_000),
                       T(4, "Eternity", "Someone Remix", ["Anyma"])],
    "folamour ivory kevin de vries": [T(5, "Ivory", "Kevin de Vries Remix", ["Folamour", "Kevin de Vries"]),
                                      T(6, "Ivory", "Original Mix", ["Folamour"])],
}


class FakeBeatport:
    def __init__(self, expire_after=600):
        self.calls, self.playlists, self.expire_after = [], {}, expire_after
        self.logged_in = False

    def __call__(self, method, url, headers, data):
        u = urllib.parse.urlparse(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        self.calls.append((method, u.path, q, headers.get("Authorization")))
        body = json.loads(data) if data else None
        ok = lambda d, status=200: bp.Response(status, {}, json.dumps(d).encode())  # noqa: E731
        if u.path == "/v4/docs/":
            return bp.Response(200, {}, b'<script src="/static/js/main.abc.js"></script>')
        if u.path == "/static/js/main.abc.js":
            return bp.Response(200, {}, b"var x={API_CLIENT_ID: 'cid123',Y:1}")
        if u.path == "/v4/auth/login/":
            if body == {"username": "throwaway", "password": "pw"}:
                self.logged_in = True
                return ok({"username": "throwaway", "email": "t@example.com"})
            return ok({"detail": "bad"}, 400)
        if u.path == "/v4/auth/o/authorize/":
            assert self.logged_in and q["client_id"] == "cid123"
            return bp.Response(302, {"Location": "/v4/auth/o/post-message/?code=CODE9"}, b"")
        if u.path == "/v4/auth/o/token/":
            assert q.get("code") == "CODE9" or q.get("refresh_token") == "R1"
            return ok({"access_token": "A1", "refresh_token": "R1", "expires_in": self.expire_after})
        assert headers.get("Authorization") == "Bearer A1", url
        if u.path == "/v4/catalog/search/":
            return ok({"tracks": CATALOG.get(q["q"].lower(), [])})
        if u.path.startswith("/v4/catalog/tracks/"):
            tid = int(u.path.split("/")[4])
            hit = next((t for ts in CATALOG.values() for t in ts if t["id"] == tid), None)
            return ok(hit) if hit else ok({"detail": "Not found"}, 404)
        if u.path == "/v4/my/playlists/" and method == "POST":
            pid = 900 + len(self.playlists)
            self.playlists[pid] = {"name": body["name"], "tracks": []}
            return ok({"id": pid, "name": body["name"]}, 201)
        if u.path.startswith("/v4/my/playlists/") and u.path.endswith("/tracks/bulk/"):
            pid = int(u.path.split("/")[4])
            self.playlists[pid]["tracks"] += body["track_ids"]
            return ok({}, 201)
        raise AssertionError(f"unexpected {method} {url}")


def client(tmp_path, fake, **kw):
    return bp.Beatport("throwaway", "pw", tmp_path / "tok.json", transport=fake, gap=0, sleep=lambda s: None, **kw)


def test_login_flow_and_token_cache(tmp_path):
    fake = FakeBeatport()
    c = client(tmp_path, fake)
    assert [t.id for t in c.search_tracks("anyma eternity")] == [1, 2, 3, 4]
    paths = [p for _, p, _, _ in fake.calls]
    assert paths[:5] == ["/v4/docs/", "/static/js/main.abc.js", "/v4/auth/login/", "/v4/auth/o/authorize/", "/v4/auth/o/token/"]
    assert json.loads((tmp_path / "tok.json").read_text())["access_token"] == "A1"
    # New client reuses the saved token: no login
    fake2 = FakeBeatport()
    c2 = client(tmp_path, fake2, client_id="cid123")
    c2.search_tracks("anyma eternity")
    assert [p for _, p, _, _ in fake2.calls] == ["/v4/catalog/search/"]


def test_expired_token_refreshes(tmp_path):
    (tmp_path / "tok.json").write_text(json.dumps({"access_token": "OLD", "refresh_token": "R1",
                                                   "expires_at": time.time() - 5}))
    fake = FakeBeatport()
    client(tmp_path, fake, client_id="cid123").search_tracks("anyma eternity")
    assert [(p, q.get("grant_type")) for _, p, q, _ in fake.calls][:1] == [("/v4/auth/o/token/", "refresh_token")]


def test_bad_login_message(tmp_path):
    c = bp.Beatport("throwaway", "nope", tmp_path / "t.json", transport=FakeBeatport(), gap=0, sleep=lambda s: None)
    try:
        c.search_tracks("x")
        raise AssertionError("should fail")
    except bp.BeatportError as e:
        assert "login failed" in str(e)


def test_match_rules():
    cands = [bp.BPTrack.from_api(t) for t in CATALOG["anyma eternity"]]
    assert bp.match(cands, "Anyma", "Eternity", None).id == 2          # extended preferred
    assert bp.match(cands, "Anyma", "Eternity", "Original Mix").id == 3
    assert bp.match(cands, "Anyma", "Eternity", "Kevin de Vries Remix") is None
    assert bp.match(cands, "Someone Else", "Eternity", None) is None
    assert bp.match(cands, "Anyma feat. X", "Eternity (feat. X)", None).id == 2
    cands = [bp.BPTrack.from_api(t) for t in CATALOG["folamour ivory kevin de vries"]]
    assert bp.match(cands, "Folamour", "Ivory", "Kevin de Vries Remix").id == 5
    assert bp.query_for("Folamour", "Ivory", "Kevin de Vries Remix") == "Folamour Ivory kevin de vries"


def test_match_needs_the_whole_artist_name():
    t = bp.BPTrack(1, "With You", "Extended Mix", ["X-Cess!"], 354, 145, None)
    assert bp.match([t], "X CLUB. & Megra", "With You", None) is None
    assert bp.match([t], "X-Cess!", "With You", None) is t


def _rows():
    mk = lambda a, t, m, i=0: {"artist": a, "title": t, "mix": m, "is_id": i, "set_title": "Set"}  # noqa: E731
    return [mk("Anyma", "Eternity", None), mk("Folamour", "Ivory", "Kevin de Vries Remix"),
            mk("Nobody", "Unknown Song", None), mk("ID", "ID", None, 1), mk("Anyma", "Eternity", None)]


def test_build_playlist(tmp_path):
    db = DB(tmp_path / "s.db")
    fake = FakeBeatport()
    c = client(tmp_path, fake)
    run = playlists.build(db, c, _rows(), "Trackhound picks 2026-12-20")
    r = db.playlist_runs(1)[0]
    assert r["id"] == run and (r["status"], r["found"], r["missing"], r["bp_id"]) == ("done", 2, 1, 900)
    assert fake.playlists[900] == {"name": "Trackhound picks 2026-12-20", "tracks": [2, 5]}
    m = db.beatport_match(db.track_key("Anyma", "Eternity", None))
    assert (m["bp_id"], m["length_s"], m["bpm"], m["musical_key"]) == (2, 412, 124, "A Minor")
    assert db.beatport_match(db.track_key("Nobody", "Unknown Song", None))["bp_id"] is None


def test_build_playlist_error_recorded(tmp_path):
    db = DB(tmp_path / "s.db")
    c = bp.Beatport("throwaway", "wrong", tmp_path / "t.json", transport=FakeBeatport(), gap=0, sleep=lambda s: None)
    playlists.build(db, c, _rows(), "x")
    r = db.playlist_runs(1)[0]
    assert r["status"] == "error" and "login failed" in r["message"]


def test_beatport_length_feeds_soulseek(tmp_path):
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Anyma", "title": "Eternity", "mix": None, "is_id": 0, "set_title": "S"}])
    db.save_beatport_match(db.track_key("Anyma", "Eternity", None),
                           bp.BPTrack(2, "Eternity", "Extended Mix", ["Anyma"], 412, 124, None))
    files = [{"filename": "Anyma - Eternity.flac", "size": 30_000_000, "extension": "flac", "length": 300},
             {"filename": "Anyma - Eternity (Extended Mix).flac", "size": 45_000_000, "extension": "flac", "length": 410}]

    class S:
        enq = []

        def search(self, q, sleep=None):
            return [{"username": "u", "files": files, "hasFreeUploadSlot": True}]

        def enqueue(self, user, name, size):
            S.enq.append(name)

    downloader.run(db, S(), gap=0, sleep=lambda s: None)
    assert S.enq == ["Anyma - Eternity (Extended Mix).flac"]
    assert db.downloads()[0]["state"] == "queued"


def test_length_lookup_used_when_not_cached(tmp_path):
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Anyma", "title": "Eternity", "mix": None, "is_id": 0, "set_title": "S"}])
    seen = []

    class S:
        def search(self, q, sleep=None):
            return [{"username": "u", "hasFreeUploadSlot": True, "files": [
                {"filename": "Anyma - Eternity.flac", "size": 30_000_000, "extension": "flac", "length": 300}]}]

        def enqueue(self, *a):
            seen.append(a)

    downloader.run(db, S(), gap=0, sleep=lambda s: None, length_for=lambda row: 412, versions="strict")
    assert not seen and db.downloads()[0]["state"] == "not_found"  # 300 s file is an edit
    assert "length differs from Beatport" in db.downloads()[0]["message"]


def test_other_version_taken_when_nothing_matches_length(tmp_path):
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Swedish House Mafia ft. John Martin", "title": "Don't You Worry Child",
                         "mix": None, "is_id": 0, "set_title": "S"}])
    seen = []

    class S:
        def search(self, q, sleep=None):
            return [{"username": "u", "hasFreeUploadSlot": True, "files": [
                {"filename": "SHM\\Swedish House Mafia - Don't You Worry Child (Radio Edit).flac",
                 "size": 30_000_000, "extension": "flac", "length": 212},
                {"filename": "SHM\\Swedish House Mafia - Don't You Worry Child.flac",
                 "size": 30_000_000, "extension": "flac", "length": 213},
                {"filename": "SHM\\Swedish House Mafia - Don't You Worry Child (Remix).flac",
                 "size": 30_000_000, "extension": "flac", "length": 400}]}]

        def enqueue(self, *a):
            seen.append(a)

    downloader.run(db, S(), gap=0, sleep=lambda s: None, length_for=lambda row: 403, versions="any")
    row = db.downloads()[0]
    assert row["state"] == "queued" and seen[0][1].endswith("Child.flac")
    assert "other version, 3:33 vs Beatport 6:43" in row["message"]


def test_other_version_held_for_review_then_approved(tmp_path, monkeypatch):
    import json
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Swedish House Mafia", "title": "Don't You Worry Child",
                         "mix": None, "is_id": 0, "set_title": "S"}])
    seen = []

    class S:
        def search(self, q, sleep=None):
            return [{"username": "u", "hasFreeUploadSlot": True, "files": [
                {"filename": "SHM\\Swedish House Mafia - Don't You Worry Child.flac",
                 "size": 30_000_000, "extension": "flac", "length": 213}]}]

        def enqueue(self, *a):
            seen.append(a)

    downloader.run(db, S(), gap=0, sleep=lambda s: None, length_for=lambda row: 403)  # default: ask
    row = db.downloads()[0]
    assert not seen and row["state"] == "review" and "Needs your OK" in row["message"]
    offer = json.loads(row["offer"])
    assert (offer["source"], offer["username"], offer["length"], offer["ref"]) == ("soulseek", "u", 213, 403)
    assert db.review_count() == 1

    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "slskd_client", lambda: S())
    monkeypatch.setattr(main, "start_download_thread", lambda: False)
    page = TestClient(main.app).get("/downloads")
    assert "Needs your OK" in page.text and "3:33" in page.text and "6:43" in page.text
    TestClient(main.app).post("/downloads/review", data={"one": f"approve:{row['id']}"})
    row = db.downloads()[0]
    assert row["state"] == "queued" and row["version_ok"] == 1 and seen
    # Once OK'd, a re-search (peer gone) takes the other version without asking again.
    db.update_download(row["id"], state="pending")
    downloader.run(db, S(), gap=0, sleep=lambda s: None, length_for=lambda row: 403)
    assert db.downloads()[0]["state"] == "queued"


def test_other_version_rejected_goes_to_fallbacks(tmp_path, monkeypatch):
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "A", "title": "Song Name", "mix": None, "is_id": 0, "set_title": "S"}])
    rid = db.downloads()[0]["id"]
    db.update_download(rid, state="review", offer='{"source": "soulseek", "username": "u", "filename": "x", "size": 1}')
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "start_download_thread", lambda: False)
    TestClient(main.app).post("/downloads/review", data={"action": "reject", "ids": [str(rid)]})
    row = db.downloads()[0]
    assert (row["state"], row["version_ok"], row["offer"]) == ("not_found", 0, None)
    assert row["id"] in [r["id"] for r in db.soundcloud_candidates()]


def test_match_only_and_links(tmp_path):
    db = DB(tmp_path / "s.db")
    fake = FakeBeatport()
    rows = [{**r, "set_title": "Set"} for r in _rows()]
    rows.insert(0, rows.pop(1))  # Folamour first: links keep set order
    assert playlists.match_only(db, client(tmp_path, fake), rows) == (2, 1)
    assert fake.playlists == {}  # nothing created
    assert [x["url"] for x in playlists.links(db, rows)] == [
        "https://www.beatport.com/track/ivory/5", "https://www.beatport.com/track/eternity/2"]


def test_old_db_gets_slug_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE beatport_matches (track_key TEXT PRIMARY KEY, bp_id INTEGER, name TEXT, mix TEXT, "
                  "artists TEXT, length_s INTEGER, bpm INTEGER, musical_key TEXT, checked_at TEXT NOT NULL)")
    db = DB(path)
    db.save_beatport_match("k", bp.BPTrack(7, "X", None, ["A"], 300, 120, None, "x"))
    assert db.beatport_match("k")["slug"] == "x"
    assert bp.track_url(7, None) == "https://www.beatport.com/track/track/7"


def test_part_numbers_must_match():
    # Live bug (L3ni Glitterbox 493): "Part 2" matched Beatport 29016164, which is Part 1.
    part1 = bp.BPTrack(29016164, "Doin' Alright (Part 1)", "Original Mix", ["Artist"], 400, 120, None)
    part2 = bp.BPTrack(29016165, "Doin' Alright (Part 2)", "Original Mix", ["Artist"], 410, 120, None)
    mix_style = bp.BPTrack(3, "Doin' Alright", "Pt. II", ["Artist"], 410, 120, None)
    assert bp.match([part1], "Artist", "Doin' Alright (Part 2)", None) is None
    assert bp.match([part1, part2], "Artist", "Doin' Alright (Part 2)", None).id == 29016165
    assert bp.match([part1, mix_style], "Artist", "Doin' Alright", "Part 2").id == 3
    assert bp.match([part1, part2], "Artist", "Doin' Alright", None) is None  # plain title, only parts exist


def test_part_fix_clears_cached_matches(tmp_path):
    import sqlite3
    db = DB(tmp_path / "s.db")
    with sqlite3.connect(tmp_path / "s.db") as c:
        c.execute("PRAGMA user_version = 0")  # a DB from before the fix
    bad = db.track_key("Artist", "Doin' Alright (Part 2)", None)
    good = db.track_key("Anyma", "Eternity", None)
    for k in (bad, good):
        db.save_beatport_match(k, bp.BPTrack(1, "x", None, ["a"], 1, 1, None))
    db = DB(tmp_path / "s.db")
    assert db.beatport_match(bad) is None and db.beatport_match(good) is not None
    db.save_beatport_match(bad, bp.BPTrack(2, "x", None, ["a"], 1, 1, None))
    db = DB(tmp_path / "s.db")  # only clears once
    assert db.beatport_match(bad) is not None


def test_track_by_id(tmp_path):
    c = client(tmp_path, FakeBeatport())
    t = c.track(1)
    assert t and t.id == 1 and t.name
    assert c.track(999999) is None
