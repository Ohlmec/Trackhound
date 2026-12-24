import importlib
from pathlib import Path
from datetime import date


def test_pages(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import app.config, app.main
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    from app.parser import SetSummary, Track
    from fastapi.testclient import TestClient

    set_id = main.db.add_set(SetSummary("x1", "https://example/t", "DJ @ Club", date.today(), ["Progressive House"], 2, 3), "dj:DJ")
    main.db.save_tracks(set_id, [Track(1, "A", "Song", "Extended Mix", "Lbl", False), Track(2, "ID", "ID", None, None, True)])

    with TestClient(main.app) as c:
        home = c.get("/").text
        assert ">DJ</a>" in home and "Club" in home and 'title="Only this DJ">DJ</a>' in home
        assert "Club" in c.get("/?dj=DJ&sort=dj").text and "Club" not in c.get("/?dj=Nobody").text.split("<tbody>")[1]
        assert "Anyma" in c.get("/watchlist").text  # seeded
        assert "Extended Mix" in c.get(f"/set/{set_id}").text
        assert c.post(f"/set/{set_id}/picked", data={"value": 1, "back": "/"}, follow_redirects=False).status_code == 303
        csv = c.get("/export/soulseek").text
        assert "A,Song (Extended Mix),," in csv and "ID,ID" not in csv
        assert "beatport.com/search" in c.get("/beatport").text
        c.post("/watchlist/add", data={"kind": "dj", "name": "Noir & Haze"})
        assert "noir-&amp;-haze" in c.get("/watchlist").text
        c.post("/watchlist/add", data={"kind": "genre", "slug": "techno", "cap": "5"})
        assert "Techno" in c.get("/watchlist").text

        w = next(r for r in main.db.watchlist() if r["slug"] == "afrojack")
        assert c.post(f"/watchlist/{w['id']}/mixesdb", data={"mixesdb": " Afrojack ,, Afro Jack "}, follow_redirects=False).status_code == 303
        assert next(r for r in main.db.watchlist() if r["id"] == w["id"])["mixesdb"] == "Afrojack, Afro Jack"
        assert f'/watchlist/{w["id"]}/mixesdb' in c.get("/watchlist").text

        send = c.get("/send").text
        assert "javascript:" in send and "/receive" in send
        assert "window.opener" in c.get("/receive").text
        tl = (Path(__file__).parent / "fixtures" / "tracklist_page.html").read_text(encoding="utf-8")
        r = c.post("/import", json={"url": "https://www.1001tracklists.com/tracklist/jh7wjf1/a.html", "html": tl})
        assert r.status_code == 200 and r.json()["tracks"] == 5
        r = c.post("/import", json={"url": "https://evil.example/x", "html": tl})
        assert r.status_code == 422



def test_downloads_pages(tmp_path, monkeypatch):
    import app.config, app.main
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SLSKD_API_KEY", raising=False)
    monkeypatch.setenv("SOUNDCLOUD", "0")
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    with TestClient(main.app) as c:
        assert "isn't set up yet" in c.get("/downloads").text
        assert "Download picks on Soulseek" not in c.get("/").text
        assert c.post("/downloads/queue").status_code == 400

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("SLSKD_API_KEY", "test-key-1234567890")
    monkeypatch.setenv("SOUNDCLOUD", "0")
    monkeypatch.setenv("SLSKD_URL", "http://127.0.0.1:9")  # nothing listens: refused
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    from app.parser import SetSummary, Track
    set_id = main.db.add_set(SetSummary("x2", "https://example/t2", "Set", date.today(), [], 1, 1), "dj:DJ")
    main.db.save_tracks(set_id, [Track(1, "Anyma", "Eternity", "Extended Mix", None, False)])
    with TestClient(main.app) as c:
        assert "Download picks on Soulseek" in c.get("/").text
        r = c.post("/downloads/queue", data={"set_id": set_id}, follow_redirects=False)
        assert r.status_code == 303
        page = c.get("/downloads").text
        assert "Anyma - Eternity (Extended Mix)" in page and "reach slskd" in page

    # SoundCloud on, Soulseek off: downloads still work, everything goes to SoundCloud.
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "c"))
    monkeypatch.delenv("SLSKD_API_KEY")
    monkeypatch.setenv("SOUNDCLOUD", "1")
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    calls = []
    monkeypatch.setattr(main.sc, "run", lambda *a, **k: calls.append(k) or 0)
    set_id = main.db.add_set(SetSummary("x3", "https://example/t3", "Set", date.today(), [], 1, 1), "dj:DJ")
    main.db.save_tracks(set_id, [Track(1, "Anyma", "Eternity", None, None, False)])
    with TestClient(main.app) as c:
        assert "Download picks" in c.get("/").text and "on Soulseek" not in c.get("/").text
        assert c.post("/downloads/queue", data={"set_id": set_id}, follow_redirects=False).status_code == 303
        page = c.get("/downloads").text
        assert "isn't set up yet" not in page and "everything goes to the fallbacks below" in page
    import time
    for _ in range(50):
        if calls:
            break
        time.sleep(0.02)
    assert calls and calls[0]["include_pending"] is True

    # A Beatport playlist sent from the browser is saved as a set and queued.
    from tests.test_bpimport import DOM
    with TestClient(main.app) as c:
        assert "Beatport playlist" in c.get("/send").text and "beatport" in c.get("/send").text
        r = c.post("/import", json={"url": "https://www.beatport.com/library/playlists/4242", "html": DOM})
        assert r.status_code == 200 and r.json()["kind"] == "beatport" and r.json()["downloading"] is True
        bp_set = r.json()["set_id"]
        for _ in range(100):
            if any(row["title"] == "Hit" for row in main.db.downloads()):
                break
            time.sleep(0.02)
        assert {row["title"] for row in main.db.downloads()} >= {"Eternity", "Hit"}
        assert "Beatport playlist - Friday Picks" in c.get(f"/set/{bp_set}").text
    monkeypatch.delenv("SOUNDCLOUD")
    importlib.reload(app.config)


