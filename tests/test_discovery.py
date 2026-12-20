from datetime import date
from app import discovery, scanner, mixesdb
from app.config import Settings
from app.db import DB


def feed(title, description=""):
    return f"""<feed xmlns="http://www.w3.org/2005/Atom" xmlns:yt="urn:yt" xmlns:media="urn:media">
    <entry><yt:videoId>abc12345678</yt:videoId><title>{title}</title>
    <published>2026-01-01T00:00:00Z</published>
    <media:group><media:description>{description}</media:description></media:group></entry></feed>"""


def test_feeds(tmp_path):
    db = DB(tmp_path / "db")
    db.add_watch("dj", "test", "Tést")
    for title in ["Contest live", "Test trailer", "Test single", "Test EDC aftermovie"]:
        discovery.scan(db, lambda _: feed(title))
    assert not discovery.pending(db)
    discovery.scan(db, lambda _: feed("Test live", "00:00 ID - ID"))
    assert len(discovery.pending(db)) == 1 and not db.recent_sets(date.min)
    read = lambda _: feed("Test live", "00:00 ID - ID\n05:00 Artist - Song")
    assert discovery.scan(db, read) == (1, [])
    assert discovery.scan(db, read) == (0, [])
    assert not discovery.pending(db)
    assert db.recent_sets(date.min)[0]["n_tracks"] == 2


def test_mix_recheck(tmp_path):
    db = DB(tmp_path / "db")
    db.add_watch("dj", "artist", "Artist", mixesdb="Artist")
    title = f"{date.today()} - Artist - Show"

    class Client:
        pages = [mixesdb.Page(9, title, date.today())]
        body = "# ?"

        def recent_pages(self, category):
            return self.pages

        def wikitext(self, titles):
            return {t: "== Tracklist ==\n" + self.body for t in titles}

    client = Client()
    settings = Settings(data_dir=tmp_path)
    assert scanner.run_scan(db, settings, lambda: client)["new_sets"] == 0
    assert len(discovery.pending(db)) == 1
    client.pages = []
    client.body = "# Artist - Song"
    assert scanner.run_scan(db, settings, lambda: client)["new_sets"] == 1
    assert not discovery.pending(db)


def test_inbox(tmp_path, monkeypatch):
    import importlib
    from fastapi.testclient import TestClient
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LIBRARY_PATH", str(tmp_path / "no-library"))
    import app.config, app.main
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    with TestClient(main.app) as client:
        assert "Insomniac" in client.get("/discover").text
        assert client.post("/discover/channels", data={"channels": "https://example.org"}).status_code == 422
        client.post("/discover/festival", data={"name": "EDC", "day": "2999-01-01"})
        read = lambda _: feed("Other live at EDC")
        discovery.scan(main.db, read)
        assert not discovery.pending(main.db)
        client.post("/discover/festival", data={"name": "EDC"})
        discovery.scan(main.db, read)
        assert "Other live at EDC" in client.get("/discover").text
        assert "Other live at EDC" not in client.get("/").text
        client.post("/discover/dismiss", data={"source_id": "youtube:abc12345678"})
        discovery.scan(main.db, read)
        assert not discovery.pending(main.db)
