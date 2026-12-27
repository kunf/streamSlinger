"""API + HLS relay tests with the resolver and the upstream CDN mocked."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.extract import ExtractTimeout, NoStreamFound, Resolved
from app.main import create_app, normalize_url
from app.proxy import b64url_decode, b64url_encode
from app.store import Store

REFERER = "https://player.example/embed/1"

MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=1000000
chunklist.m3u8?tok=1
"""
MEDIA = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-KEY:METHOD=AES-128,URI="key.bin"
#EXTINF:2,
seg0.ts
#EXTINF:2,
noext
"""
SEGMENT = bytes(range(256)) * 64  # 16 KiB
TS = b"".join(b"\x47" + bytes([i % 256]) * 187 for i in range(40))


class FakeCDN:
    """httpx MockTransport handler: a referer-protected HLS origin."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.expired_tokens: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("referer") != REFERER:
            return httpx.Response(403, text="hotlink denied")
        path, qs = request.url.path, parse_qs(request.url.query.decode())
        if path == "/live/master.m3u8":
            if qs.get("token", [""])[0] in self.expired_tokens:
                return httpx.Response(403, text="expired")
            return httpx.Response(200, text=MASTER, headers={"content-type": "application/vnd.apple.mpegurl"})
        if path == "/redirect.m3u8":
            return httpx.Response(302, headers={"location": "https://cdn.example/live/master.m3u8"})
        if path == "/live/chunklist.m3u8":
            return httpx.Response(200, text=MEDIA, headers={"content-type": "application/x-mpegURL"})
        if path == "/live/noext":  # playlist without extension or content-type
            return httpx.Response(200, text=MEDIA, headers={"content-type": "application/octet-stream"})
        if path in ("/live/webp-seg", "/live/opaque-seg"):
            # Sites hide TS behind an image header on an image CDN.
            fake = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 300
            if path == "/live/opaque-seg":  # unknown header, image/* type only
                fake = b"\x12\x34" + b"\x00" * 500
            return httpx.Response(200, content=fake + TS, headers={"content-type": "image/webp"})
        if path == "/live/key.bin":
            return httpx.Response(200, content=b"k" * 16, headers={"content-type": "application/octet-stream"})
        if path == "/live/seg0.ts":
            rng = request.headers.get("range")
            if rng:
                start, end = (int(x) for x in rng.removeprefix("bytes=").split("-"))
                body = SEGMENT[start : end + 1]
                return httpx.Response(
                    206, content=body,
                    headers={"content-type": "video/mp2t", "content-range": f"bytes {start}-{end}/{len(SEGMENT)}"},
                )
            return httpx.Response(200, content=SEGMENT, headers={"content-type": "video/mp2t"})
        return httpx.Response(404)


class FakeResolver:
    def __init__(self):
        self.calls: list[str] = []
        self.token = 1
        self.error: Exception | None = None

    async def __call__(self, url: str) -> Resolved:
        self.calls.append(url)
        if self.error:
            raise self.error
        return Resolved(
            url=f"https://cdn.example/live/master.m3u8?token={self.token}",
            kind="hls", method="yt-dlp", title="Big Match", is_live=True,
            headers={"Referer": REFERER, "User-Agent": "UA/1"},
        )


@pytest.fixture
def env(tmp_path):
    cdn, resolver = FakeCDN(), FakeResolver()
    http = httpx.AsyncClient(transport=httpx.MockTransport(cdn), follow_redirects=True)
    app = create_app(store=Store(tmp_path), resolver=resolver, http_client=http, web_dir=tmp_path / "noweb")
    with TestClient(app, base_url="http://tv.lan:8088") as client:
        yield client, cdn, resolver


def add(client, url="https://sports.example/match"):
    r = client.post("/api/streams", json={"url": url})
    assert r.status_code == 201, r.text
    return r.json()


def unwrap(u: str) -> str:
    return b64url_decode(parse_qs(urlsplit(u).query)["u"][0])


def test_health_and_placeholder(env):
    client, *_ = env
    assert client.get("/api/health").json() == {"ok": True, "version": __version__, "build": "local"}
    r = client.get("/")
    assert r.status_code == 200 and "StreamSlinger" in r.text


def test_create_stream_shape(env):
    client, _, resolver = env
    s = add(client)
    assert set(s) == {"id", "source_url", "title", "kind", "method", "is_live", "created_at", "mode", "play_url", "live_url"}
    assert s["play_url"] == f"http://tv.lan:8088/s/{s['id']}/index.m3u8"
    assert s["live_url"] == "http://tv.lan:8088/live.m3u8"
    assert (s["kind"], s["method"], s["title"], s["is_live"]) == ("hls", "yt-dlp", "Big Match", True)
    assert resolver.calls == ["https://sports.example/match"]


def test_forwarded_headers_respected(env):
    client, *_ = env
    r = client.post(
        "/api/streams", json={"url": "https://sports.example/x"},
        headers={"X-Forwarded-Host": "media.home:443, inner", "X-Forwarded-Proto": "https"},
    )
    assert r.json()["play_url"].startswith("https://media.home:443/s/")


