"""Web UI and scheduler. Run with: uvicorn app.main:app --host 0.0.0.0 --port 8080"""
from __future__ import annotations

import json
import logging
import threading
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import beatport as bp
from . import discovery, djnames, downloader, exports, importer, organizer, playlists, scanner
from . import soundcloud as sc
from . import youtube as yt
from . import bpimport, library, security, spotify
from . import slskd as sk
from .config import EDITABLE, Field, parse, settings
from .db import DB
from .mixesdb import GENRE_MAP
from .parser import ChallengeError
from .seed import ALL_GENRES, seed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("scanner")

HERE = Path(__file__).parent
db = DB(settings.db_path)
settings.apply(db.app_settings())
if settings.seed_watchlist:
    seed(db)
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.globals["beatport_url"] = exports.beatport_search_url


def _refresh_globals() -> None:
    templates.env.globals["soulseek_enabled"] = settings.soulseek_enabled
    templates.env.globals["beatport_enabled"] = settings.beatport_enabled
    templates.env.globals["downloads_enabled"] = settings.downloads_enabled


_refresh_globals()
templates.env.globals["review_count"] = lambda: db.review_count()
templates.env.globals["mmss"] = sk.mmss
templates.env.filters["fromjson"] = lambda s: json.loads(s) if s else {}


def _scan_job() -> None:
    discovery.refresh(db)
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
        downloader.run(db, slskd_client(), gap=settings.slskd_search_gap, length_for=length_for,
                       versions=settings.versions, lossy=settings.soulseek_lossy)
    _soundcloud_job()
    _youtube_job()


def _soundcloud_job() -> None:
    """Last resort for whatever Soulseek couldn't find."""
    if not settings.soundcloud:
        return
    try:
        n = sc.run(db, sc.SoundCloud(streams=settings.soundcloud_streams), settings.music_path,
                   gap=settings.soundcloud_gap, include_pending=not settings.soulseek_enabled,
                   versions=settings.versions)
        if n:
            log.info("Got %d tracks from SoundCloud", n)
            _file_downloads()
    except OSError as e:
        log.warning("SoundCloud pass failed: %s", e)


def _youtube_job() -> None:
    """Very last resort, opt-in: YouTube Music, for whatever nothing else found."""
    if not settings.youtube:
        return
    try:
        n = yt.run(db, yt.YouTube(), settings.music_path, settings.soundcloud, gap=settings.soundcloud_gap,
                   include_pending=not settings.soulseek_enabled and not settings.soundcloud,
                   versions=settings.versions)
        if n:
            log.info("Got %d tracks from YouTube Music", n)
            _file_downloads()
    except OSError as e:
        log.warning("YouTube pass failed: %s", e)


def _fallback_waiting(include_pending: bool = False) -> bool:
    if settings.soundcloud and db.soundcloud_candidates(include_pending):
        return True
    return settings.youtube and bool(db.youtube_candidates(settings.soundcloud, include_pending))


def start_download_thread() -> bool:
    if not settings.downloads_enabled or downloader.is_running() or sc.is_running() or yt.is_running():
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
    if not settings.downloads_enabled:
        return
    if not settings.soulseek_enabled:
        _file_downloads()
        if _fallback_waiting(include_pending=True):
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
    if db.downloads("pending") or _fallback_waiting():
        start_download_thread()


def _scan_trigger() -> CronTrigger:
    return CronTrigger(day_of_week=settings.scan_day, hour=settings.scan_hour, timezone=settings.timezone)


def _library_trigger() -> CronTrigger:
    return CronTrigger(day_of_week=settings.scan_day, hour=max(0, settings.scan_hour - 1),
                       timezone=settings.timezone)


@asynccontextmanager
async def lifespan(app: FastAPI):
    sched = BackgroundScheduler(timezone=settings.timezone)
    sched.add_job(_scan_job, _scan_trigger(), id="weekly-scan", max_instances=1, coalesce=True)
    library.ensure_keys(db)
    if _library_roots():
        sched.add_job(_library_job, _library_trigger(), id="library", max_instances=1)
        if not db.meta("library_scanned_at"):
            threading.Thread(target=_library_job, name="library", daemon=True).start()
    # Always scheduled; it does nothing while downloads are off (they can be switched on
    # from the Settings page without a restart).
    sched.add_job(_soulseek_tick, IntervalTrigger(minutes=3), id="soulseek",
                  max_instances=1, coalesce=True)
    sched.add_job(discovery.refresh, IntervalTrigger(hours=6), args=[db], id="feed-scan",
                  max_instances=1, coalesce=True)
    sched.start()
    app.state.scheduler = sched
    yield
    sched.shutdown(wait=False)


