import json

from app import downloader
from app import slskd as sk
from app.db import DB


def f(name, size=40_000_000, ext=None, bitRate=None, length=420, locked=False):
    return {"filename": name, "size": size, "extension": ext or name.rsplit(".", 1)[-1],
            "bitRate": bitRate, "length": length, "isLocked": locked}


def resp(user, files, free=True, queue=0, speed=1_000_000):
    return {"username": user, "files": files, "hasFreeUploadSlot": free, "queueLength": queue, "uploadSpeed": speed}


def test_query_and_keywords():
    assert sk.mix_keywords("Kevin de Vries Remix") == ["kevin", "de", "vries"]
    assert sk.mix_keywords("Extended Mix") == []
    assert sk.first_artist("Adriatique & Marino Canal feat. X") == "Adriatique"
    assert sk.query_for("Röyksopp", "What Else Is There? (feat. Karin)", "Trentemøller Remix") == \
        "royksopp what else is there trentemoller"
    assert sk.query_for("Anyma", "Eternity", "Extended Mix") == "anyma eternity"


def test_choose_prefers_flac_then_mp3_320():
    responses = [
        resp("lowmp3", [f("Music\\Anyma - Eternity (Extended Mix).mp3", bitRate=192)]),
        resp("mp3", [f("Music\\Anyma - Eternity (Extended Mix).mp3", size=17_000_000, bitRate=320)]),
        resp("flac", [f("Music/Anyma/Anyma - Eternity (Extended Mix).flac")], free=False, queue=5),
    ]
    best = sk.choose(responses, "Anyma", "Eternity", "Extended Mix")
    assert (best.username, best.fmt) == ("flac", "FLAC")
    best = sk.choose(responses[:2], "Anyma", "Eternity", "Extended Mix")
    assert (best.username, best.fmt) == ("mp3", "MP3 320")
    assert sk.choose(responses[:1], "Anyma", "Eternity", "Extended Mix") is None


def test_mp3_bitrate_estimated_from_size():
    r = [resp("u", [f("Anyma - Eternity.mp3", size=16_800_000, length=420)])]  # 320 kbps
    assert sk.choose(r, "Anyma", "Eternity", None).fmt == "MP3 320"
    r = [resp("u", [f("Anyma - Eternity.mp3", size=10_000_000, length=420)])]  # ~190 kbps
    assert sk.choose(r, "Anyma", "Eternity", None) is None


def test_choose_rejects_wrong_versions():
    files = [
        f("Folamour - Ivory.flac", locked=True),
        f("Folamour - Ivory (Radio Edit).flac", length=200),
        f("Folamour - Ivory (Someone Remix).flac"),
        f("Folamour - Ivory.flac", length=60),  # preview snippet
        f("Other Artist - Ivory.flac"),
    ]
    assert sk.choose([resp("u", files)], "Folamour", "Ivory", None) is None
    files.append(f("Folamour - Ivory (Original Mix).flac"))
    assert sk.choose([resp("u", files)], "Folamour", "Ivory", None).filename.endswith("(Original Mix).flac")
    # Wanted remix must be the right one
    r = [resp("u", [f("Folamour - Ivory (Someone Remix).flac"), f("Folamour - Ivory (Kevin de Vries Remix).flac")])]
    assert "Kevin de Vries" in sk.choose(r, "Folamour", "Ivory", "Kevin de Vries Remix").filename
    # Reference length rejects edits when known
    r = [resp("u", [f("Folamour - Ivory.flac", length=300)])]
    assert sk.choose(r, "Folamour", "Ivory", None, ref_length=420) is None
    assert sk.choose(r, "Folamour", "Ivory", None, ref_length=305) is not None


def test_choose_skips_users_and_ranks_slots():
    files = [f("Anyma - Eternity.flac")]
    r = [resp("busy", files, free=False, queue=40), resp("free", files)]
    assert sk.choose(r, "Anyma", "Eternity", None).username == "free"
    assert sk.choose(r, "Anyma", "Eternity", None, skip_users={"free"}).username == "busy"


