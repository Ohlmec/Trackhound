import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest

from app import organizer, soundcloud as sc
from app.db import DB
from app.parser import SetSummary, Track


def e(title, uploader="someone", duration=300, url=None, views=0):
    return {"title": title, "uploader": uploader, "duration": duration,
            "webpage_url": url or f"https://soundcloud.com/x/{abs(hash(title))}", "view_count": views}


def test_score_rules():
    s = lambda ent, mix=None, ref=None: sc.score(ent, "Anyma", "Eternity", mix, ref)  # noqa: E731
    assert s(e("Anyma - Eternity")) is not None
    assert s(e("Eternity", uploader="Anyma")) is not None
    assert s(e("Other - Eternity")) is None                          # artist missing
    assert s(e("Anyma - Eternity (Preview)")) is None                # snippet
    assert s(e("Anyma - Eternity", duration=45)) is None             # too short
    assert s(e("Anyma - Eternity (Joe Remix)")) is None              # unwanted remix
    assert s(e("Anyma - Eternity (Radio Edit)")) is None
    assert s(e("Anyma - Eternity", duration=3600)) is None           # a whole set
    assert s(e("Anyma - Eternity", duration=300), ref=420) is None   # wrong length
    assert s(e("Anyma - Eternity", duration=415), ref=420) is not None
    # remix wanted: remixer must appear; remixer as uploader also counts as the artist
    assert s(e("Anyma - Eternity"), mix="Kevin de Vries Remix") is None
    assert s(e("Anyma - Eternity (Kevin de Vries Remix)"), mix="Kevin de Vries Remix") is not None
    assert s(e("Eternity (Remix)", uploader="Kevin de Vries"), mix="Kevin de Vries Remix") is not None
    # part numbers must agree
    assert sc.score(e("Mau P - Doin' Alright Part 1"), "Mau P", "Doin' Alright", "Part 2", None) is None


def test_score_needs_the_whole_artist_name():
    s = lambda ent, mix=None: sc.score(ent, "Swedish House Mafia", "One", mix, None)  # noqa: E731
    assert s(e("One of Us", uploader="House Nation")) is None
    assert s(e("One", uploader="officialswedishhousemafia")) is not None
    assert s(e("One (Someone Remix)", uploader="Someone"), "Someone Remix") is not None


def test_rank_prefers_official_uploader():
    a = e("Anyma - Eternity", uploader="random fan", views=10**6)
    b = e("Anyma - Eternity", uploader="Anyma", views=10)
    assert sc.rank([a, b], "Anyma", "Eternity", None)[0] is b


class FakeYDL:
    """Mimics yt_dlp.YoutubeDL just enough: search, info, download."""

    def __init__(self, world, opts, log):
        self.world, self.opts, self.log = world, opts, log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=False):
        self.log.append((url, download, self.opts.get("format")))
        if url.startswith("scsearch"):
            return {"entries": self.world["search"]}
        info = dict(self.world["info"][url])
        if download:
            fmt = self.opts["format"]
            f = next(f for f in info["formats"]
                     if (fmt == "download" and f["format_id"] == "download")
                     or (fmt != "download" and f["format_id"] != "download" and "preview" not in f["format_id"]))
            path = Path(self.opts["outtmpl"].replace("%(id)s", info["id"]).replace("%(ext)s", f["ext"]))
            path.write_bytes(self.world.get("bytes", b"x" * 1000))
            info["requested_downloads"] = [{"filepath": str(path), "format_id": f["format_id"], "abr": f.get("abr")}]
        return info


def client(world, log, streams=True):
    return sc.SoundCloud(lambda opts: FakeYDL(world, opts, log), streams=streams)


def test_prefers_original_download(tmp_path):
    u1, u2 = "https://soundcloud.com/a/1", "https://soundcloud.com/b/2"
    world = {"search": [e("Anyma - Eternity", "Anyma", url=u1), e("Anyma - Eternity", "fan", url=u2)],
             "info": {u1: {"id": "1", "formats": [{"format_id": "hls_aac_160k", "ext": "m4a", "abr": 160}]},
                      u2: {"id": "2", "formats": [{"format_id": "download", "ext": "wav"},
                                                  {"format_id": "http_mp3_128", "ext": "mp3", "abr": 128}]}}}
    log = []
    res = sc.fetch(client(world, log), "Anyma", "Eternity", None, tmp_path, sleep=lambda s: None)
    assert isinstance(res, sc.Result)
    assert res.path.name == "2.wav" and res.flag is None and "original" in res.fmt
    assert log[-1] == (u2, True, "download")


def test_stream_fallback_is_flagged(tmp_path):
    u = "https://soundcloud.com/a/1"
    world = {"search": [e("Anyma - Eternity", "Anyma", url=u)],
             "info": {u: {"id": "1", "formats": [{"format_id": "hls_aac_160k_preview", "ext": "m4a"},
                                                 {"format_id": "hls_aac_160k", "ext": "m4a", "abr": 160}]}}}
    res = sc.fetch(client(world, []), "Anyma", "Eternity", None, tmp_path, sleep=lambda s: None)
    assert res.flag == "SC 160k" and res.fmt == "AAC 160 (SC stream)"
    # streams off: no download, just a note with the link
    res = sc.fetch(client(world, [], streams=False), "Anyma", "Eternity", None, tmp_path, sleep=lambda s: None)
    assert isinstance(res, str) and u in res