def test_beatport_page(tmp_path, monkeypatch):
    import app.config, app.main
    from fastapi.testclient import TestClient

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("BEATPORT_USERNAME", raising=False)
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    with TestClient(main.app) as c:
        assert "throwaway Beatport login" in c.get("/beatport").text
        assert c.post("/beatport/playlist").status_code == 400

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "b"))
    monkeypatch.setenv("BEATPORT_USERNAME", "throwaway")
    monkeypatch.setenv("BEATPORT_PASSWORD", "pw")
    importlib.reload(app.config)
    main = importlib.reload(app.main)
    from app.parser import SetSummary, Track
    from app.beatport import BPTrack
    set_id = main.db.add_set(SetSummary("x3", "https://example/t3", "Set", date.today(), [], 1, 1), "dj:DJ")
    main.db.save_tracks(set_id, [Track(1, "Anyma", "Eternity", None, None, False)])
    main.db.save_beatport_match(main.db.track_key("Anyma", "Eternity", None),
                                BPTrack(2, "Eternity", "Extended Mix", ["Anyma"], 412, 124, "A Minor", "eternity"))
    run = main.db.add_playlist_run("Trackhound picks")
    main.db.finish_playlist_run(run, "done", 900, 1, 0)
    with TestClient(main.app) as c:
        page = c.get(f"/beatport?set_id={set_id}").text
        assert "Match on Beatport" in page and "beatport.com/track/eternity/2" in page and "6:52" in page
        assert "Exact links for your main account" in page and "Copy all" in page
        assert c.get(f"/export/beatport-links?set_id={set_id}").text == "https://www.beatport.com/track/eternity/2\n"
        assert "library/playlists/900" in page
    monkeypatch.delenv("BEATPORT_USERNAME")
    monkeypatch.delenv("BEATPORT_PASSWORD")
    importlib.reload(app.config)


def _fresh_app(tmp_path, monkeypatch, **env):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    import app.config, app.main
    importlib.reload(app.config)
    return importlib.reload(app.main)


def test_ui_password(tmp_path, monkeypatch):
    import base64
    from fastapi.testclient import TestClient
    main = _fresh_app(tmp_path, monkeypatch, UI_PASSWORD="hunter2")
    with TestClient(main.app) as c:
        r = c.get("/watchlist")
        assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
        assert c.get("/watchlist", auth=("anyone", "wrong")).status_code == 401
        assert c.get("/watchlist", auth=("anyone", "hunter2")).status_code == 200
        bad = {"Authorization": "Basic " + base64.b64encode(b"\xff\xfe").decode()}
        assert c.get("/watchlist", headers=bad).status_code == 401
        # Icons load without the password, other static files don't.
        assert c.get("/static/logo.svg").status_code == 200
        assert c.get("/static/apple-touch-icon.png").status_code == 200
        assert c.get("/static/style.css").status_code == 401
        assert c.get("/favicon.ico", follow_redirects=False).headers["location"] == "/static/logo.svg"
    monkeypatch.delenv("UI_PASSWORD")


def test_empty_watchlist(tmp_path, monkeypatch):
    main = _fresh_app(tmp_path, monkeypatch, SEED_WATCHLIST="0")
    assert main.db.watchlist() == []
    monkeypatch.delenv("SEED_WATCHLIST")