def test_transfer_outcome():
    assert sk.transfer_outcome("Completed, Succeeded") == "done"
    assert sk.transfer_outcome("Completed, Rejected") == "failed"
    assert sk.transfer_outcome("Queued, Remotely") is None


class FakeServer:
    """Answers slskd and gluetun API calls through the opener hook."""

    def __init__(self, responses=None, port=41234, listen=50300):
        self.responses, self.port, self.listen = responses or [], port, listen
        self.calls, self.enqueued, self.transfers = [], [], []

    def __call__(self, req, timeout):
        path = req.full_url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path.split("?")[0]
        body = json.loads(req.data) if req.data else None
        self.calls.append((req.get_method(), path, body, req.get_header("X-api-key")))
        m = req.get_method()
        if path == "/v1/portforward":
            return json.dumps({"port": self.port}).encode()
        if path == "/api/v0/options" and m == "GET":
            return json.dumps({"soulseek": {"listenPort": self.listen}}).encode()
        if path == "/api/v0/options" and m == "PATCH":
            self.listen = body["soulseek"]["listenPort"]
            return b""
        if path == "/api/v0/searches" and m == "POST":
            return json.dumps({"id": body["id"], "isComplete": False}).encode()
        if path.startswith("/api/v0/searches/") and path.endswith("/responses"):
            return json.dumps(self.responses).encode()
        if path.startswith("/api/v0/searches/"):
            return json.dumps({"isComplete": True}).encode() if m == "GET" else b""
        if path.startswith("/api/v0/transfers/downloads/") and m == "POST":
            self.enqueued.append((path.rsplit("/", 1)[1], body))
            return b""
        if path == "/api/v0/transfers/downloads/":
            return json.dumps(self.transfers).encode()
        raise AssertionError(f"unexpected {m} {path}")


def test_sync_port():
    srv = FakeServer()
    g, s = sk.Gluetun("http://gluetun:8000", "gk", opener=srv), sk.Slskd("http://gluetun:5030", "sk", opener=srv)
    assert sk.sync_port(g, s) == "listen port set to 41234"
    assert srv.listen == 41234
    assert sk.sync_port(g, s) == "port 41234 already set"
    assert ("GET", "/v1/portforward", None, "gk") in srv.calls


def _db_with_track(tmp_path, artist="Anyma", title="Eternity", mix="Extended Mix"):
    db = DB(tmp_path / "s.db")
    rows = [{"artist": artist, "title": title, "mix": mix, "is_id": 0, "set_title": "Anyma @ Afterlife"},
            {"artist": "ID", "title": "ID", "mix": None, "is_id": 1, "set_title": "Anyma @ Afterlife"}]
    assert db.queue_downloads(rows) == 1
    assert db.queue_downloads(rows) == 0  # deduped
    return db


def test_worker_queues_and_refreshes(tmp_path):
    db = _db_with_track(tmp_path)
    name = "Music\\Anyma - Eternity (Extended Mix).flac"
    srv = FakeServer([resp("peer1", [f(name)])])
    client = sk.Slskd("http://gluetun:5030", "sk", opener=srv)
    assert downloader.run(db, client, gap=0, sleep=lambda s: None) == 1
    row = db.downloads()[0]
    assert (row["state"], row["username"], row["fmt"]) == ("queued", "peer1", "FLAC")
    assert srv.enqueued == [("peer1", [{"filename": name, "size": 40_000_000}])]

    srv.transfers = [{"username": "peer1", "directories": [{"files": [
        {"username": "peer1", "filename": name, "state": "InProgress", "percentComplete": 42.0}]}]}]
    downloader.refresh(db, client)
    assert db.downloads()[0]["percent"] == 42.0
    srv.transfers[0]["directories"][0]["files"][0]["state"] = "Completed, Rejected"
    downloader.refresh(db, client)
    row = db.downloads()[0]
    assert row["state"] == "pending" and row["skip_users"] == "peer1"
    # Next pass skips peer1, finds nothing else, so it's not found
    downloader.run(db, client, gap=0, sleep=lambda s: None)
    assert db.downloads()[0]["state"] == "not_found"
    assert db.retry_downloads() == 1 and db.downloads()[0]["state"] == "pending"


