"""End-to-end: real Chromium sniffs a referer-protected HLS stream out of an
iframe player, the real app relays it, and ffprobe plays the proxied URL.

Also covers the ffmpeg remux path (kind "file") against a local origin.
Skipped automatically when ffmpeg/ffprobe or Chromium are unavailable.
"""

from __future__ import annotations

import asyncio
import functools
import json
import shutil
import socket
import subprocess
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn

from app.extract import Resolved
from app.main import create_app
from app.store import Store

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg/ffprobe not installed"
)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------ origin server
PAGE_HTML = """<!doctype html><html><head><title>Big Match Live</title></head><body>
<h1>Big Match</h1>
<iframe src="http://localhost:{port}/player.html" width="960" height="540" frameborder="0" allowfullscreen></iframe>
</body></html>"""

# A stand-in for an hls.js-style player: nothing is requested until the user
# clicks the (unlabelled) overlay, and the first click also opens an ad popup.
PLAYER_HTML = """<!doctype html><html><body style="margin:0">
<div id="overlay" style="position:absolute;inset:0;background:#000;cursor:pointer"></div>
<script>
let clicks = 0;
document.getElementById('overlay').addEventListener('click', async () => {
  clicks += 1;
  if (clicks === 1) { window.open('/ad.html', '_blank'); }
  const master = await (await fetch('/hls/master.m3u8')).text();
  const variant = master.split('\\n').find(l => l && !l.startsWith('#'));
  await fetch('/hls/' + variant);
});
</script></body></html>"""


class OriginHandler(SimpleHTTPRequestHandler):
    """Serves the page, the iframe player and an HLS stream that requires
    ``Referer: http://localhost:<port>/player.html``. ``/media/`` needs
    ``Referer: http://example.test/``."""

    port: int = 0
    log: list[tuple[str, str | None]] = []

    def log_message(self, *args):  # keep pytest output quiet
        pass

    def _send(self, body: bytes, ctype: str, status: int = 200):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        referer = self.headers.get("Referer")
        self.log.append((self.path, referer))
        if self.path == "/page.html":
            return self._send(PAGE_HTML.format(port=self.port).encode(), "text/html")
        if self.path == "/player.html":
            return self._send(PLAYER_HTML.encode(), "text/html")
        if self.path == "/ad.html":
            return self._send(b"<h1>BUY NOW</h1>", "text/html")
        if self.path.startswith("/hls/"):
            if referer != f"http://localhost:{self.port}/player.html":
                return self._send(b"forbidden", "text/plain", 403)
            return super().do_GET()
        if self.path.startswith("/media/"):
            if referer != "http://example.test/":
                return self._send(b"forbidden", "text/plain", 403)
            return super().do_GET()
        return self._send(b"not found", "text/plain", 404)

    def guess_type(self, path):
        if str(path).endswith(".m3u8"):
            return "application/vnd.apple.mpegurl"
        return super().guess_type(path)


@pytest.fixture(scope="module")
def media_dir(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("origin")
    hls = root / "hls"
    hls.mkdir()
    src = ["-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=25",
           "-f", "lavfi", "-i", "sine=frequency=440:duration=6"]
    enc = ["-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-c:a", "aac", "-shortest"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *src, *enc, "-f", "hls", "-hls_time", "2",
         "-hls_playlist_type", "vod", "-hls_segment_filename", str(hls / "seg%d.ts"), str(hls / "stream.m3u8")],
        check=True,
    )
    (hls / "master.m3u8").write_text(
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=320x240\nstream.m3u8\n"
    )
    media = root / "media"
    media.mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-y", *src, *enc, "-movflags", "+faststart", str(media / "clip.mp4")],
                   check=True)
    return root


