"""FastAPI application: JSON API, HLS proxy routes and the static web UI."""

from __future__ import annotations

import ipaddress
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from . import extract
from .extract import ExtractTimeout, NoStreamFound, Resolved
from .proxy import Relay, Remuxer, b64url_decode
from .store import Store, Stream, utcnow_iso

log = logging.getLogger("streamslinger")

DEFAULT_WEB_DIR = Path(__file__).resolve().parent.parent / "web"

PLACEHOLDER_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>StreamSlinger</title></head>
<body style="font-family:sans-serif;max-width:40em;margin:3em auto">
<h1>StreamSlinger</h1>
<p>The web UI is not installed. The API is available at <code>/api/streams</code>.</p>
</body></html>
"""


def error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status)


def base_url(request: Request) -> str:
    """Absolute base URL as seen by the client (honours X-Forwarded-*)."""

    def first(value: str | None) -> str | None:
        return value.split(",")[0].strip() if value else None

    proto = first(request.headers.get("x-forwarded-proto")) or request.url.scheme
    host = first(request.headers.get("x-forwarded-host")) or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


def normalize_url(raw: object) -> str | None:
    """Return a cleaned http(s) URL, or None if it isn't one."""
    if not isinstance(raw, str):
        return None
    url = raw.strip()
    if not url or any(c.isspace() for c in url):
        return None
    if "://" not in url:
        url = "https://" + url  # people paste "twitch.tv/foo"
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." not in host and host != "localhost":
            return None
    return url


def create_app(
    store: Store | None = None,
    resolver: Callable[[str], Awaitable[Resolved]] | None = None,
    http_client: httpx.AsyncClient | None = None,
    web_dir: Path | str | None = None,
) -> FastAPI:
    """App factory; tests inject a temp store, fake resolver and mock transport."""
    resolver = resolver or extract.resolve
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state["store"] = store or Store()
        client = http_client or httpx.AsyncClient(
            follow_redirects=True,
            timeout=httpx.Timeout(20.0, connect=10.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=20),
        )
        remuxer = Remuxer()
        remuxer.start_reaper()
        state["relay"] = Relay(state["store"], client, resolver, remuxer)
        try:
            yield
        finally:
            await remuxer.close()
            if http_client is None:
                await client.aclose()

    app = FastAPI(title="StreamSlinger", version=__version__, lifespan=lifespan)

    def get_store() -> Store:
        return state["store"]

    def get_relay() -> Relay:
        return state["relay"]

    # ------------------------------------------------------------------ API
    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__}

    @app.get("/api/streams")
    async def list_streams(request: Request):
        st = get_store()
        base = base_url(request)
        return {"items": [s.public(base) for s in st.list()], "live_id": st.live_id}

    @app.post("/api/streams")
    async def create_stream(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        url = normalize_url(body.get("url") if isinstance(body, dict) else None)
        if url is None:
            return error(400, "invalid_url", "Please paste a full http(s) URL.")
        try:
            res = await resolver(url)
        except ExtractTimeout as exc:
            return error(504, "timeout", f"Timed out looking for a stream: {exc}")
        except NoStreamFound as exc:
            return error(422, "no_stream_found", str(exc) or "No playable stream found on that page.")
        except Exception as exc:  # noqa: BLE001 - surface anything else as "not found"
            log.exception("resolve failed for %s", url)
            return error(422, "no_stream_found", f"Extraction failed: {exc}")

        stream = Stream(
            id="",
            source_url=url,
            title=res.title or urlsplit(url).hostname or url,
            kind=res.kind,
            method=res.method,
            is_live=res.is_live,
            created_at=utcnow_iso(),
            upstream_url=res.url,
            headers=dict(res.headers),
        )
        # Replacing an existing entry for the same page: drop its old remux.
        old = next((s for s in get_store().list() if s.source_url == url), None)
        if old is not None:
            await get_relay().remuxer.stop(old.id)
        stream = get_store().add(stream, make_live=True)
        return JSONResponse(stream.public(base_url(request)), status_code=201)

    @app.delete("/api/streams/{stream_id}")
    async def delete_stream(stream_id: str):
        if not get_store().delete(stream_id):
            return error(404, "not_found", "No such stream.")
        await get_relay().remuxer.stop(stream_id)
        return Response(status_code=204)

    @app.post("/api/streams/{stream_id}/live")
    async def make_live(stream_id: str, request: Request):
        s = get_store().set_live(stream_id)
        if s is None:
            return error(404, "not_found", "No such stream.")
        return s.public(base_url(request))

    # ---------------------------------------------------------------- media
    @app.api_route("/live.m3u8", methods=["GET", "HEAD"])
    @app.api_route("/live", methods=["GET", "HEAD"])
    async def live(request: Request):
        live_id = get_store().live_id
        if not live_id:
            return error(404, "not_found", "No live channel selected.")
        return RedirectResponse(f"{base_url(request)}/s/{live_id}/index.m3u8", status_code=302)

    @app.get("/s/{stream_id}/index.m3u8")
    async def playlist(stream_id: str, request: Request):
        s = get_store().get(stream_id)
        if s is None:
            return error(404, "not_found", "No such stream.")
        return await get_relay().index(s, base_url(request))

    @app.get("/s/{stream_id}/p")
    async def part(stream_id: str, u: str, request: Request):
        s = get_store().get(stream_id)
        if s is None:
            return error(404, "not_found", "No such stream.")
        try:
            upstream = b64url_decode(u)
        except (ValueError, UnicodeDecodeError):
            return error(400, "bad_request", "Malformed u parameter.")
        if urlsplit(upstream).scheme not in ("http", "https"):
            return error(400, "bad_request", "Only http(s) upstreams are allowed.")
        return await get_relay().part(s, upstream, base_url(request), request.headers.get("range"))

    # Not in the contract table: segments produced by the dash/file remuxer.
    @app.get("/s/{stream_id}/remux/{name}")
    async def remux_segment(stream_id: str, name: str):
        return get_relay().remuxer.segment(stream_id, name)

    # ------------------------------------------------------------------ web
    wdir = Path(web_dir or os.environ.get("WEB_DIR") or DEFAULT_WEB_DIR)
    if (wdir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=wdir, html=True), name="web")
    else:
        log.warning("web UI not found at %s; serving placeholder", wdir)

        @app.get("/", response_class=HTMLResponse)
        async def placeholder():
            return PLACEHOLDER_HTML

    return app


logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

app = create_app()
