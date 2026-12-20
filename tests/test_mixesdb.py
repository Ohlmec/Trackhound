from datetime import date, timedelta
from pathlib import Path

from app import mixesdb
from app.config import Settings
from app.db import DB
from app.mixesdb import MixesDBClient, Page
from app.scanner import run_scan

FIX = Path(__file__).parent / "fixtures"
WIKI = (FIX / "mixesdb_page.wiki").read_text(encoding="utf-8")


def test_parse_tracklist():
    t = mixesdb.parse_tracklist(WIKI)
    assert len(t) == 9  # stops at "== Comments ==", keeps "=== CD2 ==="
    assert (t[0].artist, t[0].title, t[0].label, t[0].cue) == ("Dam Swindle", "The Last Time", "Aus", "00:00")
    assert (t[1].title, t[1].mix, t[1].label) == ("Henry's Way", "Louie Vega Remix", "Memories")
    assert t[2].is_id and t[2].cue == "012"
    assert (t[3].title, t[3].mix) == ("Meet Her At The Love Parade", "YOTTO & Cassian Rework")
    assert t[4].artist == "The Temper Trap"
    assert (t[5].artist, t[5].title, t[5].label) == ("Deomid", "Twisted", "2")
    assert t[6].is_id and t[6].artist == "I Promised Mom"
    assert not t[7].is_id and t[7].artist == "ID ID"
    assert t[8].label == "Trax" and t[8].mix == "Original 12” Mix"


def test_page_helpers():
    title = "2026-12-16 - L3ni - Glitterbox Radio Show 493"
    assert mixesdb.page_date(title) == date(2026, 12, 16)
    assert mixesdb.set_title(title) == "L3ni - Glitterbox Radio Show 493"
    assert Page(1, title, None).url == "https://www.mixesdb.com/w/2026-12-16_-_L3ni_-_Glitterbox_Radio_Show_493"
    assert mixesdb.categories(WIKI)[2:4] == ["House", "Disco"]
    s = mixesdb.summary_for(Page(7, title, date(2026, 12, 16)), WIKI, "Disco")
    assert s.tl_id == "mixesdb:7" and s.genres == ["House", "Disco"]


def test_client_builds_requests():
    seen = []

    def opener(url):
        seen.append(url)
        if "categorymembers" in url:
            return '{"query":{"categorymembers":[{"pageid":5,"ns":0,"title":"2026-12-16 - L3ni - Show"}]}}'
        return '{"query":{"pages":{"5":{"title":"2026-12-16 - L3ni - Show","revisions":[{"slots":{"main":{"*":"x"}}}]}}}}'

    c = MixesDBClient(delay_seconds=0, opener=opener)
    pages = c.recent_pages("L3ni")
    assert pages[0].page_id == 5 and pages[0].set_date == date(2026, 12, 16)
    assert "cmtitle=Category%3AL3ni" in seen[0] and "cmsort=timestamp" in seen[0]
    assert c.wikitext(["2026-12-16 - L3ni - Show"]) == {"2026-12-16 - L3ni - Show": "x"}


class Fake:
    def __init__(self, pages, texts):
        self.pages, self.texts = pages, texts

    def recent_pages(self, category, limit=25):
        return self.pages.get(category, [])

    def wikitext(self, titles):
        return {t: self.texts.get(t, "") for t in titles}


def test_scan_with_mixesdb_only(tmp_path):
    settings = Settings(data_dir=tmp_path, mixesdb_lookback_days=30)
    db = DB(settings.db_path)
    db.add_watch("dj", "l3ni", "L3ni", mixesdb="L3ni")
    db.add_watch("genre", "melodic-house-techno", "Melodic House/Techno", mixesdb=None)
    today = date.today()
    fresh = f"{today - timedelta(days=3)} - L3ni - Show A"
    empty = f"{today - timedelta(days=2)} - L3ni - Show B"
    old = f"{today - timedelta(days=90)} - L3ni - Old Show"
    fake = Fake(
        {"L3ni": [Page(1, fresh, today - timedelta(days=3)), Page(2, empty, today - timedelta(days=2)),
                  Page(3, old, today - timedelta(days=90))]},
        {fresh: WIKI, empty: "== Tracklist ==\n<list>\n\n</list>"},
    )

    result = run_scan(db, settings, lambda: fake)
    assert result["status"] == "ok", result
    assert result["new_sets"] == 1  # empty tracklist and old page skipped
    sets = db.recent_sets(today - timedelta(days=7))
    assert sets[0]["title"] == "L3ni - Show A" and sets[0]["n_tracks"] == 9
    assert "MixesDB" in sets[0]["found_via"]
    assert run_scan(db, settings, lambda: fake)["new_sets"] == 0


def test_migration_backfills_mixesdb(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript("""CREATE TABLE watch (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, slug TEXT NOT NULL,
        name TEXT NOT NULL, cap INTEGER, enabled INTEGER NOT NULL DEFAULT 1, last_checked TEXT,
        last_listed INTEGER, UNIQUE (kind, slug));
        INSERT INTO watch (kind, slug, name) VALUES ('dj', 'anyma', 'Anyma'), ('genre', 'progressive-house', 'Progressive House');""")
    c.commit(); c.close()
    rows = {r["slug"]: r["mixesdb"] for r in DB(path).watchlist()}
    assert rows == {"anyma": "Anyma", "progressive-house": "Progressive House"}


class _FakeCats:
    def __init__(self, data):
        self.data, self.asked = data, []

    def recent_pages(self, category):
        self.asked.append(category)
        return self.data.get(category, [])


def test_split_and_strip():
    assert mixesdb.split_categories(" Dimitri Vegas , Like Mike,, ") == ["Dimitri Vegas", "Like Mike"]
    assert mixesdb.split_categories(None) == []
    assert mixesdb.strip_accents("Hernán Cattáneo") == "Hernan Cattaneo"


def test_recent_pages_for_merges_and_retries():
    shared = Page(1, "2026-10-02 - Dimitri Vegas & Like Mike - Live", date(2026, 10, 2))
    older = Page(2, "2026-09-01 - Like Mike - Solo", date(2026, 9, 1))
    fake = _FakeCats({"Dimitri Vegas": [shared], "Like Mike": [older, shared]})
    pages = mixesdb.recent_pages_for(fake, "Dimitri Vegas, Like Mike")
    assert [p.page_id for p in pages] == [1, 2]

    hc = Page(3, "2026-12-01 - Hernan Cattaneo - Resident", date(2026, 12, 1))
    fake = _FakeCats({"Hernan Cattaneo": [hc]})
    assert [p.page_id for p in mixesdb.recent_pages_for(fake, "Hernán Cattáneo")] == [3]
    assert fake.asked == ["Hernán Cattáneo", "Hernan Cattaneo"]


def test_migration_fixes_old_names(tmp_path):
    from app.seed import seed
    db = DB(tmp_path / "s.db")
    seed(db)
    with db.conn() as c:  # simulate a DB seeded before the fix
        c.execute("UPDATE watch SET mixesdb=name WHERE kind='dj'")
        c.execute("UPDATE watch SET mixesdb='My Custom' WHERE slug='anyma'")
    db = DB(tmp_path / "s.db")  # re-open runs _migrate
    rows = {w["slug"]: w["mixesdb"] for w in db.watchlist()}
    assert rows["dimitri-vegas-&-like-mike"] == "Dimitri Vegas, Like Mike"
    assert rows["anyma"] == "My Custom"  # user edits left alone
