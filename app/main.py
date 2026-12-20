"""Web UI and scheduler. Run with: uvicorn app.main:app --host 0.0.0.0 --port 8080"""
from __future__ import annotations

import base64
import hmac
import logging
import threading
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import Body, FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import beatport as bp
from . import djnames, downloader, exports, importer, organizer, playlists, scanner
from . import soundcloud as sc
from . import bpimport, library
from . import slskd as sk
from .config import settings
from .db import DB
from .mixesdb import GENRE_MAP
from .parser import ChallengeError
from .seed import ALL_GENRES, seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("scanner")

HERE = Path(__file__).parent
db = DB(settings.db_path)
if settings.seed_watchlist:
    seed(db)
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["beatport_url"] = exports.beatport_search_url
templates.env.globals["soulseek_enabled"] = settings.soulseek_enabled
templates.env.globals["beatport_enabled"] = settings.beatport_enabled
templates.env.globals["downloads_enabled"] = settings.downloads_enabled


def _scan_job() -> None:
    result = scanner.run_scan(db, settings)
    log.info("Scan finished: %s", result)


def start_scan_thread() -> bool:
    if scanner.is_running():
        return False
    threading.Thread(target=_scan_job, name="scan", daemon=True).start()
    return True


def slskd_client() -> sk.Slskd:
    return sk.Slskd(settings.slskd_url, settings.slskd_api_key)


_bp_client: bp.Beatport | None = None


def beatport_client() -> bp.Beatport:
    """One client per process so the login token is reused."""
    global _bp_client
    if _bp_client is None:
        _bp_client = bp.Beatport(settings.beatport_username, settings.beatport_password,
                                 settings.beatport_token_file, settings.beatport_client_id)
    return _bp_client


def _library_roots() -> list[Path]:
    root = settings.library_path
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def _library_job() -> None:
    try:
        library.scan(db, _library_roots())
    except OSError as e:
        log.warning("Library scan failed: %s", e)


def _download_job() -> None:
    n = library.mark_owned(db)
    if n:
        log.info("Skipped %d tracks already in your library", n)
    if settings.soulseek_enabled:
        length_for = None
        if settings.beatport_enabled:
            length_for = lambda row: playlists.length_for(db, beatport_client(), row)  # noqa: E731
        downloader.run(db, slskd_client(), gap=settings.slskd_search_gap, length_for=length_for)
    _soundcloud_job()


def _soundcloud_job() -> None:
    """Last resort for whatever Soulseek couldn't find."""
    if not settings.soundcloud:
        return
    try:
        n = sc.run(db, sc.SoundCloud(streams=settings.soundcloud_streams), settings.music_path,
                   gap=settings.soundcloud_gap, include_pending=not settings.soulseek_enabled)
        if n:
            log.info("Got %d tracks from SoundCloud", n)
            _file_downloads()
    except OSError as e:
        log.warning("SoundCloud pass failed: %s", e)


def start_download_thread() -> bool:
    if not settings.downloads_enabled or downloader.is_running() or sc.is_running():
        return False
    threading.Thread(target=_download_job, name="downloads", daemon=True).start()
    return True


def _file_downloads() -> None:
    try:
        n = organizer.organize(db, settings.music_path, settings.puid, settings.pgid, settings.clean_tags,
                               check_quality=settings.check_quality)
        if n:
            log.info("Filed %d downloads into set folders", n)
    except OSError as e:
        log.warning("Filing downloads failed: %s", e)


def _soulseek_tick() -> None:
    """Every few minutes: keep the listen port on the VPN's forwarded port, refresh transfers."""
    if not settings.soulseek_enabled:
        _file_downloads()
        if db.soundcloud_candidates(include_pending=True):
            start_download_thread()
        return
    client = slskd_client()
    if settings.gluetun_api_key:
        try:
            log.info("Port sync: %s", sk.sync_port(sk.Gluetun(settings.gluetun_url, settings.gluetun_api_key), client))
        except sk.SoulseekError as e:
            log.warning("Port sync failed: %s", e)
    try:
        downloader.refresh(db, client)
    except sk.SoulseekError as e:
        log.warning("Transfer refresh failed: %s", e)
        return
    _file_downloads()
    if db.downloads("pending") or (settings.soundcloud and db.soundcloud_candidates()):
        start_download_thread()


