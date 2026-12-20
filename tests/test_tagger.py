import struct
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, COMM, ID3, TIT2, TPE1, TXXX, WXXX

from app import tagger


def png(w, h):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00" + b"\x00" * 64


def jpeg(w, h):
    return b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + \
        b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", h, w) + b"\x03" + b"\x00" * 9 + b"\xff\xd9"


def make_flac(path: Path) -> Path:
    # Minimal valid FLAC: marker + last-block STREAMINFO (44.1 kHz, 2 ch, 16 bit)
    info = struct.pack(">HH", 4096, 4096) + b"\x00\x00\x00" * 2
    info += ((44100 << 44) | (1 << 41) | (15 << 36)).to_bytes(8, "big") + b"\x00" * 16
    path.write_bytes(b"fLaC" + bytes([0x80]) + len(info).to_bytes(3, "big") + info)
    return path


def test_image_size():
    assert tagger.image_size(png(1400, 1400)) == (1400, 1400)
    assert tagger.image_size(jpeg(300, 200)) == (300, 200)
    assert tagger.good_art(png(600, 600)) and not tagger.good_art(jpeg(300, 300))


def test_flac_cleaned(tmp_path):
    p = make_flac(tmp_path / "a.flac")
    f = FLAC(p)
    f["ARTIST"] = "anyma - www.junk.ru"
    f["COMMENT"] = "Ripped by xXx, visit http://spam"
    f["REPLAYGAIN_TRACK_GAIN"] = "-9 dB"
    for data in (png(1400, 1400), jpeg(200, 200)):
        pic = Picture(); pic.type, pic.mime, pic.data = 3, "image/png", data
        f.add_picture(pic)
    f.save()
    t = tagger.Tags("Anyma", "Eternity (Extended Mix)", label="Afterlife Recordings", genre="Melodic House & Techno",
                    bpm=124, key="A Minor", album="Genesys II", date="2026-11-20")
    assert tagger.retag(p, t)
    f = FLAC(p)
    assert {k.upper(): f[k] for k in f.keys()} == {
        "ARTIST": ["Anyma"], "TITLE": ["Eternity (Extended Mix)"], "ALBUM": ["Genesys II"],
        "LABEL": ["Afterlife Recordings"], "ORGANIZATION": ["Afterlife Recordings"],
        "GENRE": ["Melodic House & Techno"], "BPM": ["124"], "INITIALKEY": ["A Minor"], "DATE": ["2026-11-20"]}
    assert [tagger.image_size(x.data) for x in f.pictures] == [(1400, 1400)]


def test_mp3_cleaned(tmp_path):
    p = tmp_path / "a.mp3"
    p.write_bytes(b"\xff\xfb\x90\x00" + b"\x00" * 400 + b"TAG" + b"junk".ljust(125, b"\x00"))  # with ID3v1
    old = ID3()
    old.add(TPE1(encoding=3, text="anyma [www.junk.ru]"))
    old.add(TIT2(encoding=3, text="eternity (320kbps)"))
    old.add(COMM(encoding=3, lang="eng", desc="", text="uploaded by xXx"))
    old.add(WXXX(encoding=3, desc="", url="http://spam"))
    old.add(TXXX(encoding=3, desc="Ripper", text="xXx"))
    old.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="", data=jpeg(200, 200)))
    old.add(APIC(encoding=3, mime="image/png", type=0, desc="big", data=png(800, 800)))
    old.save(p)
    assert tagger.retag(p, tagger.Tags("Anyma", "Eternity (Extended Mix)", label="Afterlife", bpm=124, key="Am"))
    tags = ID3(p)
    assert tags.version[:2] == (2, 3)
    assert sorted(k[:4] for k in tags.keys()) == ["APIC", "TBPM", "TIT2", "TKEY", "TPE1", "TPUB"]
    assert str(tags["TPE1"]) == "Anyma" and str(tags["TIT2"]) == "Eternity (Extended Mix)"
    assert tagger.image_size(tags.getall("APIC")[0].data) == (800, 800)
    assert b"TAG" not in p.read_bytes()[-128:-125]  # ID3v1 gone


def test_tags_for_prefers_beatport():
    row = {"artist": "Anyma", "title": "Eternity", "mix": None}
    match = {"bp_id": 2, "artists": "Anyma, Chris Avantgarde", "name": "Eternity", "mix": "Extended Mix",
             "label": "Afterlife", "genre": "Melodic House & Techno", "bpm": 124, "musical_key": "A Minor",
             "release": "Genesys II", "release_date": "2026-11-20"}

    class R(dict):
        def keys(self):
            return list(super().keys())

    t = tagger.tags_for(row, R(match), "Fallback Label")
    assert (t.artist, t.title, t.label, t.bpm) == ("Anyma, Chris Avantgarde", "Eternity (Extended Mix)", "Afterlife", 124)
    t = tagger.tags_for({"artist": "A", "title": "B", "mix": "Dub"}, None, "Lbl")
    assert (t.artist, t.title, t.label, t.genre) == ("A", "B (Dub)", "Lbl", None)


def test_flac_with_existing_tags_rewritten(tmp_path):
    # Regression: delete() + add_tags() saved nothing on files that already had a comment block
    p = make_flac(tmp_path / "t.flac")
    f = FLAC(p); f["COMMENT"] = "junk"; f.save()
    tagger.retag(p, tagger.Tags("A", "B", label="L"))
    assert {k: v for k, v in FLAC(p).tags} == {"ARTIST": "A", "TITLE": "B", "LABEL": "L", "ORGANIZATION": "L"}


def test_bad_file_doesnt_raise(tmp_path):
    p = tmp_path / "x.flac"
    p.write_bytes(b"not audio")
    assert tagger.retag(p, tagger.Tags("A", "B")) is False