def test_preview_only_is_skipped(tmp_path):
    u = "https://soundcloud.com/a/1"
    world = {"search": [e("Anyma - Eternity", "Anyma", url=u)],
             "info": {u: {"id": "1", "formats": [{"format_id": "hls_aac_160k_preview", "ext": "m4a"}]}}}
    res = sc.fetch(client(world, []), "Anyma", "Eternity", None, tmp_path, sleep=lambda s: None)
    assert isinstance(res, str) and "preview" in res


def test_run_files_flagged_track(tmp_path):
    db = DB(tmp_path / "s.db")
    a = db.add_set(SetSummary("a", "u", "Anyma @ Afterlife", date(2026, 12, 10), [], 2, 2), "dj:Anyma")
    db.save_tracks(a, [Track(1, "Anyma", "Eternity", None, None, False), Track(2, "Nobody", "Ghost", None, None, False)])
    db.queue_downloads(db.tracks_for([a]))
    for r in db.downloads():
        db.update_download(r["id"], state="not_found", message="No FLAC or MP3 320 match")
    u = "https://soundcloud.com/a/1"
    world = {"search": [e("Anyma - Eternity", "Anyma", url=u)],
             "info": {u: {"id": "1", "formats": [{"format_id": "http_mp3_128", "ext": "mp3", "abr": 128}]}}}
    music = tmp_path / "music"
    assert sc.run(db, client(world, []), music, sleep=lambda s: None) == 1
    rows = {r["artist"]: r for r in db.downloads()}
    assert rows["Anyma"]["state"] == "done" and rows["Anyma"]["flag"] == "SC 128k"
    assert rows["Anyma"]["filename"] == "soundcloud/1.mp3" and rows["Anyma"]["source_url"] == u
    assert rows["Nobody"]["state"] == "not_found" and rows["Nobody"]["sc_checked"] == 1
    assert "SoundCloud" in rows["Nobody"]["message"]
    # tried once only; retry clears it
    assert db.soundcloud_candidates() == []
    db.retry_downloads()
    assert len(db.soundcloud_candidates(include_pending=True)) == 1
    # filing adds the flag to the file name (retag off: fake bytes aren't real audio)
    assert organizer.organize(db, music, retag=False) == 1
    filed = sorted((music / "complete" / "Anyma - Afterlife").glob("*.mp3"))
    assert [p.name for p in filed] == ["01 Anyma - Eternity [SC 128k].mp3"]
    assert db.downloads("done")[0]["message"].startswith("Low quality")


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_m4a_tagging_and_comment(tmp_path):
    from mutagen.mp4 import MP4
    from app import tagger
    p = tmp_path / "t.m4a"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", "-c:a", "aac",
                    "-metadata", "comment=junk", "-metadata", "title=junk", str(p)], check=True)
    row = {"artist": "Anyma", "title": "Eternity", "mix": None, "flag": "SC 160k", "fmt": "AAC 160 (SC stream)"}
    t = tagger.tags_for(_Row(row), None, "Afterlife")
    assert tagger.retag(p, t)
    tags = MP4(p).tags
    assert tags["\xa9nam"] == ["Eternity"] and tags["\xa9ART"] == ["Anyma"]
    assert tags["\xa9cmt"][0].startswith("LOW QUALITY")
    assert describe_ok(p)


def describe_ok(p):
    label, flag, note = sc.describe(p, {"requested_downloads": [{"format_id": "hls_aac_160k", "abr": 160}]})
    return flag is not None and "AAC" in label


class _Row(dict):
    def keys(self):
        return super().keys()


def test_query_keeps_apostrophe_and_any_version():
    from app import soundcloud as sc2
    assert sc2.query_for("Swedish House Mafia ft. John Martin", "Don't You Worry Child", None) == \
        "Swedish House Mafia Don't You Worry Child"
    e = {"title": "Don't You Worry Child", "uploader": "Swedish House Mafia", "duration": 212}
    assert not sc2.rank([e], "Swedish House Mafia", "Don't You Worry Child", None, 403)
    assert sc2.rank_versions([e], "Swedish House Mafia", "Don't You Worry Child", None, 403, "ask") == ([e], True)
    assert sc2.rank_versions([e], "Swedish House Mafia", "Don't You Worry Child", None, 403, "strict") == ([], False)


def test_fetch_offers_other_version_when_asking(tmp_path):
    class C:
        streams = True

        def search(self, q, n=10):
            return [e("Anyma - Eternity", uploader="Anyma", duration=200, url="https://soundcloud.com/a/e")]

    got = sc.fetch(C(), "Anyma", "Eternity", None, tmp_path, ref_length=420, sleep=lambda s: None)
    assert isinstance(got, sc.Offer) and (got.source, got.url, got.length, got.ref) == \
        ("soundcloud", "https://soundcloud.com/a/e", 200, 420)
    assert "3:20 vs Beatport 7:00" in got.message("SoundCloud")
    assert isinstance(sc.fetch(C(), "Anyma", "Eternity", None, tmp_path, ref_length=420,
                               sleep=lambda s: None, versions="strict"), str)


def test_other_version_note_with_decimal_length():
    offer = sc.Offer("soundcloud", "u", "t", 195.473, 256)
    assert offer.message("SoundCloud") == \
        "Only another version on SoundCloud (other version, 3:15 vs Beatport 4:16). Needs your OK."