@asynccontextmanager
async def lifespan(app: FastAPI):
    sched = BackgroundScheduler(timezone=settings.timezone)
    sched.add_job(_scan_job, CronTrigger(day_of_week=settings.scan_day, hour=settings.scan_hour,
                                         timezone=settings.timezone), id="weekly-scan",
                  max_instances=1, coalesce=True)
    if _library_roots():
        sched.add_job(_library_job, CronTrigger(day_of_week=settings.scan_day, hour=max(0, settings.scan_hour - 1),
                                                timezone=settings.timezone), id="library", max_instances=1)
        if not db.meta("library_scanned_at"):
            threading.Thread(target=_library_job, name="library", daemon=True).start()
    if settings.downloads_enabled:
        sched.add_job(_soulseek_tick, IntervalTrigger(minutes=3), id="soulseek",
                      max_instances=1, coalesce=True)
    sched.start()
    app.state.scheduler = sched
    yield
    sched.shutdown(wait=False)


app = FastAPI(title="Trackhound", lifespan=lifespan)


@app.middleware("http")
async def require_password(request: Request, call_next):
    """HTTP basic auth when UI_PASSWORD is set. Any user name works."""
    if settings.ui_password and not _password_ok(request.headers.get("authorization", "")):
        return Response("Password required", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Trackhound", charset="UTF-8"'})
    return await call_next(request)


def _password_ok(header: str) -> bool:
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        _user, _, password = base64.b64decode(value).decode("utf-8").partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return hmac.compare_digest(password.encode(), settings.ui_password.encode())

app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


def _next_run() -> str:
    job = getattr(app.state, "scheduler", None) and app.state.scheduler.get_job("weekly-scan")
    return job.next_run_time.strftime("%a %b %d, %H:%M") if job and job.next_run_time else "not scheduled"


@app.get("/")
def home(request: Request, days: int | None = None, genre: str | None = None, dj: str | None = None,
         sort: str | None = None):
    days = days or settings.lookback_days
    since = date.today() - timedelta(days=days)
    sets = []
    for s in db.recent_sets(since, genre or None):
        name, rest = djnames.dj_for(s["title"], s["found_via"])
        sets.append({**dict(s), "dj": name, "set_name": rest})
    djs = sorted({x["dj"] for x in sets if x["dj"]}, key=str.lower)
    if dj:
        sets = [x for x in sets if x["dj"] == dj]
    if sort == "dj":
        sets.sort(key=lambda x: (not x["dj"], x["dj"].lower(), -(int((x["set_date"] or "0").replace("-", "") or 0))))
    return templates.TemplateResponse(request, "home.html", {
        "sets": sets, "djs": djs, "dj": dj or "", "sort": sort or "",
        "genres": db.all_genres(),
        "genre": genre or "",
        "days": days,
        "runs": db.last_runs(3),
        "running": scanner.is_running(),
        "next_run": _next_run(),
        "picked": len(db.picked_ids()),
        "pending": [s for s in db.recent_sets(since, genre or None) if not s["tracks_fetched_at"]],
    })


@app.get("/set/{set_id}")
def set_page(request: Request, set_id: int):
    s = db.get_set(set_id)
    if s is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "set.html", {"s": s, "tracks": db.tracks_for([set_id])})


@app.post("/set/{set_id}/{flag}")
def toggle(set_id: int, flag: str, value: int = Form(...), back: str = Form("/")):
    if flag not in ("picked", "hidden"):
        raise HTTPException(400)
    db.set_flag(set_id, flag, bool(value))
    return RedirectResponse(back if back.startswith("/") else "/", status_code=303)


@app.post("/scan")
def scan_now():
    start_scan_thread()
    return RedirectResponse("/", status_code=303)


def _rows(set_id: int | None):
    ids = [set_id] if set_id else db.picked_ids()
    if not ids:
        raise HTTPException(400, "No sets picked yet.")
    return db.tracks_for(ids)


