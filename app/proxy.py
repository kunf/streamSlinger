"""Media relay.

* HLS: playlists are fetched with the stream's stored headers (Referer,
  Origin, Cookie, User-Agent, ...) and every URI inside them is rewritten to an
  absolute ``/s/{id}/p?u=<b64url>`` URL on this server, so VLC never talks to
  the origin directly. Segments/keys are streamed through chunk by chunk with
  ``Range`` forwarded.
* DASH / progressive files: remuxed on the fly to HLS by ffmpeg (``-c copy``)
  into a temp dir, so VLC always gets the same ``index.m3u8`` URL shape.
* Compatibility mode (HLS found by the browser sniffer, or forced per stream):
  ffmpeg reads this relay's own direct playlist (so header injection and
  segment cleaning still apply), keeps the best video + its audio, and
  writes one plain local HLS stream with audio and video muxed together.
  It also keeps reloading the live playlist through upstream hiccups.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import shutil
import tempfile
import time
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx
from starlette.background import BackgroundTask
from starlette.responses import FileResponse, Response, StreamingResponse

from .store import Store, Stream

log = logging.getLogger(__name__)

HLS_CT = "application/vnd.apple.mpegurl"
MAX_PLAYLIST_BYTES = 8 * 1024 * 1024
RERESOLVE_COOLDOWN = 30.0  # seconds between re-extractions of the same stream

# Response headers copied from upstream for pass-through bodies.
PASS_HEADERS = (
    "content-type", "content-length", "content-range", "accept-ranges",
    "content-encoding", "last-modified", "etag", "cache-control",
)

Resolver = Callable[[str], Awaitable["object"]]

UPSTREAM_TIMEOUT = float(os.environ.get("UPSTREAM_TIMEOUT", "20"))


class _CffiResponse:
    """Adapts a streaming curl_cffi response to the bits of httpx.Response we use."""

    def __init__(self, r):
        self._r = r
        self.status_code = r.status_code
        self.headers = r.headers
        self.url = r.url

    def aiter_bytes(self):
        return self._r.aiter_content()

    async def aread(self) -> bytes:
        return b"".join([c async for c in self._r.aiter_content()])

    async def aclose(self) -> None:
        await self._r.aclose()


def make_chrome_session():
    """An HTTP client that looks like Chrome down to the TLS handshake.

    Stream CDNs used by sports sites often refuse (403) or stall connections
    whose TLS/HTTP2 fingerprint isn't a browser's, even with the right
    headers. Returns None when curl_cffi isn't installed."""
    if os.environ.get("UPSTREAM_CLIENT", "auto").lower() in ("httpx", "plain", "off"):
        log.info("UPSTREAM_CLIENT=%s: Chrome-like client disabled", os.environ["UPSTREAM_CLIENT"])
        return None
    try:
        from curl_cffi.requests import AsyncSession
    except ImportError:  # pragma: no cover - dependency is in requirements
        log.warning("curl_cffi not installed; browser-found streams use plain httpx")
        return None
    return AsyncSession(impersonate="chrome", timeout=UPSTREAM_TIMEOUT, allow_redirects=True, max_clients=50)


def _why(resp_headers, body: bytes) -> str:
    """Short reason for a refused request: server + start of the error page."""
    server = resp_headers.get("server", "") if resp_headers is not None else ""
    text = re.sub(r"<[^>]+>", " ", body[:600].decode("utf-8", errors="replace"))
    text = " ".join(text.split())[:120]
    return " · ".join(x for x in (f"server: {server}" if server else "", text) if x)


# --------------------------------------------------------------------- URLs
def b64url_encode(url: str) -> str:
    return base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")


def b64url_decode(token: str) -> str:
    padded = token + "=" * (-len(token) % 4)
    return base64.urlsafe_b64decode(padded.encode()).decode()


def proxied_url(prefix: str, upstream: str) -> str:
    """``prefix`` is ``http://host/s/<id>/p``."""
    return f"{prefix}?u={b64url_encode(upstream)}"


