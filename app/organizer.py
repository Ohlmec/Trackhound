"""Files finished Soulseek downloads into one folder per set.

slskd saves to <music>/complete/<remote folder name>/<file>. Once a download is
done, the file is moved to <music>/complete/<DJ> - <Set>/NN Artist - Title (Mix).ext.
A track that is in several sets is hard-linked into each set's folder (no extra
space); if hard links aren't possible it is copied.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path

from . import djnames, quality, tagger
from .db import DB

log = logging.getLogger("organizer")

_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(text: str, limit: int = 120) -> str:
    """Filesystem-safe on Linux, macOS and Windows/SMB."""
    text = _BAD.sub(" ", text or "")
    text = re.sub(r"\s+", " ", text).strip().strip(".").strip()
    return text[:limit].rstrip(" .") or "Untitled"


def set_folder(title: str, found_via: str | None) -> str:
    dj, rest = djnames.dj_for(title, found_via)
    return safe_name(f"{dj} - {rest}" if dj else rest)


def track_filename(position: int, artist: str, title: str, mix: str | None, ext: str,
                   flag: str | None = None) -> str:
    """flag marks low-quality files, e.g. "SC 160k" -> "... (Mix) [SC 160k].m4a"."""
    name = f"{artist} - {title}" + (f" ({mix})" if mix else "") + (f" [{flag}]" if flag else "")
    return f"{position:02d} " + safe_name(name, 150) + "." + ext.lower().lstrip(".")


def _remote_parts(remote: str) -> tuple[str, str]:
    parts = [p for p in re.split(r"[\\/]", remote or "") if p]
    return (parts[-2] if len(parts) > 1 else ""), (parts[-1] if parts else "")


def find_local(complete: Path, remote: str, exclude: set[Path] | None = None) -> Path | None:
    """Where slskd put a finished file. Tries <remote folder>/<name>, then a search."""
    folder, name = _remote_parts(remote)
    if not name:
        return None
    direct = complete / folder / name
    if direct.is_file():
        return direct
    stem, dot, ext = name.rpartition(".")
    hits = [p for p in complete.rglob("*") if p.is_file() and (
        p.name == name or (dot and p.name.startswith(stem) and p.suffix.lower() == "." + ext.lower()))]
    hits = [p for p in hits if p not in (exclude or set())]
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


DIR_MODE, FILE_MODE = 0o775, 0o664


def fix_owner(path: Path, uid: int | None, gid: int | None) -> None:
    """chown to the share user (when set) and chmod 775/664 so SMB users can edit and delete."""
    try:
        if uid is not None or gid is not None:
            os.chown(path, -1 if uid is None else uid, -1 if gid is None else gid)
        os.chmod(path, DIR_MODE if path.is_dir() else FILE_MODE)
    except OSError as e:
        log.warning("Couldn't set owner/permissions on %s: %s", path, e)


def _place(src: Path, dest: Path, move: bool) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        return
    if move:
        shutil.move(str(src), str(dest))
        return
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


def write_playlist(db: DB, complete: Path, set_id: int, uid: int | None = None,
                   gid: int | None = None) -> Path | None:
    """<set folder>/<set folder>.m3u8 listing the set's filed tracks in order.

    Relative paths, UTF-8, #EXTINF lines: Serato (drag onto the crates panel) and
    djay Pro (File > Import playlist) both read it."""
    rows = [r for r in db.filed_for_set(set_id) if (complete / r["path"]).is_file()]
    if not rows:
        return None
    folder = complete / Path(rows[0]["path"]).parent
    lines = ["#EXTM3U"]
    for r in rows:
        name = f"{r['artist']} - {r['title']}" + (f" ({r['mix']})" if r["mix"] else "")
        lines.append(f"#EXTINF:{r['length_s'] or -1},{name}")
        lines.append(Path(r["path"]).name)
    dest = folder / (folder.name + ".m3u8")
    text = "\n".join(lines) + "\n"
    if not dest.is_file() or dest.read_text(encoding="utf-8") != text:
        dest.write_text(text, encoding="utf-8")
        fix_owner(dest, uid, gid)
    return dest


def _flag(row) -> str | None:
    return row["flag"] if "flag" in row.keys() else None


def _drop_empty(folder: Path, complete: Path) -> None:
    try:
        if folder != complete and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        pass


def _better_copy(db: DB, row, targets, complete: Path, already: set[Path], check) -> str:
    """A re-download for a suspect file has finished. Returns "wait", "replace" or "kept"."""
    new = find_local(complete, row["filename"] or "", already)
    if new is None:
        return "wait"
    v = check(new, row["fmt"])
    if v.status == "ok" or (v.cutoff_khz or 0) > (row["cutoff_khz"] or 0) + 0.5:
        for t in targets:
            old = complete / t["path"]
            already.discard(old)
            old.unlink(missing_ok=True)
            db.set_download_path(row["id"], t["set_id"], None)
        db.update_download(row["id"], quality=v.status, cutoff_khz=v.cutoff_khz, quality_retry=2)
        return "replace"
    new.unlink(missing_ok=True)
    _drop_empty(new.parent, complete)
    db.update_download(row["id"], quality_retry=2,
                       message=f"Suspect ({row['cutoff_khz']} kHz). Retried, no better copy, kept it. "
                               + (row["message"] or ""))
    return "kept"


def organize(db: DB, music_dir: Path, uid: int | None = None, gid: int | None = None,
             retag: bool = True, check_quality: bool = True, check=quality.judge) -> int:
    """File every finished download into its set folders. Returns how many files were placed."""
    complete = music_dir / "complete"
    if not complete.is_dir():
        return 0
    placed = 0
    touched: set[int] = set()
    already = {complete / p for p in db.filed_paths()}
    for row in db.downloads("done"):
        targets = db.download_targets(row["id"])
        if not targets:
            continue
        if all(t["path"] for t in targets):
            if row["quality_retry"] != 1 or _better_copy(db, row, targets, complete, already, check) != "replace":
                continue
            row = next(r for r in db.downloads("done") if r["id"] == row["id"])
            targets = db.download_targets(row["id"])
        verdict = None
        filed = next((complete / t["path"] for t in targets if t["path"] and (complete / t["path"]).is_file()), None)
        src = filed or find_local(complete, row["filename"] or "", already)
        if src is None:
            continue
        ext = src.suffix.lstrip(".") or "flac"
        first_move = filed is None
        if first_move and check_quality and not row["quality"]:
            verdict = check(src, row["fmt"])
            db.update_download(row["id"], quality=verdict.status, cutoff_khz=verdict.cutoff_khz)
        for t in targets:
            if t["path"] and (complete / t["path"]).is_file():
                continue
            rel = Path(set_folder(t["title"], t["found_via"])) / track_filename(
                t["position"], row["artist"], row["title"], row["mix"], ext, _flag(row))
            dest = complete / rel
            try:
                _place(src, dest, move=first_move)
            except OSError as e:
                log.warning("Couldn't file %s: %s", src, e)
                break
            fix_owner(dest.parent, uid, gid)
            fix_owner(dest, uid, gid)
            if first_move:
                if retag:
                    match = db.beatport_match(row["track_key"])
                    tagger.retag(dest, tagger.tags_for(row, match, db.track_label(row["track_key"])))
                old_dir = src.parent
                src, first_move = dest, False
                _drop_empty(old_dir, complete)
            db.set_download_path(row["id"], t["set_id"], str(rel))
            touched.add(t["set_id"])
            already.add(dest)
            placed += 1
        names = [str(Path(t["path"]).parent) for t in db.download_targets(row["id"]) if t["path"]]
        if names:
            note = f"Low quality ({row['fmt']}) · " if _flag(row) else ""
            if verdict and verdict.status == "suspect":
                note += verdict.note + " · "
            db.update_download(row["id"], message=note + "In " + "; ".join(names))
        if (verdict and verdict.status == "suspect" and not row["quality_retry"]
                and row["source"] not in ("soundcloud", "youtube") and row["username"]):
            # Keep the suspect file filed, and look for a better copy from someone else.
            skip = ",".join(filter(None, [row["skip_users"], row["username"]]))
            db.update_download(row["id"], state="pending", skip_users=skip, quality_retry=1, sc_checked=1,
                               message=verdict.note + " · looking for a better copy")
    # Every set with filed tracks keeps an up-to-date playlist (also backfills older sets).
    for set_id in touched | set(db.filed_set_ids()):
        try:
            write_playlist(db, complete, set_id, uid, gid)
        except OSError as e:
            log.warning("Couldn't write playlist for set %s: %s", set_id, e)
    return placed