def test_send_services_and_spotify(tmp_path, monkeypatch):
    import json
    from fastapi.testclient import TestClient
    main = _fresh_app(tmp_path, monkeypatch, SOUNDCLOUD="0")
    monkeypatch.delenv("SLSKD_API_KEY", raising=False)
    with TestClient(main.app) as c:
        page = c.get("/send").text
        assert "open.spotify.com" in page and "beatport" in page and "1001tracklists" in page
        assert c.post("/send/services", data={"services": ["spotify"]}, follow_redirects=False).status_code == 303
        page = c.get("/send?saved=1").text
        assert "Open a Spotify page first" in page and "1001tracklists\\.com" not in page
        c.post("/send/services", data={})
        assert "No services picked" in c.get("/send").text

        data = {"props": {"pageProps": {"state": {"data": {"entity": {"name": "Picks", "trackList": [
            {"uri": "spotify:track:x1", "title": "Eternity - Extended Mix", "subtitle": "Anyma", "duration": 412000}]}}}}}}
        html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
        r = c.post("/import", json={"url": "https://open.spotify.com/playlist/abc123", "html": html}).json()
        assert r["kind"] == "spotify" and r["tracks"] == 1 and r["downloading"] is False
        assert "Extended Mix" in c.get(f"/set/{r['set_id']}").text

        csv = b"Track Name,Artist Name(s),Track Duration (ms)\nIvory,Folamour,400000\n"
        res = c.post("/import/csv", files={"file": ("Mine.csv", csv, "text/csv")}, follow_redirects=False)
        assert res.status_code == 303
        assert "Spotify playlist - Mine" in c.get(res.headers["location"]).text
        assert c.post("/import/csv", files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")}).status_code == 422
    monkeypatch.delenv("SOUNDCLOUD")


def test_settings_page_overrides_env(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    main = _fresh_app(tmp_path, monkeypatch, YOUTUBE="0", SCAN_HOUR="6")
    with TestClient(main.app) as c:
        page = c.get("/settings").text
        assert "YouTube Music" in page and "Set in .env only" in page and "SLSKD_API_KEY" in page
        form = {"scan_day": "tue", "scan_hour": "9", "lookback_days": "7", "genre_cap": "15",
                "mixesdb_lookback_days": "60", "mixesdb_delay_seconds": "5", "versions": "ask",
                "check_quality": "1", "soulseek_lossy": "1", "clean_tags": "1", "slskd_search_gap": "3", "soundcloud": "1",
                "youtube": "1", "soundcloud_gap": "5"}
        r = c.post("/settings", data=form, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/settings?saved=1"
        assert main.settings.youtube is True and main.settings.scan_hour == 9
        assert main.settings.soundcloud_streams is False  # unchecked box = off
        assert main.settings.base.youtube is False         # .env default untouched
        assert main.db.app_settings() == {"scan_day": "tue", "scan_hour": "9", "youtube": "1"}  # only what differs
        job = c.app.state.scheduler.get_job("weekly-scan")
        assert "hour='9'" in str(job.trigger) and "day_of_week='tue'" in str(job.trigger)
        assert "changed" in c.get("/settings").text
        # reset goes back to .env; bad values are refused
        c.post("/settings", data={**form, "reset_youtube": "1"})
        assert main.settings.youtube is False and "youtube" not in main.db.app_settings()
        r = c.post("/settings", data={**form, "scan_hour": "99"}, follow_redirects=False)
        assert "error=" in r.headers["location"] and main.settings.scan_hour == 9
    # Overrides survive a restart.
    main = _fresh_app(tmp_path, monkeypatch, YOUTUBE="0", SCAN_HOUR="6")
    assert main.settings.scan_hour == 9 and main.settings.scan_day == "tue"
    monkeypatch.delenv("YOUTUBE")
    monkeypatch.delenv("SCAN_HOUR")


def test_cross_site_posts_blocked(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    main = _fresh_app(tmp_path, monkeypatch)
    with TestClient(main.app) as c:
        evil = {"Origin": "https://evil.example"}
        assert c.post("/downloads/retry", headers=evil, follow_redirects=False).status_code == 403
        assert c.post("/downloads/retry", headers={"Referer": "https://evil.example/x"},
                      follow_redirects=False).status_code == 403
        assert c.post("/downloads/retry", headers={"Origin": "null"}, follow_redirects=False).status_code == 403
        assert c.post("/downloads/retry", headers={"Origin": "http://testserver"},
                      follow_redirects=False).status_code == 303
        assert c.post("/downloads/retry", follow_redirects=False).status_code == 303  # curl-style
        assert c.get("/watchlist", headers=evil).status_code == 200  # plain page loads are fine


def test_password_set_on_settings_page(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    main = _fresh_app(tmp_path, monkeypatch)
    with TestClient(main.app) as c:
        r = c.post("/settings/password", data={"new": "short", "confirm": "short"}, follow_redirects=False)
        assert "error=" in r.headers["location"]
        c.post("/settings/password", data={"new": "correct horse", "confirm": "correct horse"})
        assert c.get("/watchlist").status_code == 401
        assert c.get("/watchlist", auth=("x", "nope nope")).status_code == 401
        assert c.get("/watchlist", auth=("x", "correct horse")).status_code == 200
        assert c.get("/watchlist", auth=("x", "correct horse")).status_code == 200  # cached path
        c.post("/settings/password", data={"remove": "1"}, auth=("x", "correct horse"))
        assert c.get("/watchlist").status_code == 200
        assert main.db.meta("ui_password_hash") == ""