# ---------------------------------------------------------- playlist rewrite
_URI_ATTR = re.compile(r'URI="([^"]*)"')


_BANDWIDTH = re.compile(r"BANDWIDTH=(\d+)")
RETRIES = int(os.environ.get("UPSTREAM_RETRIES", "3"))
# A segment whose upstream sends nothing for this long is abandoned, so VLC
# can move on instead of waiting forever on a stalled download.
STALL_TIMEOUT = float(os.environ.get("STALL_TIMEOUT", "15"))


async def _next_chunk(it):
    return await asyncio.wait_for(it.__anext__(), STALL_TIMEOUT)


def variant_urls(text: str, base_url: str) -> list[str]:
    """Absolute URLs of a master playlist's sub-playlists, in order
    (variant streams, then EXT-X-MEDIA renditions)."""
    out, want_uri = [], False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#EXT-X-STREAM-INF"):
            want_uri = True
        elif line.startswith("#EXT-X-MEDIA") and "URI=" in line:
            m = _URI_ATTR.search(line)
            if m:
                out.append(urljoin(base_url, m.group(1)))
        elif want_uri and line and not line.startswith("#"):
            out.append(urljoin(base_url, line))
            want_uri = False
    return out


def best_variant_only(text: str) -> str:
    """Reduce a master playlist to its highest-bandwidth variant (renditions
    such as separate audio are kept), so ffmpeg doesn't download every
    quality at once. Media playlists are returned unchanged."""
    lines = text.splitlines()
    variants = [i for i, l in enumerate(lines) if l.startswith("#EXT-X-STREAM-INF")]
    if len(variants) <= 1:
        return text
    best = max(variants, key=lambda i: int((_BANDWIDTH.search(lines[i]) or [0, 0])[1]))
    out, skip_uri = [], False
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF"):
            skip_uri = i != best
            if skip_uri:
                continue
        elif line.startswith("#EXT-X-I-FRAME-STREAM-INF"):
            continue
        elif skip_uri and line.strip() and not line.startswith("#"):
            skip_uri = False
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def rewrite_playlist(text: str, base_url: str, wrap: Callable[[str], str]) -> str:
    """Rewrite every URI in an HLS playlist.

    ``base_url`` is the (post-redirect) URL the playlist came from; relative
    URIs are resolved against it. ``wrap`` maps an absolute upstream URL to
    the URL the client should request. Handles variant/segment lines and the
    ``URI="..."`` attribute of any tag (EXT-X-KEY, EXT-X-MAP, EXT-X-MEDIA,
    EXT-X-I-FRAME-STREAM-INF, EXT-X-SESSION-KEY, EXT-X-PART, ...).
    Non-HTTP URIs (``skd://``, ``data:``) are left untouched.
    """

    def convert(uri: str) -> str:
        uri = uri.strip()
        if not uri:
            return uri
        absolute = urljoin(base_url, uri)
        if urlsplit(absolute).scheme not in ("http", "https"):
            return uri
        return wrap(absolute)

    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            out.append("")
        elif line.startswith("#"):
            if line.startswith("#EXT") and "URI=" in line:
                line = _URI_ATTR.sub(lambda m: f'URI="{convert(m.group(1))}"', line)
            out.append(line)
        else:
            out.append(convert(line))
    return "\n".join(out) + "\n"


IMAGE_MAGICS = (b"\x89PNG", b"GIF8", b"\xff\xd8\xff", b"BM", b"RIFF", b"\x00\x00\x01\x00")


def ts_sync_offset(data: bytes, packets: int = 5) -> int | None:
    """Offset of the first MPEG-TS packet (0x47 every 188 bytes), if any."""
    limit = len(data) - 188 * packets
    i = data.find(b"\x47")
    while 0 <= i <= limit:
        if all(data[i + 188 * k] == 0x47 for k in range(packets)):
            return i
        i = data.find(b"\x47", i + 1)
    return None


