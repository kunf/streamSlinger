"""FastAPI application: JSON API, HLS proxy routes and the static web UI."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import time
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
from .proxy import Relay, Remuxer, b64url_decode, make_chrome_session
from .store import Store, Stream, utcnow_iso

log = logging.getLogger("streamslinger")

# Short git commit of the image (set by CI), so you can tell which build runs.
BUILD = os.environ.get("STREAMSLINGER_REVISION", "local")[:7]

DEFAULT_WEB_DIR = Path(__file__).resolve().parent.parent / "web"

PLACEHOLDER_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>StreamSlinger</title></head>
<body style="font-family:sans-serif;max-width:40em;margin:3em auto">
<h1>StreamSlinger</h1>
<p>The web UI is not installed. The API is available at <code>/api/streams</code>.</p>
</body></html>
"""


REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CANCEL_TTL = 600.0  # seconds a cancelled request id is remembered
CANCEL_MAX = 1000  # cap on remembered ids (LAN, no auth: don't grow unbounded)


class Cancellations:
    """Cancelled ``request_id``s (TTL'd) and the extraction task running for each.

    A DELETE may arrive before the POST registers its task (or even before the
    POST arrives at all), so a cancelled id is remembered for ``CANCEL_TTL``.
    """

    def __init__(self, ttl: float = CANCEL_TTL, max_ids: int = CANCEL_MAX):
        self.ttl, self.max_ids = ttl, max_ids
        self._cancelled: dict[str, float] = {}  # id -> expiry (monotonic)
        self._running: dict[str, asyncio.Task] = {}

    def _prune(self) -> None:
        now = time.monotonic()
        for rid, expiry in list(self._cancelled.items()):
            if expiry <= now:
                del self._cancelled[rid]
        while len(self._cancelled) > self.max_ids:  # dicts keep insertion order
            del self._cancelled[next(iter(self._cancelled))]

    def is_cancelled(self, rid: str | None) -> bool:
        if not rid:
            return False
        self._prune()
        return rid in self._cancelled

    def cancel(self, rid: str) -> None:
        self._cancelled.pop(rid, None)
        self._cancelled[rid] = time.monotonic() + self.ttl
        self._prune()
        task = self._running.get(rid)
        if task is not None and not task.done():
            task.cancel()

    def register(self, rid: str, task: asyncio.Task) -> None:
        self._running[rid] = task

    def unregister(self, rid: str, task: asyncio.Task) -> None:
        if self._running.get(rid) is task:
            del self._running[rid]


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
    cancels = Cancellations()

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
        # Tests inject a mock httpx transport; don't bypass it with curl.
        chrome = make_chrome_session() if http_client is None else None
        state["relay"] = Relay(state["store"], client, resolver, remuxer, chrome=chrome)
        try:
            yield
        finally:
            await remuxer.close()
            if http_client is None:
                await client.aclose()
            if chrome is not None:
                await chrome.close()

    app = FastAPI(title="StreamSlinger", version=__version__, lifespan=lifespan)

    def get_store() -> Store:
        return state["store"]

    def get_relay() -> Relay:
        return state["relay"]

    # ------------------------------------------------------------------ API
    @app.get("/api/health")
    async def health():
        return {"ok": True, "version": __version__, "build": BUILD}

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
        rid = body.get("request_id")
        if rid is not None and (not isinstance(rid, str) or not REQUEST_ID.match(rid)):
            return error(400, "invalid_request_id", "request_id must be 1-64 characters of A-Z a-z 0-9 _ -.")

        def cancelled() -> JSONResponse:
            return error(409, "cancelled", "The request was cancelled.")

        if cancels.is_cancelled(rid):
            return cancelled()
        task = asyncio.ensure_future(resolver(url))
        if rid:
            cancels.register(rid, task)
        try:
            res = await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if cancels.is_cancelled(rid) and not (current and current.cancelling()):
                return cancelled()
            raise  # the client went away / server shutting down
        except Exception as exc:  # noqa: BLE001
            if cancels.is_cancelled(rid):
                return cancelled()
            if isinstance(exc, ExtractTimeout):
                return error(504, "timeout", f"Timed out looking for a stream: {exc}")
            if isinstance(exc, NoStreamFound):
                return error(422, "no_stream_found", str(exc) or "No playable stream found on that page.")
            log.exception("resolve failed for %s", url)  # surface anything else as "not found"
            return error(422, "no_stream_found", f"Extraction failed: {exc}")
        finally:
            if rid:
                cancels.unregister(rid, task)
        if cancels.is_cancelled(rid):
            return cancelled()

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
        if cancels.is_cancelled(rid):  # cancelled while the old remux stopped
            return cancelled()
        stream = get_store().add(stream, make_live=True)
        return JSONResponse(stream.public(base_url(request)), status_code=201)

    @app.delete("/api/requests/{request_id}")
    async def cancel_request(request_id: str):
        """Cancel a pending POST /api/streams by its request_id. Always 204."""
        if REQUEST_ID.match(request_id):
            cancels.cancel(request_id)
        return Response(status_code=204)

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

    @app.post("/api/streams/{stream_id}/mode")
    async def set_mode(stream_id: str, request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        mode = body.get("mode") if isinstance(body, dict) else None
        if mode not in ("auto", "direct", "remux"):
            return error(400, "invalid_mode", "mode must be auto, direct or remux.")
        s = get_store().set_mode(stream_id, mode)
        if s is None:
            return error(404, "not_found", "No such stream.")
        await get_relay().remuxer.stop(stream_id)  # next playlist request starts fresh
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
        return await get_relay().index(s, base_url(request), internal_base(request))

    # The relayed upstream playlist, never remuxed. Compatibility mode's ffmpeg
    # reads this (best=1 keeps only the top variant); also handy for testing.
    @app.get("/s/{stream_id}/direct.m3u8")
    async def direct_playlist(stream_id: str, request: Request, best: int = 0):
        s = get_store().get(stream_id)
        if s is None:
            return error(404, "not_found", "No such stream.")
        return await get_relay().direct_index(s, base_url(request), best_only=bool(best))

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

    # ---------------------------------------------------------------- debug
    # What the headless browser saw on the last page where no stream was found.
    @app.get("/api/debug/last")
    async def debug_last_json():
        from .extract.browser import debug_dir

        f = debug_dir() / "last-failure.json"
        if not f.is_file():
            return error(404, "not_found", "no failed lookup recorded yet")
        return Response(f.read_bytes(), media_type="application/json")

    @app.get("/api/debug/last.png")
    async def debug_last_png():
        from .extract.browser import debug_dir

        f = debug_dir() / "last-failure.png"
        if not f.is_file():
            return error(404, "not_found", "no screenshot recorded")
        return Response(f.read_bytes(), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/debug", response_class=HTMLResponse)
    async def debug_page():
        st = get_store()
        live = st.get(st.live_id) if st.live_id else None
        return render_debug_page(live, get_relay())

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


def internal_base(request: Request) -> str | None:
    """Loopback URL of the socket this request arrived on (for ffmpeg)."""
    if os.environ.get("INTERNAL_BASE"):
        return os.environ["INTERNAL_BASE"]
    server = request.scope.get("server")
    return f"http://127.0.0.1:{server[1]}" if server and server[1] else None


_MEDIA_HINT = re.compile(r"\.(m3u8|mpd|mp4|ts|m4s)(\?|$)|mpegurl|dash|/hls/|playlist|manifest|chunklist|master", re.I)


def render_stream_section(stream, relay) -> str:
    """Live channel diagnostics: how it's played and what upstream answered."""
    import html

    if stream is None:
        return "<h2>Live channel</h2><p>Nothing on the channel.</p>"
    esc = html.escape
    remux = relay.use_remux(stream)
    job = relay.remuxer.jobs.get(stream.id)
    ff = ""
    if job is not None:
        state = "running" if job.proc.returncode is None else f"exited with code {job.proc.returncode}"
        tail = job.stderr_tail.decode(errors="replace").strip() or "(no warnings)"
        ff = f"<p><b>ffmpeg:</b> {state}</p><pre>{esc(tail[-1500:])}</pre>"
    rows = "".join(
        f"<tr class='{'bad' if not str(e['status']).startswith(('2', 'ok')) else ''}'><td>{e['t']}</td><td>{esc(e['what'])}</td>"
        f"<td>{esc(str(e['status']))}</td><td>{esc(e['extra'])}</td><td>{esc(e['url'])}</td></tr>"
        for e in reversed(relay.events.get(stream.id, []))
    )
    snaps = "".join(
        f"<h3>{esc(name)} playlist (as upstream sent it)</h3><pre>{esc(text)}</pre>"
        for name, text in relay.snapshots.get(stream.id, {}).items()
    )
    buttons = "".join(
        f"<button type='button' data-mode='{m}'{' aria-pressed=true' if stream.mode == m else ''}>{label}</button> "
        for m, label in (("auto", "Auto"), ("remux", "Compatibility (ffmpeg)"), ("direct", "Direct relay"))
    )
    return f"""<h2>Live channel</h2>
<p><b>{esc(stream.title)}</b><br>Found by: {esc(stream.method)} · type: {esc(stream.kind)} · live: {stream.is_live}
<br>Playback: <b>{'compatibility (ffmpeg remux)' if remux else 'direct relay'}</b> (setting: {esc(stream.mode)})
<br>Upstream host: {esc(urlsplit(stream.upstream_url).hostname or '')}
<br>Upstream client: {esc(relay.client_for.get(stream.id) or ('chrome-like, falls back to plain' if relay.chrome is not None and stream.method == 'browser' else 'plain'))}</p>
<p>If VLC freezes or has no sound, try the other playback mode, then reopen the channel in VLC.<br>{buttons}</p>
<script>document.querySelectorAll('[data-mode]').forEach(b => b.onclick = async () => {{
  const r = await fetch('/api/streams/{esc(stream.id)}/mode', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{mode: b.dataset.mode}})}});
  if (r.ok) location.reload(); else alert('Could not change mode');
}});</script>
{ff}
<h3>Recent upstream requests (newest first; problems in red)</h3>
<table><tr><th>Time</th><th>What</th><th>Status</th><th>Info</th><th>URL</th></tr>{rows or "<tr><td colspan=5>Nothing yet. Start playing in VLC, then reload this page.</td></tr>"}</table>
{snaps}"""


def render_debug_page(stream=None, relay=None) -> str:
    """Small self-contained page: live channel diagnostics + last failed lookup."""
    import html
    import json

    from .extract.browser import debug_dir

    f = debug_dir() / "last-failure.json"
    if not f.is_file():
        body = "<h2>Last failed lookup</h2><p>None recorded yet.</p>"
    else:
        info = json.loads(f.read_text("utf-8"))
        rows = []
        for r in info.get("responses", []):
            hit = bool(_MEDIA_HINT.search(r.get("url", "") + " " + r.get("content_type", "")))
            rows.append(
                f"<tr class='{'hit' if hit else ''}'><td>{r.get('status')}</td><td>{html.escape(r.get('type', ''))}</td>"
                f"<td>{html.escape(r.get('content_type', ''))}</td><td>{html.escape(r.get('url', ''))}</td></tr>"
            )
        frames = "".join(f"<li>{html.escape(u)}</li>" for u in info.get("frames", []))
        body = (
            f"<h2>Last failed lookup</h2><p><b>Page:</b> {html.escape(info.get('source_url', ''))}<br><b>Ended on:</b> {html.escape(info.get('final_url', ''))}"
            f"<br><b>Title:</b> {html.escape(info.get('title', ''))}<br><b>When:</b> {html.escape(info.get('time', ''))} (UTC)</p>"
            f"<img src='/api/debug/last.png?t={html.escape(info.get('time', ''))}' alt='Screenshot of the page as the server saw it'>"
            f"<h3>Frames</h3><ol>{frames}</ol>"
            f"<h3>Network ({len(rows)} responses; likely media highlighted)</h2>"
            f"<table><tr><th>Status</th><th>Type</th><th>Content-Type</th><th>URL</th></tr>{''.join(rows)}</table>"
        )
    stream_html = render_stream_section(stream, relay) if relay is not None else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>StreamSlinger: diagnostics</title>
<style>body{{margin:0;padding:16px;background:#0b100d;color:#e6ebe4;font:14px/1.5 system-ui,sans-serif}}
h1{{font-size:18px}}h2{{font-size:15px;margin-top:24px}}a{{color:#ffb31a}}img{{max-width:100%;border:6px solid #1d2721;border-radius:6px}}
table{{border-collapse:collapse;width:100%;font:12px/1.4 ui-monospace,monospace}}td,th{{border-bottom:1px solid #26342c;padding:4px 6px;text-align:left;vertical-align:top;word-break:break-all}}
tr.hit td{{color:#ffb31a}}tr.bad td{{color:#ff6a58}}td:nth-child(-n+3),th{{white-space:nowrap}}td{{word-break:break-all}}h3{{font-size:14px;margin-top:18px}}
pre{{background:#070b09;padding:8px;overflow:auto;max-height:260px;font-size:12px}}
button{{font:inherit;background:#142219;color:#e6ebe4;border:1px solid #3a4b40;border-radius:6px;padding:8px 12px;cursor:pointer}}
button[aria-pressed]{{background:#ffb31a;color:#1a1203;border-color:#ffb31a}}</style></head>
<body><h1>What the server saw</h1><p><a href="/">Back</a> · <a href="/debug">Refresh</a> · build {BUILD}</p>{stream_html}{body}</body></html>"""


logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

app = create_app()