def test_worker_handles_slskd_down(tmp_path):
    db = _db_with_track(tmp_path)

    def down(req, timeout):
        raise OSError("connection refused")

    downloader.run(db, sk.Slskd("http://gluetun:5030", "sk", opener=down), gap=0, sleep=lambda s: None)
    row = db.downloads()[0]
    assert row["state"] == "error" and "connection refused" in row["message"]


def test_part_numbers_soulseek():
    r = [resp("u", [f("Artist - Doin' Alright (Part 1).flac"), f("Artist - Doin' Alright Pt. 2.flac")])]
    assert "Pt. 2" in sk.choose(r, "Artist", "Doin' Alright (Part 2)", None).filename
    assert sk.choose([resp("u", [f("Artist - Doin' Alright (Part 1).flac")])], "Artist", "Doin' Alright (Part 2)", None) is None
    assert sk.mix_keywords("Part 2") == [] and sk.part_number("Pt. II") == "2"


def test_apostrophes_join_words():
    assert sk.norm("Don't You Worry Child") == "dont you worry child"
    assert sk.norm("Don\u2019t Go Mad") == "dont go mad"
    assert sk.norm("'Til The End") == "til the end"
    # Soulseek peers index "Don't" differently, so the query leaves that word out...
    assert sk.query_for("Swedish House Mafia ft. John Martin", "Don't You Worry Child", None) == \
        "swedish house mafia you worry child"
    assert sk.query_for("Swedish House Mafia", "Can't", None) == "swedish house mafia cant"
    assert sk.title_query("Don't You Worry Child") == "you worry child"
    assert sk.title_query("Lioness") is None


def test_choose_matches_every_apostrophe_spelling():
    names = ["Swedish House Mafia - Don't You Worry Child.flac",
             "Swedish House Mafia - Don\u2019t You Worry Child.flac",
             "Swedish House Mafia - Dont You Worry Child.flac",
             "Swedish House Mafia - Don_t You Worry Child.flac",
             "02 Swedish_House_Mafia-Don t You Worry Child (Original Mix).flac"]
    for name in names:
        best = sk.choose([resp("u", [f(name, length=403)])], "Swedish House Mafia ft. John Martin",
                         "Don't You Worry Child", None)
        assert best, name
    assert sk.choose([resp("u", [f("Swedish House Mafia - You Worry Child.flac")])],
                     "Swedish House Mafia", "Don't You Worry Child", None) is None


def test_explain_counts_rejections():
    from collections import Counter
    why = Counter()
    sk.choose([resp("u", [f("Swedish House Mafia - Lioness.mp3", bitRate=192),
                          f("Swedish House Mafia - Lioness (Remix).flac")])],
              "Swedish House Mafia", "Lioness", None, why=why)
    assert sk.explain(why) == "2 files seen: 1 not FLAC/MP3 320, 1 a remix"
    assert sk.explain(Counter()) == "no results"


def test_downloader_falls_back_to_title_only_search(tmp_path):
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Swedish House Mafia", "title": "Don't You Worry Child", "mix": None,
                         "is_id": 0, "set_title": "S"}])
    asked = []

    class S:
        def search(self, q, sleep=None):
            asked.append(q)
            if q != "you worry child":
                return []
            return [resp("u", [f("Music\\Swedish House Mafia\\Until Now\\05 Don't You Worry Child.flac", length=403)])]

        def enqueue(self, *a):
            pass

    downloader.run(db, S(), gap=0, sleep=lambda s: None)
    assert asked == ["swedish house mafia you worry child", "you worry child"]
    assert db.downloads()[0]["state"] == "queued"