def looks_like_playlist(url: str, content_type: str) -> bool:
    ct = content_type.lower()
    return "mpegurl" in ct or urlsplit(url).path.lower().endswith((".m3u8", ".m3u"))


# ------------------------------------------------------------------- relay
def _playlist_response(body: str) -> Response:
    return Response(
        body,
        media_type=HLS_CT,
        headers={"Cache-Control": "no-cache, no-store"},
    )


def _error(status: int, msg: str) -> Response:
    return Response(msg + "\n", status_code=status, media_type="text/plain")


class Relay:
    """HLS relay bound to a store, an httpx client and a resolver (for re-extraction)."""

    def __init__(
        self, store: Store, client: httpx.AsyncClient, resolver: Resolver, remuxer: "Remuxer", chrome=None
    ):
        self.store = store
        self.client = client
        # Chrome-fingerprinted client for streams found by the browser sniffer.
        self.chrome = chrome
        self.client_for: dict[str, str] = {}  # stream id -> "chrome" | "httpx" that worked
        self._stripped_noted: dict[str, bool] = {}
        self._unreadable_noted: dict[str, bool] = {}
        self.variants: dict[str, list[str]] = {}  # stream id -> sub-playlist URLs of the last master
        self.remap: dict[str, str] = {}  # expired sub-playlist URL -> its current replacement
        self.resolver = resolver
        self.remuxer = remuxer
        self._last_reresolve: dict[str, float] = {}
        self._reresolve_locks: dict[str, asyncio.Lock] = {}
        # Diagnostics for /debug: recent upstream requests and playlist snapshots.
        self.events: dict[str, deque] = {}
        self.snapshots: dict[str, dict[str, str]] = {}

    def note(self, stream_id: str, what: str, status: int | str, url: str, extra: str = "") -> None:
        self.events.setdefault(stream_id, deque(maxlen=200)).append(
            {"t": time.strftime("%H:%M:%S"), "what": what, "status": status, "url": url[:300], "extra": extra}
        )

    def snapshot(self, stream_id: str, name: str, text: str) -> None:
        self.snapshots.setdefault(stream_id, {})[name] = text[:4000]

    async def _open(self, stream: Stream, url: str, headers: dict[str, str]):
        """Start a streaming GET upstream; caller must aclose() the response.

        Browser-found streams try the Chrome-fingerprinted client first and
        fall back to plain httpx if it errors or is refused; whichever client
        works is then remembered for that stream."""
        use_chrome = (
            self.chrome is not None and stream.method == "browser" and self.client_for.get(stream.id) != "httpx"
        )
        if use_chrome:
            try:
                r = _CffiResponse(await self.chrome.request("GET", url, headers=headers, stream=True))
            except Exception as exc:  # noqa: BLE001
                if self.client_for.get(stream.id) == "chrome":
                    raise
                self.note(stream.id, "client", "fallback", url, f"chrome-like client failed ({type(exc).__name__}); trying plain client")
            else:
                if r.status_code < 400 or self.client_for.get(stream.id) == "chrome":
                    self.client_for[stream.id] = "chrome"
                    return r
                await r.aclose()
                self.note(stream.id, "client", "fallback", url, f"chrome-like client got {r.status_code}; trying plain client")
        resp = await self.client.send(self.client.build_request("GET", url, headers=headers), stream=True)
        if use_chrome and resp.status_code < 400:
            self.client_for[stream.id] = "httpx"
        return resp

    async def _open_retry(self, stream: Stream, url: str, headers: dict[str, str], what: str):
        """``_open`` with a few quick retries on connection errors and 5xx/429,
        so one upstream hiccup doesn't become a frozen picture in VLC."""
        last_exc: Exception | None = None
        for attempt in range(1, RETRIES + 1):
            try:
                resp = await self._open(stream, url, headers)
            except Exception as exc:  # noqa: BLE001
                last_exc, resp = exc, None
                reason = type(exc).__name__
            else:
                if resp.status_code < 500 and resp.status_code != 429:
                    return resp
                reason = str(resp.status_code)
                if attempt == RETRIES:
                    return resp
                await resp.aclose()
            if attempt < RETRIES:
                self.note(stream.id, what, "retry", url, f"attempt {attempt} failed ({reason})")
                await asyncio.sleep(0.4 * attempt)
        assert last_exc is not None
        raise last_exc

    async def _fresh_variant(self, stream: Stream, old: str) -> str | None:
        """A sub-playlist URL stopped working (expired token): re-read the
        master and return the current URL of the same variant/rendition."""
        known = self.variants.get(stream.id) or []
        try:
            resp = await self._open_retry(stream, stream.upstream_url, self._upstream_headers(stream), "master")
            try:
                body = await resp.aread()
            finally:
                await resp.aclose()
        except Exception:  # noqa: BLE001
            return None
        if resp.status_code >= 400:
            asyncio.create_task(self.reresolve(stream))  # the master expired too
            return None
        fresh = variant_urls(body.decode("utf-8", errors="replace"), str(resp.url))
        if not fresh:
            return None
        self.variants[stream.id] = fresh
        if old in known and len(known) == len(fresh):
            new = fresh[known.index(old)]
        else:  # match by path, ignoring the (token) query string
            path = urlsplit(old).path
            new = next((u for u in fresh if urlsplit(u).path == path), None)
        return new if new and new != old else None

    @staticmethod
    def use_remux(stream: Stream) -> bool:
        """Compatibility mode (ffmpeg remux): always for DASH/files, for HLS
        only when chosen per stream. HLS defaults to the direct relay, which
        is what real sports sites have been shown to play with in VLC."""
        if stream.kind in ("dash", "file"):
            return True
        return stream.mode == "remux"

    def _upstream_headers(self, stream: Stream, range_header: str | None = None) -> dict[str, str]:
        headers = dict(stream.headers)
        # We relay raw bytes; ask for them uncompressed so lengths stay valid.
        headers["Accept-Encoding"] = "identity"
        # "bytes=0-" (sent by ffmpeg on every request) means "everything":
        # don't pass it on, some stream CDNs reject or stall ranged requests.
        if range_header and range_header.replace(" ", "").lower() != "bytes=0-":
            headers["Range"] = range_header
        return headers

    async def reresolve(self, stream: Stream) -> bool:
        """Re-extract the stream (expired token etc.). Returns True if the
        upstream changed or was refreshed. Rate-limited per stream."""
        lock = self._reresolve_locks.setdefault(stream.id, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            if now - self._last_reresolve.get(stream.id, -1e9) < RERESOLVE_COOLDOWN:
                return False
            self._last_reresolve[stream.id] = now
            try:
                res = await self.resolver(stream.source_url)
            except Exception as exc:  # noqa: BLE001
                log.warning("re-resolve of %s failed: %s", stream.id, exc)
                return False
            log.info("re-resolved %s -> %s", stream.id, res.url)
            self.store.update_upstream(stream.id, res.url, res.headers)
            stream.upstream_url, stream.headers = res.url, dict(res.headers)
            return True

    # -- /s/{id}/index.m3u8 -------------------------------------------------
    async def index(self, stream: Stream, base: str, internal_base: str | None = None) -> Response:
        if self.use_remux(stream):
            return await self.remuxer.playlist_response(stream, base, self, internal_base)
        return await self.direct_index(stream, base)

    async def direct_index(self, stream: Stream, base: str, best_only: bool = False) -> Response:
        prefix = f"{base}/s/{stream.id}/p"
        for attempt in (1, 2):
            try:
                resp = await self._open_retry(stream, stream.upstream_url, self._upstream_headers(stream), "master")
                try:
                    body = await resp.aread()
                finally:
                    await resp.aclose()
            except Exception as exc:  # noqa: BLE001 - httpx/curl errors alike
                self.note(stream.id, "master", "error", stream.upstream_url, f"{type(exc).__name__}: {exc}"[:200])
                return _error(502, f"upstream error: {exc}")
            self.note(
                stream.id, "master", resp.status_code, stream.upstream_url,
                _why(resp.headers, body) if resp.status_code >= 400 else "",
            )
            # Expired Twitch tokens & co.: re-extract once from the source page.
            if 400 <= resp.status_code < 500 and attempt == 1 and await self.reresolve(stream):
                self.note(stream.id, "re-resolve", "ok", stream.upstream_url)
                continue
            break
        if resp.status_code >= 400:
            return _error(502 if resp.status_code >= 500 else resp.status_code, f"upstream returned {resp.status_code}")
        text = body.decode("utf-8", errors="replace")
        if not text.lstrip("\ufeff \r\n\t").startswith("#EXTM3U"):
            self.note(stream.id, "master", "not HLS", stream.upstream_url, text[:80])
            return _error(502, "upstream did not return an HLS playlist")
        self.snapshot(stream.id, "master", text)
        if "#EXT-X-STREAM-INF" in text:
            self.variants[stream.id] = variant_urls(text, str(resp.url))
        if best_only:
            text = best_variant_only(text)
        return _playlist_response(rewrite_playlist(text, str(resp.url), lambda u: proxied_url(prefix, u)))

    # -- /s/{id}/p?u=... ----------------------------------------------------
    async def part(self, stream: Stream, upstream: str, base: str, range_header: str | None) -> Response:
        prefix = f"{base}/s/{stream.id}/p"
        original = upstream
        upstream = self.remap.get(upstream, upstream)
        is_sub = (
            upstream in self.variants.get(stream.id, ())
            or original in self.remap
            or looks_like_playlist(upstream, "")
        )
        try:
            resp = await self._open_retry(stream, upstream, self._upstream_headers(stream, range_header), "part")
        except Exception as exc:  # noqa: BLE001 - httpx/curl errors alike
            self.note(stream.id, "part", "error", upstream, f"{type(exc).__name__}: {exc}"[:200])
            resp = None
            if not is_sub:
                return _error(502, f"upstream error: {exc}")

        # A sub-playlist link expired or broke: swap in the current link for
        # the same variant from a fresh master, instead of leaving VLC stuck.
        if is_sub and (resp is None or 400 <= resp.status_code < 500 or resp.status_code >= 500):
            new = await self._fresh_variant(stream, original if original in self.variants.get(stream.id, ()) else upstream)
            if new is not None:
                self.note(stream.id, "playlist", "refreshed", new, "expired variant link replaced from a fresh master")
                try:
                    fresh = await self._open_retry(stream, new, self._upstream_headers(stream), "part")
                except Exception:  # noqa: BLE001
                    fresh = None
                if fresh is not None and fresh.status_code < 400:
                    if resp is not None:
                        await resp.aclose()
                    resp, upstream = fresh, new
                    self.remap[original] = new
                    if len(self.remap) > 500:
                        self.remap.pop(next(iter(self.remap)))
                elif fresh is not None:
                    await fresh.aclose()
            if resp is None:
                return _error(502, "upstream error")

        if resp.status_code >= 400:
            try:
                why = _why(resp.headers, await resp.aread())
            except Exception:  # noqa: BLE001
                why = ""
            await resp.aclose()
            self.note(stream.id, "part", resp.status_code, upstream, why)
            if 400 <= resp.status_code < 500 and looks_like_playlist(upstream, resp.headers.get("content-type", "")):
                # A variant playlist expired: refresh the stream in the
                # background so the next master reload gets fresh URLs.
                asyncio.create_task(self.reresolve(stream))
            return _error(resp.status_code if resp.status_code < 500 else 502, f"upstream returned {resp.status_code}")

        def rewrite(body: bytes) -> Response:
            text = body.decode("utf-8", errors="replace")
            self.note(stream.id, "playlist", resp.status_code, upstream, f"{text.count('#EXTINF')} segments")
            self.snapshot(stream.id, "media", text)
            return _playlist_response(rewrite_playlist(text, str(resp.url), lambda u: proxied_url(prefix, u)))

        if looks_like_playlist(str(resp.url), resp.headers.get("content-type", "")):
            try:
                body = await resp.aread()
            finally:
                await resp.aclose()
            return rewrite(body[:MAX_PLAYLIST_BYTES])

        # aiter_bytes() undoes any Content-Encoding the origin applied despite
        # our "identity" request; such responses lose their length headers.
        raw = resp.aiter_bytes()
        first = b""
        started = time.monotonic()
        try:
            while not first:
                first = await _next_chunk(raw)
        except StopAsyncIteration:
            pass
        except asyncio.TimeoutError:
            await resp.aclose()
            self.note(stream.id, "segment", "stalled", upstream, f"no data for {STALL_TIMEOUT:.0f}s; skipped")
            return _error(504, "upstream stalled")
        except Exception as exc:  # noqa: BLE001
            await resp.aclose()
            self.note(stream.id, "part", "error", upstream, f"{type(exc).__name__}: {exc}"[:200])
            return _error(502, f"upstream error: {exc}")

        # No telltale URL/content-type but it is a playlist after all.
        if first.lstrip()[:7] == b"#EXTM3U":
            chunks = [first]
            size = len(first)
            try:
                async for chunk in raw:
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > MAX_PLAYLIST_BYTES:
                        break
            finally:
                await resp.aclose()
            return rewrite(b"".join(chunks))

        # Some stream sites disguise MPEG-TS segments as images by putting a
        # small PNG/JPEG/GIF/WebP in front of them. VLC chokes on that, so cut it off.
        disguised = False
        whole = range_header is None or range_header.replace(" ", "").lower() == "bytes=0-"
        seg_ct = resp.headers.get("content-type", "").lower()
        if whole and first[:1] != b"\x47" and (first.startswith(IMAGE_MAGICS) or "image/" in seg_ct):
            while len(first) < 64 * 1024:
                try:
                    more = await _next_chunk(raw)
                except (StopAsyncIteration, Exception):  # noqa: BLE001
                    break
                first += more
            offset = ts_sync_offset(first)
            if offset is not None:
                first, disguised = first[offset:], True
                if not self._stripped_noted.get(stream.id):
                    self._stripped_noted[stream.id] = True
                    self.note(stream.id, "segment", "fixed", upstream,
                              f"cut a {offset}-byte fake {seg_ct or 'image'} header off the video")
            elif not self._unreadable_noted.get(stream.id):
                self._unreadable_noted[stream.id] = True
                self.note(stream.id, "segment", "unreadable", upstream,
                          f"served as {seg_ct or 'an image'} and no video found inside: {first[:12].hex()}")
        elif first[:1] == b"\x47":
            disguised = "image/" in resp.headers.get("content-type", "")

        async def body():
            if first:
                yield first
            while True:
                try:
                    chunk = await _next_chunk(raw)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    self.note(stream.id, "segment", "stalled", upstream, f"stopped mid-download for {STALL_TIMEOUT:.0f}s; cut off")
                    break
                except Exception as exc:  # noqa: BLE001
                    self.note(stream.id, "segment", "error", upstream, f"mid-download: {type(exc).__name__}"[:200])
                    break
                yield chunk
            took = time.monotonic() - started
            if took > 8:
                self.note(stream.id, "segment", "slow", upstream, f"took {took:.0f}s to download")

        headers = {k: resp.headers[k] for k in PASS_HEADERS if k in resp.headers}
        if headers.pop("content-encoding", "identity").lower() != "identity" or disguised:
            headers.pop("content-length", None)
            headers.pop("content-range", None)
        if disguised:
            headers["content-type"] = "video/mp2t"
        self.note(
            stream.id, "segment", resp.status_code, upstream,
            f"{resp.headers.get('content-type', '?')}{', image header stripped' if disguised and first[:1] == b'G' else ''}",
        )
        return StreamingResponse(
            body(),
            status_code=200 if disguised else resp.status_code,
            headers=headers,
            background=BackgroundTask(resp.aclose),
        )


# ------------------------------------------------------------------- remux
REMUX_IDLE = float(os.environ.get("REMUX_IDLE_SECONDS", "90"))
REMUX_START_TIMEOUT = float(os.environ.get("REMUX_START_TIMEOUT", "30"))
SEGMENT_NAME = re.compile(r"^seg_\d{5,}\.ts$")


class _Job:
    def __init__(self, upstream: str, workdir: Path, proc: asyncio.subprocess.Process):
        self.upstream = upstream
        self.dir = workdir
        self.proc = proc
        self.last_access = time.monotonic()
        self.stderr_tail = b""

    @property
    def playlist(self) -> Path:
        return self.dir / "index.m3u8"


def build_ffmpeg_cmd(stream: Stream, workdir: Path, internal_base: str = "") -> list[str]:
    ffmpeg = os.environ.get("FFMPEG_PATH") or shutil.which("ffmpeg") or "ffmpeg"
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostdin"]
    if stream.kind == "hls":
        # Read through our own relay: it injects the headers, cleans disguised
        # segments and re-resolves expired URLs. Keep retrying playlist
        # reloads instead of giving up on the first hiccup.
        cmd += [
            "-max_reload", "1000", "-m3u8_hold_counters", "1000", "-http_persistent", "0",
            "-i", f"{internal_base}/s/{stream.id}/direct.m3u8?best=1",
            "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy", "-f", "hls", "-hls_time", "4",
            "-hls_start_number_source", "epoch",
        ]
        if stream.is_live:
            cmd += ["-hls_list_size", "8", "-hls_flags", "delete_segments+omit_endlist"]
        else:
            cmd += ["-hls_list_size", "0", "-hls_playlist_type", "event"]
        cmd += ["-hls_segment_filename", str(workdir / "seg_%05d.ts"), str(workdir / "index.m3u8")]
        return cmd
    headers = dict(stream.headers)
    ua = next((headers.pop(k) for k in list(headers) if k.lower() == "user-agent"), None)
    if ua:
        cmd += ["-user_agent", ua]
    if headers:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    if stream.kind == "file":
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
    cmd += ["-i", stream.upstream_url, "-c", "copy", "-f", "hls", "-hls_time", "4"]
    if stream.is_live:
        cmd += ["-hls_list_size", "10", "-hls_flags", "delete_segments"]
    else:
        # EVENT playlist: grows as ffmpeg goes, VLC can start immediately.
        cmd += ["-hls_list_size", "0", "-hls_playlist_type", "event"]
    cmd += ["-hls_segment_filename", str(workdir / "seg_%05d.ts"), str(workdir / "index.m3u8")]
    return cmd


class Remuxer:
    """One ffmpeg process per stream id, reaped after ``REMUX_IDLE`` seconds idle."""

    def __init__(self, root: Path | None = None, internal_base: str | None = None):
        self.root = root or Path(tempfile.gettempdir()) / "streamslinger-remux"
        # How ffmpeg reaches this server for compatibility-mode HLS input.
        # (The app passes the port it is actually listening on per request.)
        self.internal_base = internal_base or os.environ.get(
            "INTERNAL_BASE", f"http://127.0.0.1:{os.environ.get('PORT', '8088')}"
        )
        self.jobs: dict[str, _Job] = {}
        self._lock = asyncio.Lock()
        self._reaper: asyncio.Task | None = None

    def start_reaper(self) -> None:
        if self._reaper is None:
            self._reaper = asyncio.create_task(self._reap_loop())

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(15)
            now = time.monotonic()
            for sid, job in list(self.jobs.items()):
                if now - job.last_access > REMUX_IDLE:
                    log.info("reaping idle remux job %s", sid)
                    await self.stop(sid)

    async def _start(self, stream: Stream, internal_base: str | None = None) -> _Job:
        self.root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix=f"{stream.id}-", dir=self.root))
        cmd = build_ffmpeg_cmd(stream, workdir, internal_base or self.internal_base)
        log.info("starting remux for %s", stream.id)
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        job = _Job(stream.upstream_url, workdir, proc)
        asyncio.create_task(self._drain_stderr(job))
        return job

    @staticmethod
    async def _drain_stderr(job: _Job) -> None:
        assert job.proc.stderr is not None
        async for line in job.proc.stderr:
            job.stderr_tail = (job.stderr_tail + line)[-2000:]

    async def ensure(self, stream: Stream, internal_base: str | None = None) -> _Job:
        async with self._lock:
            job = self.jobs.get(stream.id)
            # A live stream's ffmpeg should never exit: restart it whatever the code.
            ended_ok = () if stream.is_live else (0,)
            failed = job is not None and job.proc.returncode is not None and job.proc.returncode not in ended_ok
            if job is None or job.upstream != stream.upstream_url or failed:
                if job is not None:
                    await self._kill(job)
                job = self.jobs[stream.id] = await self._start(stream, internal_base)
            job.last_access = time.monotonic()
            return job

    async def _wait_ready(self, job: _Job) -> bool:
        deadline = time.monotonic() + REMUX_START_TIMEOUT
        while time.monotonic() < deadline:
            try:
                if "#EXTINF" in job.playlist.read_text("utf-8"):
                    return True
            except OSError:
                pass
            if job.proc.returncode is not None and job.proc.returncode != 0:
                return False
            await asyncio.sleep(0.25)
        return False

    async def playlist_response(
        self, stream: Stream, base: str, relay: Relay, internal_base: str | None = None
    ) -> Response:
        job = await self.ensure(stream, internal_base)
        if not await self._wait_ready(job):
            # Maybe the upstream URL expired: re-extract once and retry.
            if await relay.reresolve(stream):
                job = await self.ensure(stream, internal_base)
                if await self._wait_ready(job):
                    return self._render(stream, job, base)
            tail = job.stderr_tail.decode(errors="replace").strip().splitlines()[-1:] or ["timeout"]
            return _error(502, f"remux failed: {tail[0]}")
        return self._render(stream, job, base)

    @staticmethod
    def _render(stream: Stream, job: _Job, base: str) -> Response:
        prefix = f"{base}/s/{stream.id}/remux/"
        text = job.playlist.read_text("utf-8")
        lines = [prefix + Path(l.strip()).name if l.strip() and not l.startswith("#") else l for l in text.splitlines()]
        return _playlist_response("\n".join(lines) + "\n")

    def segment(self, stream_id: str, name: str) -> Response:
        job = self.jobs.get(stream_id)
        if job is None or not SEGMENT_NAME.match(name):
            return _error(404, "no such segment")
        job.last_access = time.monotonic()
        path = job.dir / name
        if not path.is_file():
            return _error(404, "no such segment")
        return FileResponse(path, media_type="video/mp2t")

    async def _kill(self, job: _Job) -> None:
        if job.proc.returncode is None:
            job.proc.terminate()
            try:
                await asyncio.wait_for(job.proc.wait(), 5)
            except asyncio.TimeoutError:
                job.proc.kill()
                await job.proc.wait()
        shutil.rmtree(job.dir, ignore_errors=True)

    async def stop(self, stream_id: str) -> None:
        job = self.jobs.pop(stream_id, None)
        if job is not None:
            await self._kill(job)

    async def close(self) -> None:
        if self._reaper is not None:
            self._reaper.cancel()
            self._reaper = None
        for sid in list(self.jobs):
            await self.stop(sid)