def _download(body: str, name: str, media: str) -> Response:
    return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/export/{kind}")
def export(kind: str, set_id: int | None = None):
    rows = _rows(set_id)
    stamp = date.today().isoformat()
    if kind == "csv":
        return _download(exports.full_csv(rows), f"tracklists-{stamp}.csv", "text/csv")
    if kind == "soulseek":
        return _download(exports.soulseek_csv(rows), f"soulseek-{stamp}.csv", "text/csv")
    if kind == "text":
        return PlainTextResponse(exports.text_list(rows))
    if kind == "beatport-links":  # exact track URLs, set order, for the main account
        urls = [x["url"] for x in playlists.links(db, rows)]
        return PlainTextResponse("\n".join(urls) + ("\n" if urls else ""))
    raise HTTPException(404)


@app.get("/beatport")
def beatport(request: Request, set_id: int | None = None):
    ids = [set_id] if set_id else db.picked_ids()
    rows = [r for r in db.tracks_for(ids) if not r["is_id"]]
    return templates.TemplateResponse(request, "beatport.html", {
        "rows": rows, "set_id": set_id, "matches": db.beatport_matches(), "track_key": db.track_key,
        "runs": db.playlist_runs(5), "running": playlists.is_running(),
        "links": playlists.links(db, rows), "track_url": bp.track_url,
    })


@app.post("/beatport/match")
def beatport_match(set_id: int | None = Form(None)):
    if not settings.beatport_enabled:
        raise HTTPException(400, "Beatport isn't set up. Add the throwaway login to .env.")
    rows = _rows(set_id)
    if not playlists.is_running():
        threading.Thread(target=playlists.match_only, args=(db, beatport_client(), rows),
                         name="beatport-match", daemon=True).start()
    return RedirectResponse(f"/beatport?set_id={set_id}" if set_id else "/beatport", status_code=303)


@app.post("/beatport/playlist")
def beatport_playlist(set_id: int | None = Form(None)):
    if not settings.beatport_enabled:
        raise HTTPException(400, "Beatport isn't set up. Add the throwaway login to .env.")
    rows = _rows(set_id)
    if set_id:
        name = (db.get_set(set_id)["title"] or "Set")[:90]
    else:
        name = f"Trackhound picks {date.today().isoformat()}"
    if not playlists.is_running():
        threading.Thread(target=playlists.build, args=(db, beatport_client(), rows, name),
                         name="beatport", daemon=True).start()
    return RedirectResponse(f"/beatport?set_id={set_id}" if set_id else "/beatport", status_code=303)


@app.post("/downloads/queue")
def downloads_queue(set_id: int | None = Form(None)):
    if not settings.downloads_enabled:
        raise HTTPException(400, "Downloads aren't set up. Add SLSKD_API_KEY to .env or turn SOUNDCLOUD on.")
    db.queue_downloads(_rows(set_id))
    start_download_thread()
    return RedirectResponse("/downloads", status_code=303)


@app.post("/downloads/retry")
def downloads_retry():
    db.retry_downloads()
    start_download_thread()
    return RedirectResponse("/downloads", status_code=303)


@app.post("/library/scan")
def library_scan():
    if not library.is_running():
        threading.Thread(target=_library_job, name="library", daemon=True).start()
    return RedirectResponse("/downloads", status_code=303)


@app.get("/downloads")
def downloads_page(request: Request):
    error = None
    if settings.soulseek_enabled:
        try:
            downloader.refresh(db, slskd_client())
        except sk.SoulseekError as e:
            error = str(e)
        _file_downloads()
    return templates.TemplateResponse(request, "downloads.html", {
        "rows": db.downloads(), "counts": db.download_counts(), "enabled": settings.soulseek_enabled,
        "running": downloader.is_running() or sc.is_running(), "error": error,
        "soundcloud": settings.soundcloud, "sc_streams": settings.soundcloud_streams,
        "library_count": db.library_count(), "library_scanned": db.meta("library_scanned_at"),
        "library_running": library.is_running(), "library_roots": len(_library_roots()),
    })