def test_short_title_searched_alone_when_artist_search_is_empty(tmp_path):
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Swedish House Mafia & Niki & The Dove", "title": "Lioness", "mix": None,
                         "is_id": 0, "set_title": "S"}])
    asked = []

    class S:
        def search(self, q, sleep=None):
            asked.append(q)
            if q != "lioness":
                return []  # the server filters the artist name
            return [resp("u", [f("Music\\Swedish House Mafia\\Paradise Again\\Lioness.flac", length=230)])]

        def enqueue(self, *a):
            pass

    downloader.run(db, S(), gap=0, sleep=lambda s: None)
    assert asked == ["swedish house mafia lioness", "lioness"]
    assert db.downloads()[0]["state"] == "queued"


def test_short_title_not_searched_alone_when_artist_search_had_results():
    assert sk.title_query("Lioness") is None
    assert sk.title_query("Lioness", short_ok=True) == "lioness"
    assert sk.title_query("Go Mad", short_ok=True) == "go mad"


def test_one_shared_artist_word_is_not_the_artist(tmp_path):
    """"House" in an album name and "One" in "One of Us" passed for Swedish House Mafia - One."""
    db = DB(tmp_path / "s.db")
    db.queue_downloads([{"artist": "Swedish House Mafia ft. Pharrell Williams", "title": "One (Your Name)",
                         "mix": None, "is_id": 0, "set_title": "S"}])
    wrong = f("music\\Everlast\\2018 - Whitey Ford\u2019s House of Pain\\"
              "Everlast-Whitey Ford\u2019s House of Pain-01-One of Us-[FLAC].flac", length=216)
    right = f("Swedish House Mafia\\Until One\\01 One (Your Name).flac", length=351)
    found = [wrong]

    class S:
        def search(self, q, sleep=None):
            return [resp("u", found)] if q == "one" else []  # the server filters the artist name

        def enqueue(self, *a):
            pass

    def run():
        downloader.run(db, S(), gap=0, sleep=lambda s: None, length_for=lambda row: 351)
        return db.downloads()[0]

    row = run()
    assert row["state"] == "not_found" and row["offer"] is None
    found.append(right)
    db.update_download(row["id"], state="pending")
    row = run()
    assert row["state"] == "queued" and row["filename"] == right["filename"]


def test_artist_in_accepts_other_spellings():
    for artist, text in [
        ("Swedish House Mafia", "SHM - One.flac"),
        ("Swedish House Mafia", "officialswedishhousemafia"),
        ("Swedish House Mafia", "04-swedish_house_mafia-one.flac"),
        ("Eric Prydz", "Prydz, Eric - Opus.flac"),
        ("Eric Prydz", "E. Prydz - Opus.flac"),
        ("The Chemical Brothers", "Chemical Brothers\\Galvanize.flac"),
        ("DJ Koze", "Koze - Pick Up.flac"),
        ("Ian O'Donovan", "Ian O Donovan - Alive.flac"),
        ("A.M.R", "AMR - Sand Dunes.flac"),
        ("R\u00f6yksopp & Robyn", "Royksopp - Monument.flac"),
        ("\u041a\u0438\u043d\u043e", "\u041a\u0418\u041d\u041e - 01.flac"),
    ]:
        assert sk.artist_in(artist, text), (artist, text)
    for artist, text in [
        ("Swedish House Mafia", "House\\Various - One.flac"),
        ("Eric Prydz", "Eric Clapton - Opus.flac"),
        ("ZAC", "Zachary Cale\\False Spring\\9 - Man Beside You.flac"),
        ("X CLUB.", "X-Cess! - With You"),
        ("X CLUB.", "Club Hits\\With You.flac"),
        ("\u041a\u0438\u043d\u043e", "Everlast - One.flac"),
    ]:
        assert not sk.artist_in(artist, text), (artist, text)