@pytest.fixture(scope="module")
def origin(media_dir):
    port = free_port()
    handler = type("H", (OriginHandler,), {"port": port, "log": []})
    server = ThreadingHTTPServer(("127.0.0.1", port), functools.partial(handler, directory=str(media_dir)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}", handler
    server.shutdown()


class AppServer:
    def __init__(self, app):
        self.port = free_port()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("app server did not start")
            time.sleep(0.05)
        return f"http://127.0.0.1:{self.port}"

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(10)


def ffprobe(url: str) -> dict:
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-rw_timeout", "15000000", "-show_streams", "-show_format", "-of", "json", url],
        capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def chromium_available() -> bool:
    async def check():
        from playwright.async_api import async_playwright

        from app.extract.browser import launch_browser

        async with async_playwright() as pw:
            b = await launch_browser(pw)
            await b.close()

    try:
        asyncio.run(asyncio.wait_for(check(), 30))
        return True
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------- tests
@pytest.mark.browser
def test_browser_sniff_and_proxy_referer_protected_hls(origin, tmp_path, monkeypatch):
    if not chromium_available():
        pytest.skip("Chromium not launchable")
    # The fixture is a few-second VOD; don't let the pre-roll-ad filter skip it.
    import app.extract.browser as browser

    monkeypatch.setattr(browser, "AD_MAX_SECONDS", 1)
    base, handler = origin
    player_referer = f"http://localhost:{handler.port}/player.html"

    # Sanity: the origin really rejects requests without the right Referer.
    assert httpx.get(f"http://localhost:{handler.port}/hls/master.m3u8").status_code == 403

    app = create_app(store=Store(tmp_path), web_dir=tmp_path / "noweb")  # real resolve(): yt-dlp, then browser
    with AppServer(app) as app_url:
        r = httpx.post(f"{app_url}/api/streams", json={"url": f"{base}/page.html"}, timeout=120)
        assert r.status_code == 201, r.text
        s = r.json()
        assert s["method"] == "browser"
        assert s["kind"] == "hls"
        assert s["is_live"] is False  # VOD playlist with ENDLIST
        assert s["title"] == "Big Match Live"
        assert s["play_url"] == f"{app_url}/s/{s['id']}/index.m3u8"

        assert "headers" not in s and "upstream_url" not in s
        saved = Store(tmp_path).get(s["id"])
        assert saved.upstream_url == f"http://localhost:{handler.port}/hls/master.m3u8"
        assert saved.headers["Referer"] == player_referer
        assert "User-Agent" in saved.headers

        # The overlay click happened (it also opened an ad popup, which the
        # sniffer closes).
        assert any(p == "/ad.html" for p, _ in handler.log)
        handler.log.clear()
        info = ffprobe(s["play_url"])
        codecs = {st["codec_type"]: st["codec_name"] for st in info["streams"]}
        assert codecs.get("video") == "h264" and codecs.get("audio") == "aac"
        assert float(info["format"]["duration"]) > 4

        # The live alias redirects to the same stream.
        info2 = ffprobe(f"{app_url}/live.m3u8")
        assert any(st["codec_type"] == "video" for st in info2["streams"])

    # Every origin request made through the proxy carried the injected Referer.
    hls_requests = [(p, ref) for p, ref in handler.log if p.startswith("/hls/")]
    assert any(p.endswith(".ts") for p, _ in hls_requests)
    assert all(ref == player_referer for _, ref in hls_requests)


def test_remux_file_kind_via_ffmpeg(origin, tmp_path):
    base, handler = origin
    upstream = f"{base}/media/clip.mp4"
    assert httpx.get(upstream).status_code == 403

    async def resolver(url: str) -> Resolved:
        return Resolved(url=upstream, kind="file", method="yt-dlp", title="Clip",
                        is_live=False, headers={"Referer": "http://example.test/", "User-Agent": "Test/1"})

    app = create_app(store=Store(tmp_path), resolver=resolver, web_dir=tmp_path / "noweb")
    with AppServer(app) as app_url:
        s = httpx.post(f"{app_url}/api/streams", json={"url": "https://vod.example/clip"}).json()
        assert s["kind"] == "file"
        pl = httpx.get(s["play_url"], timeout=60)
        assert pl.status_code == 200 and pl.headers["content-type"].startswith("application/vnd.apple.mpegurl")
        assert f"{app_url}/s/{s['id']}/remux/seg_" in pl.text
        # Let ffmpeg finish the (short) file so the EVENT playlist is complete.
        time.sleep(2)
        info = ffprobe(s["play_url"])
        assert {st["codec_type"] for st in info["streams"]} >= {"video", "audio"}
        assert httpx.get(f"{app_url}/s/{s['id']}/remux/../../etc/passwd").status_code == 404
        assert httpx.delete(f"{app_url}/api/streams/{s['id']}").status_code == 204


@pytest.mark.browser
def test_unreachable_page_fails_fast():
    if not chromium_available():
        pytest.skip("Chromium not launchable")
    from app.extract import NoStreamFound, browser

    with socket.socket() as sock:  # a port nobody listens on
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    t0 = time.monotonic()
    with pytest.raises(NoStreamFound, match=r"could not load page: net::ERR_CONNECTION_REFUSED") as err:
        asyncio.run(browser.sniff(f"http://127.0.0.1:{port}/", timeout=20))
    assert time.monotonic() - t0 < 10
    assert "\n" not in str(err.value)  # no Playwright call log in the message