@app.get("/watchlist")
def watchlist(request: Request):
    return templates.TemplateResponse(request, "watchlist.html", {
        "watch": db.watchlist(), "all_genres": ALL_GENRES, "genre_cap": settings.genre_cap,
    })


@app.post("/watchlist/add")
def watch_add(kind: str = Form(...), name: str = Form(""), slug: str = Form(""), cap: str = Form(""),
              mixesdb: str = Form("")):
    if kind not in ("dj", "genre"):
        raise HTTPException(400)
    source = slug or name
    if kind == "genre" and not name:
        name = dict(ALL_GENRES).get(slug, slug)
    clean = scanner.slug_from_input(kind, source)
    if not clean:
        raise HTTPException(400, "Need a name or a 1001Tracklists URL.")
    if kind == "dj":
        category = mixesdb.strip() or name.strip() or None
    else:
        category = GENRE_MAP.get(clean)
    db.add_watch(kind, clean, name or clean, int(cap) if cap.strip().isdigit() else None, category)
    return RedirectResponse("/watchlist", status_code=303)


@app.get("/send")
def send_help(request: Request):
    base = str(request.base_url).rstrip("/")
    return templates.TemplateResponse(request, "send.html", {"bookmarklet": _bookmarklet(base), "base": base})


def _bookmarklet(base: str) -> str:
    js = (
        "(()=>{if(!/(^|\\.)(1001tracklists|beatport)\\.com$/.test(location.hostname)){alert('Open a 1001Tracklists page or a Beatport playlist first');return}"
        f"const w=window.open('{base}/receive','trackhound');"
        "const d={url:location.href,html:document.documentElement.outerHTML};"
        "const f=e=>{if(e.source===w&&e.data==='ready'){w.postMessage(d,'*');removeEventListener('message',f)}};"
        "addEventListener('message',f)})()"
    )
    return "javascript:" + js


def _after_beatport_import(set_id: int) -> None:
    """Exact names and lengths from Beatport (throwaway, by id), then queue the downloads."""
    if settings.beatport_enabled:
        try:
            n = bpimport.resolve(db, beatport_client(), set_id)
            log.info("Beatport playlist: looked up %d tracks", n)
        except Exception as e:  # a lookup failure shouldn't stop the downloads
            log.warning("Beatport playlist lookup failed: %s", e)
    if settings.downloads_enabled:
        db.queue_downloads(_rows(set_id))
        start_download_thread()


@app.get("/receive")
def receive(request: Request):
    return templates.TemplateResponse(request, "receive.html", {})


@app.post("/import")
def import_page(payload: dict = Body(...)):
    url, html = payload.get("url", ""), payload.get("html", "")
    if not isinstance(url, str) or not isinstance(html, str) or len(html) > 10_000_000:
        raise HTTPException(400, "Bad payload")
    if bpimport.is_beatport(url):
        try:
            result = bpimport.import_page(db, url, html)
        except bpimport.BeatportImportError as e:
            return JSONResponse({"error": str(e)}, 422)
        result["downloading"] = settings.downloads_enabled
        result["lookup"] = settings.beatport_enabled
        threading.Thread(target=_after_beatport_import, args=(result["set_id"],),
                         name="bp-import", daemon=True).start()
        return result
    try:
        result = importer.import_page(db, url, html, settings.mixesdb_lookback_days)
    except ChallengeError:
        return JSONResponse({"error": "That page was a captcha, not the content. Solve it in your browser, then send again."}, 422)
    except importer.ImportError_ as e:
        return JSONResponse({"error": str(e)}, 422)
    return result


@app.post("/watchlist/{watch_id}/mixesdb")
def watch_mixesdb(watch_id: int, mixesdb: str = Form("")):
    cleaned = ", ".join(c.strip() for c in mixesdb.split(",") if c.strip())
    db.set_watch_mixesdb(watch_id, cleaned or None)
    return RedirectResponse("/watchlist", status_code=303)


@app.post("/watchlist/{watch_id}/remove")
def watch_remove(watch_id: int):
    db.remove_watch(watch_id)
    return RedirectResponse("/watchlist", status_code=303)