def test_peer_with_slash_in_name_is_skipped():
    files = [f("Anyma - Eternity.flac")]
    best = sk.choose([resp("dj/peace", files), resp("ok", files, free=False)], "Anyma", "Eternity", None)
    assert best.username == "ok"


def test_album_name_is_not_the_title():
    folder = "Axwell \u039b Ingrosso\\More Than You Know\\"
    wrong = f(folder + "Axwell \u039b Ingrosso_More Than You Know_08_On My Way.flac")
    right = f(folder + "Axwell \u039b Ingrosso_More Than You Know_01_More Than You Know.flac")
    pick = lambda files: sk.choose([resp("u", files)], "Axwell \u039b Ingrosso", "More Than You Know", None)  # noqa: E731
    assert pick([wrong]) is None
    assert pick([wrong, right]).filename == right["filename"]


def test_title_words_have_to_be_together():
    pick = lambda title, name: sk.choose([resp("u", [f(name)])], "X CLUB.", title, None)  # noqa: E731
    assert pick("With You", "X CLUB\\X CLUB. - Stay With Me - 03 - You're Not a Popstar.flac") is None
    assert pick("With You", "X CLUB\\X CLUB. & Megra - With You (Extended Mix).flac")
    assert pick("Don't You Worry", "X CLUB\\02 Don_t You Worry.flac")
    assert pick("Black & White", "X CLUB\\Black and White.flac")
    assert pick("One (Your Name)", "X CLUB\\One.flac")
    assert pick("Hollow feat. Bonn", "X CLUB. feat. Bonn - Hollow.flac")


def test_title_in_file_name_styles():
    for title, base in [
        ("Reload", "Sebastian Ingrosso-Reload-02 Reload (vocal version extended mix)"),
        ("Lioness", "Swedish House Mafia-Lioness-01-Lioness"),
        ("Opus", "Eric Prydz - Opus - 08 - Extended Mix"),
        ("Opus", "Eric Prydz - Opus - 10 - 8A"),
        ("Opus", "02 - Opus - Eric Prydz"),
        ("Dream Controller", "1-02 Dream Controller - Extended Mix"),
        ("On My Way", "Axwell_More Than You Know_08_On My Way"),
    ]:
        assert sk.title_in(set(sk._words(title)), base), (title, base)
    assert not sk.title_in({"opus"}, "Eric Prydz - Opus - 1-04 - Liberate")


def test_lossy_tiers_rank_below_320():
    name = "Anyma - Eternity"
    v0 = resp("v0", [f(name + ".mp3", bitRate=245)])
    aac = resp("aac", [f(name + ".m4a", bitRate=256)], free=False, queue=9)
    cbr = resp("cbr", [f(name + ".mp3", bitRate=320)], free=False, queue=99)
    pick = lambda rs, lossy=True: sk.choose(rs, "Anyma", "Eternity", None, lossy=lossy)  # noqa: E731
    assert pick([v0, aac, cbr]).fmt == "MP3 320"
    assert pick([v0, aac]).fmt == "AAC 256"
    assert pick([v0]).fmt == "MP3 245"
    assert pick([v0, aac], lossy=False) is None
    # any format from 192 up; AAC 192 beats MP3 192, WAV beats both, Opus comes last
    rs = [resp(e, [f(f"{name}.{e}", bitRate=192)]) for e in ("opus", "mp3", "m4a", "wav")]
    assert [pick(rs[:n]).fmt for n in (1, 2, 3, 4)] == ["OPUS 192", "MP3 192", "AAC 192", "WAV"]
    # below 192, not audio, or nothing to judge by: out
    for bad in (f(name + ".m4a", bitRate=191), f(name + ".mp3", bitRate=160), f(name + ".jpg", bitRate=256),
                f(name + ".m4a", length=None)):
        assert pick([resp("u", [bad])]) is None
    # bitrate missing: worked out from size and length
    assert pick([resp("u", [f(name + ".m4a", size=13_440_000)])]).fmt == "AAC 256"
    assert pick([resp("u", [f(name + ".m4a", size=50_000_000)])]).fmt == "ALAC"