app = FastAPI(title="Trackhound", lifespan=lifespan)


_passwords = security.PasswordCheck()

# Icons stay reachable without the password: phones fetch them without credentials,
# and they are the same files as in the public repo.
PUBLIC_PATHS = {"/favicon.ico", "/static/logo.svg", "/static/apple-touch-icon.png",
                "/static/icon-192.png", "/static/icon-512.png", "/static/manifest.webmanifest"}


@app.middleware("http")
async def guard(request: Request, call_next):
    """HTTP basic auth when a UI password is set (.env or Settings page; any user name),
    and no state-changing requests from other sites' pages."""
    stored = db.meta("ui_password_hash") or None
    if request.url.path not in PUBLIC_PATHS and _passwords.required(settings.ui_password, stored) and \
            not _passwords.ok(request.headers.get("authorization", ""), settings.ui_password, stored):
        return Response("Password required", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Trackhound", charset="UTF-8"'})
    if security.cross_site(request.method, request.headers.get("host"),
                           request.headers.get("origin"), request.headers.get("referer")):
        return Response("Blocked: this request came from another site's page.", status_code=403)
    return await call_next(request)

app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return RedirectResponse("/static/logo.svg", status_code=308)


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


@app.post("/downloads/review")
def downloads_review(action: str = Form("approve"), ids: list[int] = Form([]), one: str = Form("")):
    """Your call on 'another version' offers: approve takes it, reject keeps searching for
    the exact version (SoundCloud/YouTube still get their turn)."""
    if one:
        action, _, rid = one.partition(":")
        ids = [int(rid)]
    client = None
    for rid in ids:
        row = db.download(rid)
        if not row or row["state"] != "review":
            continue
        offer = json.loads(row["offer"] or "{}")
        if action == "reject":
            db.update_download(rid, state="not_found", version_ok=0, offer=None,
                               message=f"Other version turned down ({offer.get('source', '?')})")
            continue
        src = offer.get("source")
        if src == "soulseek":
            try:
                client = client or slskd_client()
                client.enqueue(offer["username"], offer["filename"], offer["size"])
                db.update_download(rid, state="queued", version_ok=1, offer=None, percent=0,
                                   username=offer["username"], filename=offer["filename"],
                                   fmt=offer.get("fmt"), size=offer["size"], message="Other version, OK'd by you")
            except (sk.SoulseekError, KeyError) as e:
                # The peer may be gone. Search again, this time taking another version.
                db.update_download(rid, state="pending", version_ok=1, offer=None,
                                   message=f"OK'd; offer gone ({e}), searching again")
        elif src == "soundcloud":
            db.update_download(rid, state="not_found", version_ok=1, offer=None, sc_checked=None,
                               message="Other version OK'd, fetching from SoundCloud")
        else:
            db.update_download(rid, state="not_found", version_ok=1, offer=None, yt_checked=None,
                               message="Other version OK'd, fetching from YouTube Music")
    start_download_thread()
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
        "soundcloud": settings.soundcloud, "sc_streams": settings.soundcloud_streams, "youtube": settings.youtube,
        "lossy": settings.soulseek_lossy,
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


# Services the Send to Trackhound bookmark works on: key -> (name, what it reads, JS
# test for the page's host, JS that builds the payload {url, html}).
SEND_SERVICES = {
    "1001tracklists": ("1001Tracklists", "tracklists, and DJ or genre pages (adds their recent sets)",
                       "/(^|\\.)1001tracklists\\.com$/.test(h)",
                       "d={url:location.href,html:document.documentElement.outerHTML}"),
    "beatport": ("Beatport", "playlists (yours or anyone's)",
                 "/(^|\\.)beatport\\.com$/.test(h)",
                 "d={url:location.href,html:document.documentElement.outerHTML}"),
    "spotify": ("Spotify", "public playlists and albums, first 100 tracks (no Spotify account needed)",
                "h==='open.spotify.com'",
                "{const m=location.pathname.match(/\\/(playlist|album)\\/([A-Za-z0-9]+)/);"
                "if(!m){w.close();alert('Open a Spotify playlist or album first');return}"
                "d={url:location.href,html:await (await fetch('/embed/'+m[1]+'/'+m[2])).text()}}"),
}


def send_services() -> list[str]:
    saved = db.meta("send_services")
    keys = saved.split(",") if saved is not None else list(SEND_SERVICES)
    return [k for k in keys if k in SEND_SERVICES]


@app.get("/send")
def send_help(request: Request, saved: int = 0):
    base = str(request.base_url).rstrip("/")
    chosen = send_services()
    return templates.TemplateResponse(request, "send.html", {
        "bookmarklet": _bookmarklet(base, chosen) if chosen else None, "base": base, "saved": saved,
        "services": SEND_SERVICES, "chosen": chosen})


@app.post("/send/services")
def send_services_save(services: list[str] = Form([])):
    db.set_meta("send_services", ",".join(k for k in SEND_SERVICES if k in services))
    return RedirectResponse("/send?saved=1", status_code=303)


def _bookmarklet(base: str, services: list[str]) -> str:
    names = " / ".join(SEND_SERVICES[k][0] for k in services)
    branches = "else ".join(f"if({SEND_SERVICES[k][2]}){{{SEND_SERVICES[k][3]}}}" for k in services)
    js = (
        "(async()=>{const h=location.hostname;"
        f"if(!({' || '.join(SEND_SERVICES[k][2] for k in services)})){{alert('Open a {names} page first');return}}"
        # Open the window first: browsers block pop-ups opened after an await.
        f"const w=window.open('{base}/receive','trackhound');let d;"
        f"{branches}"
        "const f=e=>{if(e.source===w&&e.data==='ready'){w.postMessage(d,'*');removeEventListener('message',f)}};"
        "addEventListener('message',f)})()"
    )
    return "javascript:" + js


@app.post("/import/csv")
async def import_csv(file: UploadFile = File(...)):
    data = await file.read(5_000_001)
    if len(data) > 5_000_000:
        raise HTTPException(400, "That CSV is over 5 MB.")
    try:
        result = spotify.import_csv(db, file.filename or "playlist.csv", data)
    except spotify.SpotifyImportError as e:
        raise HTTPException(422, str(e))
    threading.Thread(target=_after_spotify_import, args=(result["set_id"],), name="sp-import", daemon=True).start()
    return RedirectResponse(f"/set/{result['set_id']}", status_code=303)


def _after_spotify_import(set_id: int) -> None:
    """Beatport as the source of truth (exact names, mix, length), then queue the downloads."""
    if settings.beatport_enabled:
        try:
            n = spotify.resolve(db, beatport_client(), set_id)
            log.info("Spotify playlist: matched %d tracks on Beatport", n)
        except Exception as e:  # a lookup failure shouldn't stop the downloads
            log.warning("Spotify playlist Beatport lookup failed: %s", e)
    if settings.downloads_enabled:
        db.queue_downloads(_rows(set_id))
        start_download_thread()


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
    if spotify.is_spotify(url):
        try:
            result = spotify.import_page(db, url, html)
        except spotify.SpotifyImportError as e:
            return JSONResponse({"error": str(e)}, 422)
        result["downloading"] = settings.downloads_enabled
        result["lookup"] = settings.beatport_enabled
        threading.Thread(target=_after_spotify_import, args=(result["set_id"],),
                         name="sp-import", daemon=True).start()
        return result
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


@app.get("/discover")
def inbox(request: Request):
    return templates.TemplateResponse(request, "discover.html", {
        "items": discovery.pending(db), "channels": db.meta("channels") or "",
        "festivals": discovery.festival_list(db), "today": date.today().isoformat(),
        "status": db.meta("feed_status"), "running": discovery.feed_lock.locked() or scanner.is_running(),
    })


@app.post("/discover/scan")
def discover_now():
    start_scan_thread()
    return RedirectResponse("/discover", status_code=303)


@app.post("/discover/dismiss")
def dismiss_discovery(source_id: str = Form(...)):
    with db.conn() as c:
        c.execute("UPDATE discoveries SET dismissed=1 WHERE source_id=?", (source_id,))
    return RedirectResponse("/discover", status_code=303)


@app.post("/discover/channels")
def discovery_channels(channels: str = Form("")):
    values = list(dict.fromkeys(channels.split()))
    if len(values) > 30 or any(not discovery.CHANNEL_ID.fullmatch(x) for x in values):
        raise HTTPException(422, "Enter up to 30 YouTube channel IDs beginning with UC.")
    db.set_meta("channels", "\n".join(values))
    return RedirectResponse("/discover", status_code=303)


@app.post("/discover/festival")
def watch_festival(name: str = Form(...), day: str = Form(""), remove: bool = Form(False)):
    name = " ".join(name.split())
    if not discovery.words(name) or "|" in name or len(name) > 80:
        raise HTTPException(422, "Enter a short festival name without a vertical bar.")
    if day:
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            raise HTTPException(422, "Enter a valid start date.")
    festivals = dict(discovery.festival_list(db))
    if remove:
        festivals.pop(name, None)
    else:
        festivals[name] = day
    db.set_meta("festivals", "\n".join(f"{n}|{d}" for n, d in sorted(festivals.items(), key=lambda p: p[1])))
    return RedirectResponse("/discover", status_code=303)


# --- settings ----------------------------------------------------------------------

def _shown(f: Field, value) -> str:
    if f.kind == "bool":
        return "on" if value else "off"
    return dict(f.choices).get(value, str(value)) if f.kind == "choice" else str(value)


def _settings_rows() -> list[dict]:
    rows = []
    for f in EDITABLE:
        default = getattr(settings.base, f.name)
        rows.append({"f": f, "value": getattr(settings, f.name), "default": _shown(f, default),
                     "changed": f.name in settings.overrides})
    return rows


def _env_only() -> list[tuple[str, str, str]]:
    """(label, value, .env name) for what only .env/docker-compose can change."""
    s = settings
    yes = lambda v: "set" if v else "not set"  # noqa: E731
    return [
        ("Time zone", s.timezone, "TZ"),
        ("Soulseek API key", yes(s.slskd_api_key), "SLSKD_API_KEY"),
        ("slskd address", s.slskd_url, "SLSKD_URL"),
        ("VPN port sync key", yes(s.gluetun_api_key), "GLUETUN_API_KEY"),
        ("Beatport throwaway login", yes(s.beatport_enabled), "BEATPORT_USERNAME / _PASSWORD"),
        ("Music folder (in the container)", str(s.music_path), "MUSIC_DIR + compose mount"),
        ("Library folders", ", ".join(p.name for p in _library_roots()) or "none", "LIBRARY_DIR_1..3"),
        ("File owner", f"{s.puid}:{s.pgid}", "PUID / PGID"),
    ]


@app.get("/settings")
def settings_page(request: Request, saved: int = 0, error: str = ""):
    groups: dict[str, list[dict]] = {}
    for r in _settings_rows():
        groups.setdefault(r["f"].group, []).append(r)
    return templates.TemplateResponse(request, "settings.html", {
        "groups": groups, "env_only": _env_only(), "saved": saved, "error": error,
        "password_env": bool(settings.ui_password), "password_set": bool(db.meta("ui_password_hash")),
    })


@app.post("/settings")
async def settings_save(request: Request):
    form = await request.form()
    raw: dict[str, str | None] = {}
    for f in EDITABLE:
        if form.get(f"reset_{f.name}"):
            raw[f.name] = None
            continue
        value = form.get(f.name)
        if f.kind == "bool":
            value = "1" if value else "0"
        try:
            parsed = parse(f, value)
        except ValueError as e:
            return RedirectResponse(f"/settings?error={quote(str(e))}", status_code=303)
        # Only keep an override when it differs from .env, so .env changes still show through.
        same = parsed == getattr(settings.base, f.name)
        raw[f.name] = None if same else str(value)
    old = (settings.scan_day, settings.scan_hour)
    db.save_app_settings(raw)
    settings.apply(db.app_settings())
    _refresh_globals()
    sched = getattr(app.state, "scheduler", None)
    if sched and (settings.scan_day, settings.scan_hour) != old:
        sched.reschedule_job("weekly-scan", trigger=_scan_trigger())
        if sched.get_job("library"):
            sched.reschedule_job("library", trigger=_library_trigger())
    log.info("Settings saved: %s", {k: v for k, v in settings.overrides.items()})
    return RedirectResponse("/settings?saved=1", status_code=303)


@app.post("/settings/password")
def settings_password(new: str = Form(""), confirm: str = Form(""), remove: str = Form("")):
    if settings.ui_password:
        return RedirectResponse("/settings?error=" + quote("The password is set in .env (UI_PASSWORD); change it there."),
                                status_code=303)
    if remove:
        db.set_meta("ui_password_hash", "")
        return RedirectResponse("/settings?saved=1", status_code=303)
    if len(new) < 8:
        return RedirectResponse("/settings?error=" + quote("Use at least 8 characters."), status_code=303)
    if new != confirm:
        return RedirectResponse("/settings?error=" + quote("The two passwords don't match."), status_code=303)
    db.set_meta("ui_password_hash", security.hash_password(new))
    return RedirectResponse("/settings?saved=1", status_code=303)
