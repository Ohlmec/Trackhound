from datetime import date
from pathlib import Path

from app import organizer, youtube as yt
from app.db import DB
from app.parser import SetSummary, Track


def song(title, channel="Someone - Topic", duration=300, vid="v1"):
    return {"id": vid, "title": title, "channel": channel, "duration": duration,
            "url": f"https://music.youtube.com/watch?v={vid}"}


class FakeYDL:
    def __init__(self, results, opts, log):
        self.results, self.opts, self.log = results, opts, log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        self.log.append((url, download))
        if "music.youtube.com/search" in url:
            return {"entries": self.results}
        vid = url.rsplit("=", 1)[1]
        path = Path(self.opts["outtmpl"].replace("%(id)s", vid).replace("%(ext)s", "m4a"))
        path.write_bytes(b"x" * 1000)
        return {"id": vid, "requested_downloads": [{"filepath": str(path), "abr": 129.5}]}


def client(results, log):
    return yt.YouTube(lambda opts: FakeYDL(results, opts, log))


def test_rank_uses_topic_channel_and_length():
    good = song("Eternity", "Anyma - Topic", 300, "a")
    cover = song("Eternity", "Piano Covers", 300, "b")
    wrong_len = song("Eternity", "Anyma - Topic", 200, "c")
    assert yt.rank([cover, good], "Anyma", "Eternity", None) == [good]
    assert yt.rank([wrong_len, good], "Anyma", "Eternity", None, ref_length=302) == [good]
    remix = song("Eternity (Kevin de Vries Remix)", "Anyma - Topic", 400, "d")
    assert yt.rank([good, remix], "Anyma", "Eternity", "Kevin de Vries Remix") == [remix]


def test_run_after_soundcloud_and_flagged(tmp_path):
    db = DB(tmp_path / "s.db")
    a = db.add_set(SetSummary("a", "u", "Anyma @ Afterlife", date(2026, 12, 10), [], 2, 2), "dj:Anyma")
    db.save_tracks(a, [Track(1, "Anyma", "Eternity", None, None, False), Track(2, "Nobody", "Ghost", None, None, False)])
    db.queue_downloads(db.tracks_for([a]))
    for r in db.downloads():
        db.update_download(r["id"], state="not_found", message="No FLAC or MP3 320 match")
    music, log = tmp_path / "music", []
    c = client([song("Eternity", "Anyma - Topic", vid="abc")], log)
    # SoundCloud hasn't had its turn yet, so YouTube waits.
    assert yt.run(db, c, music, soundcloud_on=True, sleep=lambda s: None) == 0 and not log
    for r in db.downloads():
        db.update_download(r["id"], sc_checked=1)
    assert yt.run(db, c, music, soundcloud_on=True, sleep=lambda s: None) == 1
    rows = {r["artist"]: r for r in db.downloads()}
    assert rows["Anyma"]["state"] == "done" and rows["Anyma"]["flag"] == "YT 130k"
    assert rows["Anyma"]["source"] == "youtube" and rows["Anyma"]["filename"] == "youtube/abc.m4a"
    assert rows["Nobody"]["state"] == "not_found" and "YouTube" in rows["Nobody"]["message"]
    assert db.youtube_candidates(True) == []
    db.retry_downloads()
    assert len(db.youtube_candidates(False, include_pending=True)) == 1  # the done one stays done
    assert organizer.organize(db, music, retag=False) == 1
    filed = [p.name for p in (music / "complete" / "Anyma - Afterlife").glob("*.m4a")]
    assert filed == ["01 Anyma - Eternity [YT 130k].m4a"]


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("YOUTUBE", raising=False)
    from app.config import Settings
    assert Settings().youtube is False
    monkeypatch.setenv("YOUTUBE", "1")
    import importlib, app.config
    assert importlib.reload(app.config).Settings().youtube is True
    monkeypatch.delenv("YOUTUBE")
    importlib.reload(app.config)