@pytest.mark.parametrize("body", [{"url": "not a url"}, {"url": "ftp://x.y/z"}, {"url": ""}, {}, ["x"], None])
def test_invalid_url(env, body):
    client, *_ = env
    r = client.post("/api/streams", json=body) if body is not None else client.post("/api/streams", content=b"{bad")
    assert r.status_code == 400 and r.json()["error"] == "invalid_url"


def test_normalize_url():
    assert normalize_url("twitch.tv/foo") == "https://twitch.tv/foo"
    assert normalize_url(" http://192.168.1.2:8080/a ") == "http://192.168.1.2:8080/a"
    assert normalize_url("javascript:alert(1)") is None
    assert normalize_url("hello") is None


def test_resolver_errors(env):
    client, _, resolver = env
    resolver.error = NoStreamFound("nothing here")
    r = client.post("/api/streams", json={"url": "https://a.example/"})
    assert r.status_code == 422 and r.json() == {"error": "no_stream_found", "message": "nothing here"}
    resolver.error = ExtractTimeout("slow")
    r = client.post("/api/streams", json={"url": "https://a.example/"})
    assert r.status_code == 504 and r.json()["error"] == "timeout"


def test_list_live_delete(env):
    client, *_ = env
    a = add(client, "https://a.example/1")
    b = add(client, "https://a.example/2")
    data = client.get("/api/streams").json()
    assert [i["id"] for i in data["items"]] == [b["id"], a["id"]] and data["live_id"] == b["id"]

    for path in ("/live.m3u8", "/live"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 302 and r.headers["location"] == f"http://tv.lan:8088/s/{b['id']}/index.m3u8"

    r = client.post(f"/api/streams/{a['id']}/live")
    assert r.status_code == 200 and r.json()["id"] == a["id"]
    assert client.get("/api/streams").json()["live_id"] == a["id"]
    assert client.post("/api/streams/zzzzzz/live").status_code == 404

    assert client.delete(f"/api/streams/{a['id']}").status_code == 204
    assert client.delete(f"/api/streams/{a['id']}").status_code == 404
    assert client.get("/api/streams").json()["live_id"] is None
    assert client.get("/live.m3u8", follow_redirects=False).status_code == 404


def test_index_rewrites_and_injects_headers(env):
    client, cdn, _ = env
    s = add(client)
    r = client.get(f"/s/{s['id']}/index.m3u8")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    variant = [l for l in r.text.splitlines() if l and not l.startswith("#")][0]
    assert variant.startswith(f"http://tv.lan:8088/s/{s['id']}/p?u=")
    assert unwrap(variant) == "https://cdn.example/live/chunklist.m3u8?tok=1"
    upstream = cdn.requests[-1]
    assert upstream.headers["referer"] == REFERER and upstream.headers["user-agent"] == "UA/1"

    # Media playlist: key + segments rewritten, including the extension-less one.
    r = client.get(variant.removeprefix("http://tv.lan:8088"))
    assert r.headers["content-type"].startswith("application/vnd.apple.mpegurl")
    lines = r.text.splitlines()
    key_line = next(l for l in lines if l.startswith("#EXT-X-KEY"))
    key_url = key_line.split('URI="')[1].rstrip('"')
    assert unwrap(key_url) == "https://cdn.example/live/key.bin"
    segs = [l for l in lines if l and not l.startswith("#")]
    assert [unwrap(u) for u in segs] == ["https://cdn.example/live/seg0.ts", "https://cdn.example/live/noext"]

    # Content-sniffed playlist (no .m3u8, octet-stream) is rewritten too.
    r = client.get(segs[1].removeprefix("http://tv.lan:8088"))
    assert r.headers["content-type"].startswith("application/vnd.apple.mpegurl") and "/p?u=" in r.text

    # Key and segment bytes are relayed untouched.
    assert client.get(key_url.removeprefix("http://tv.lan:8088")).content == b"k" * 16
    r = client.get(segs[0].removeprefix("http://tv.lan:8088"))
    assert r.status_code == 200 and r.content == SEGMENT and r.headers["content-type"] == "video/mp2t"


def test_range_forwarded(env):
    client, cdn, _ = env
    s = add(client)
    u = b64url_encode("https://cdn.example/live/seg0.ts")
    r = client.get(f"/s/{s['id']}/p?u={u}", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206
    assert r.content == SEGMENT[10:20]
    assert r.headers["content-range"] == f"bytes 10-19/{len(SEGMENT)}"
    assert cdn.requests[-1].headers["range"] == "bytes=10-19"
    assert cdn.requests[-1].headers["accept-encoding"] == "identity"


def test_redirect_followed_and_base_updated(env):
    client, _, resolver = env
    s = add(client)
    u = b64url_encode("https://cdn.example/redirect.m3u8")
    r = client.get(f"/s/{s['id']}/p?u={u}")
    variant = [l for l in r.text.splitlines() if l and not l.startswith("#")][0]
    assert unwrap(variant) == "https://cdn.example/live/chunklist.m3u8?tok=1"


def test_upstream_errors_passed(env):
    client, *_ = env
    s = add(client)
    u = b64url_encode("https://cdn.example/missing.ts")
    assert client.get(f"/s/{s['id']}/p?u={u}").status_code == 404
    assert client.get(f"/s/{s['id']}/p?u=!!!").status_code == 400
    assert client.get(f"/s/{s['id']}/p?u={b64url_encode('file:///etc/passwd')}").status_code == 400
    assert client.get("/s/nosuch/index.m3u8").status_code == 404


def test_reresolve_on_expired_master(env):
    client, cdn, resolver = env
    s = add(client)
    assert resolver.calls == ["https://sports.example/match"]
    cdn.expired_tokens.add("1")  # the stored token now gets 403
    resolver.token = 2
    r = client.get(f"/s/{s['id']}/index.m3u8")
    assert r.status_code == 200 and "#EXT-X-STREAM-INF" in r.text
    assert len(resolver.calls) == 2  # re-extracted from the source page
    assert "token=2" in str(cdn.requests[-1].url)
    # The refreshed upstream is persisted.
    assert client.get(f"/s/{s['id']}/index.m3u8").status_code == 200
    assert len(resolver.calls) == 2


def test_same_page_keeps_id(env):
    client, *_ = env
    a = add(client, "https://a.example/same")
    add(client, "https://a.example/other")
    again = add(client, "https://a.example/same")
    assert again["id"] == a["id"]
    assert len(client.get("/api/streams").json()["items"]) == 2


class SlowResolver:
    """Blocks until cancelled (or released); records what happened."""

    def __init__(self):
        import threading

        self.started = threading.Event()
        self.was_cancelled = False
        self.release: asyncio.Event | None = None

    async def __call__(self, url: str) -> Resolved:
        self.release = asyncio.Event()
        self.started.set()
        try:
            await asyncio.wait_for(self.release.wait(), 10)
        except asyncio.CancelledError:
            self.was_cancelled = True
            raise
        return Resolved(url="https://cdn.example/live/master.m3u8", kind="hls", method="browser", title="Late")


@pytest.fixture
def slow_env(tmp_path):
    resolver = SlowResolver()
    http = httpx.AsyncClient(transport=httpx.MockTransport(FakeCDN()))
    app = create_app(store=Store(tmp_path), resolver=resolver, http_client=http, web_dir=tmp_path / "noweb")
    with TestClient(app, base_url="http://tv.lan:8088") as client:
        yield client, resolver


def _post_in_thread(client, body):
    import threading

    out = {}
    t = threading.Thread(target=lambda: out.setdefault("r", client.post("/api/streams", json=body)))
    t.start()
    return t, out


def test_cancel_during_extraction(slow_env):
    client, resolver = slow_env
    t, out = _post_in_thread(client, {"url": "https://a.example/x", "request_id": "req-1"})
    assert resolver.started.wait(5)
    assert client.delete("/api/requests/req-1").status_code == 204
    t.join(5)
    r = out["r"]
    assert r.status_code == 409 and r.json()["error"] == "cancelled"
    assert resolver.was_cancelled
    data = client.get("/api/streams").json()
    assert data == {"items": [], "live_id": None}


def test_cancel_before_post_arrives(env):
    client, _, resolver = env
    assert client.delete("/api/requests/early_2").status_code == 204
    r = client.post("/api/streams", json={"url": "https://a.example/y", "request_id": "early_2"})
    assert r.status_code == 409 and r.json()["error"] == "cancelled"
    assert resolver.calls == []
    assert client.get("/api/streams").json()["items"] == []
    # Other request ids are unaffected; cancelling is idempotent and lenient.
    assert client.post("/api/streams", json={"url": "https://a.example/y", "request_id": "other"}).status_code == 201
    assert client.delete("/api/requests/early_2").status_code == 204
    assert client.delete("/api/requests/no%20such%20id!").status_code == 204


@pytest.mark.parametrize("rid", ["", "x" * 65, "bad id", 5, ["a"]])
def test_invalid_request_id(env, rid):
    client, *_ = env
    r = client.post("/api/streams", json={"url": "https://a.example/z", "request_id": rid})
    assert r.status_code == 400 and r.json()["error"] == "invalid_request_id"


def test_cancelled_ids_expire():
    from app.main import Cancellations

    c = Cancellations(ttl=0.0)
    c.cancel("a")
    assert not c.is_cancelled("a")
    c = Cancellations(max_ids=2)
    for rid in "abc":
        c.cancel(rid)
    assert not c.is_cancelled("a") and c.is_cancelled("b") and c.is_cancelled("c")


@pytest.mark.parametrize("seg", ["webp-seg", "opaque-seg"])
def test_image_disguised_segment_is_unwrapped(env, seg):
    from app.proxy import b64url_encode

    client, _, _ = env
    s = add(client)
    client.get(f"/s/{s['id']}/index.m3u8")
    r = client.get(f"/s/{s['id']}/p", params={"u": b64url_encode(f"https://cdn.example/live/{seg}")})
    assert r.status_code == 200
    assert r.headers["content-type"] == "video/mp2t"
    assert r.content == TS