class BySearch:
    """Different results per query; records what was queued."""

    def __init__(self, **results):
        self.results, self.queued = results, []

    def search(self, q, sleep=None):
        return self.results.get("mix" if "vries" in q else "plain", [])

    def enqueue(self, user, filename, size):
        self.queued.append(user)


def test_flac_from_a_later_search_beats_aac_from_the_first(tmp_path):
    name = "Anyma - Eternity (Kevin de Vries Remix)"
    aac, flac = resp("aac", [f(name + ".m4a", bitRate=256)]), resp("flac", [f(name + ".flac")])
    for lossy, results, want in ((True, {"mix": [aac], "plain": [flac]}, "flac"),
                                 (True, {"mix": [aac]}, "aac"), (False, {"mix": [aac]}, None)):
        db = _db_with_track(tmp_path / f"{want}", mix="Kevin de Vries Remix")
        client = BySearch(**results)
        downloader.run(db, client, gap=0, sleep=lambda s: None, lossy=lossy)
        row = db.downloads()[0]
        assert client.queued == ([want] if want else [])
        assert row["state"] == ("queued" if want else "not_found")
        if want == "aac":
            assert row["fmt"] == "AAC 256" and "No FLAC or MP3 320" in row["message"]


def test_suspect_flac_is_not_swapped_for_aac(tmp_path):
    for had, queued in (("FLAC", []), ("MP3 320", []), ("WAV", []), ("AAC 256", ["aac"])):
        db = _db_with_track(tmp_path / had.replace(" ", ""), mix=None)
        did = db.downloads()[0]["id"]
        db.update_download(did, quality_retry=1, quality="suspect", cutoff_khz=16.0, fmt=had)
        client = BySearch(plain=[resp("aac", [f("Anyma - Eternity.m4a", bitRate=256)])])
        downloader.run(db, client, gap=0, sleep=lambda s: None, lossy=True)
        assert client.queued == queued


def test_artist_and_title_each_in_their_own_part():
    def ok(artist, title, path):
        return sk.choose([resp("u", [f(path)])], artist, title, None) is not None

    for artist, title, path in [
        ("Future", "Mask Off", "m\\Future - Mask Off.flac"),
        ("Future", "Mask Off", "m\\03 - Future - HNDRXX - 07 - Mask Off.flac"),
        ("Larry Latenight", "Addicted", "m\\Addicted (Extended Mix) - Larry Latenight.flac"),
        ("Rhodes, CAMELPHAT", "For a Feeling", "m\\0496 - CamelPhat - For a Feeling (feat. RHODES).flac"),
        ("Durante", "Dream Controller", "Durante\\1-02 Dream Controller - Extended Mix.flac"),
        ("Swedish House Mafia", "Greyhound", "Swedish House Mafia\\Until Now - Greyhound.flac"),
        ("Swedish House Mafia", "Greyhound", "Swedish House Mafia\\Until Now\\01 - Greyhound.flac"),
        ("Justice", "Justice", "m\\Justice - Justice.flac"),
        ("7 Skies", "Mi Amor", "m\\88. 7 Skies - Mi Amor - 8A.flac"),
        ("Bonn", "Hollow", "m\\Bonn - Hollow (Original Mix) - www.example.com.flac"),
    ]:
        assert ok(artist, title, path), path
    for artist, title, path in [
        ("Future", "Mask Off", "Future House\\Other Guy - Mask Off.flac"),
        ("Future", "Mask Off", "m\\Other Guy - Mask Off (Future Mix).flac"),
        ("Justice", "Justice", "m\\Justice - Genesis.flac"),
        ("X CLUB.", "Stay With Me", "m\\X CLUB. - Stay With Me - Popstar.flac"),
    ]:
        assert not ok(artist, title, path), path
