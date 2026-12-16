from urllib.parse import parse_qs, urlsplit

from app.proxy import b64url_decode, b64url_encode, looks_like_playlist, proxied_url, rewrite_playlist

PREFIX = "http://tv.lan:8088/s/abc123/p"


def wrap(u: str) -> str:
    return proxied_url(PREFIX, u)


def unwrap(u: str) -> str:
    """Inverse of wrap() for assertions."""
    assert u.startswith(PREFIX + "?u="), u
    return b64url_decode(parse_qs(urlsplit(u).query)["u"][0])


def uris(text: str) -> list[str]:
    return [l for l in text.splitlines() if l and not l.startswith("#")]


def attr_uris(text: str) -> list[str]:
    import re

    return re.findall(r'URI="([^"]*)"', text)


def test_b64_roundtrip():
    for url in ["https://a.b/c.m3u8?x=1&y=%2F+z", "http://x/ü/ä.ts", "https://h/" + "a" * 500]:
        token = b64url_encode(url)
        assert "=" not in token and "/" not in token and "+" not in token
        assert b64url_decode(token) == url


def test_master_playlist_variants_and_media():
    master = """#EXTM3U
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-SESSION-KEY:METHOD=AES-128,URI="session.key"
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,URI="audio/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="sub",NAME="EN",URI="https://subs.cdn/en.m3u8"
#EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID="cc",NAME="CC1",INSTREAM-ID="CC1"
#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1280x720,CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aud"
720p/index.m3u8?token=abc
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
https://other.cdn/live/360p.m3u8
#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH=100000,URI="iframes/720.m3u8"
"""
    out = rewrite_playlist(master, "https://cdn.example/live/master.m3u8?sig=1", wrap)
    assert [unwrap(u) for u in uris(out)] == [
        "https://cdn.example/live/720p/index.m3u8?token=abc",
        "https://other.cdn/live/360p.m3u8",
    ]
    assert [unwrap(u) for u in attr_uris(out)] == [
        "https://cdn.example/live/session.key",
        "https://cdn.example/live/audio/en.m3u8",
        "https://subs.cdn/en.m3u8",
        "https://cdn.example/live/iframes/720.m3u8",
    ]
    # Tags and their other attributes survive intact.
    assert '#EXT-X-MEDIA:TYPE=CLOSED-CAPTIONS,GROUP-ID="cc",NAME="CC1",INSTREAM-ID="CC1"' in out
    assert 'CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aud"' in out
    assert out.startswith("#EXTM3U\n")


def test_media_playlist_key_map_and_segments():
    media = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:4
#EXT-X-MEDIA-SEQUENCE:100
#EXT-X-MAP:URI="init.mp4",BYTERANGE="720@0"
#EXT-X-KEY:METHOD=AES-128,URI="../keys/k1.bin?t=9",IV=0x0123456789abcdef0123456789abcdef
#EXTINF:4.0,
seg100.m4s
#EXTINF:4.0,
/abs/root/seg101.m4s
#EXT-X-KEY:METHOD=NONE
#EXTINF:4.0,
https://edge2.example/seg102.m4s?x=1
#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://fairplay-key",KEYFORMAT="com.apple.streamingkeydelivery"
#EXT-X-PART:DURATION=1.0,URI="part103.0.m4s"
#EXT-X-PRELOAD-HINT:TYPE=PART,URI="part103.1.m4s"
"""
    out = rewrite_playlist(media, "https://cdn.example/a/b/chunklist.m3u8", wrap)
    assert [unwrap(u) for u in uris(out)] == [
        "https://cdn.example/a/b/seg100.m4s",
        "https://cdn.example/abs/root/seg101.m4s",
        "https://edge2.example/seg102.m4s?x=1",
    ]
    attrs = attr_uris(out)
    assert unwrap(attrs[0]) == "https://cdn.example/a/b/init.mp4"
    assert unwrap(attrs[1]) == "https://cdn.example/a/keys/k1.bin?t=9"
    assert attrs[2] == "skd://fairplay-key"  # DRM key URIs are left alone
    assert unwrap(attrs[3]) == "https://cdn.example/a/b/part103.0.m4s"
    assert unwrap(attrs[4]) == "https://cdn.example/a/b/part103.1.m4s"
    assert 'BYTERANGE="720@0"' in out
    assert "IV=0x0123456789abcdef0123456789abcdef" in out
    assert "#EXT-X-KEY:METHOD=NONE" in out
    assert "#EXT-X-MEDIA-SEQUENCE:100" in out


def test_relative_uris_resolve_against_redirected_base():
    out = rewrite_playlist("#EXTM3U\n#EXTINF:2,\nseg.ts\n", "https://final.cdn/x/y/z.m3u8", wrap)
    assert unwrap(uris(out)[0]) == "https://final.cdn/x/y/seg.ts"


def test_crlf_and_whitespace_tolerated():
    out = rewrite_playlist("#EXTM3U\r\n#EXTINF:2,\r\n  seg.ts  \r\n\r\n", "http://h/p.m3u8", wrap)
    assert unwrap(uris(out)[0]) == "http://h/seg.ts"


def test_looks_like_playlist():
    assert looks_like_playlist("http://h/a.m3u8?x", "")
    assert looks_like_playlist("http://h/a", "application/x-mpegURL")
    assert looks_like_playlist("http://h/a", "application/vnd.apple.mpegurl; charset=utf-8")
    assert not looks_like_playlist("http://h/a.ts", "video/mp2t")


def test_ts_sync_offset_finds_packets_after_fake_image_header():
    from app.proxy import ts_sync_offset

    png = b"\x89PNG\r\n\x1a\n" + b"\x00G" * 300  # stray 0x47 bytes inside the "image"
    ts = (b"\x47" + b"\x10" * 187) * 8
    assert ts_sync_offset(png + ts) == len(png)
    assert ts_sync_offset(ts) == 0
    assert ts_sync_offset(png) is None


def test_relay_falls_back_from_chrome_client_and_remembers(tmp_path):
    """A Chrome-like client refused (403) -> plain httpx is tried and kept."""
    import asyncio

    import httpx

    from app.proxy import Relay
    from app.store import Store, Stream

    calls = {"chrome": 0, "plain": 0}

    class FakeChromeResp:
        status_code = 403
        headers = {"server": "cdn"}
        url = "https://cdn.example/x.m3u8"

        async def aiter_content(self):
            yield b"denied"

        async def aclose(self):
            pass

    class FakeChrome:
        async def request(self, method, url, headers=None, stream=True):
            calls["chrome"] += 1
            return FakeChromeResp()

    def plain(request):
        calls["plain"] += 1
        return httpx.Response(200, text="#EXTM3U\n#EXTINF:2,\nseg.ts\n")

    async def run():
        store = Store(tmp_path)
        s = store.add(Stream(id="", source_url="https://site/a", title="t", kind="hls", method="browser",
                             is_live=True, created_at="now", upstream_url="https://cdn.example/x.m3u8"))
        relay = Relay(store, httpx.AsyncClient(transport=httpx.MockTransport(plain)), None, None, chrome=FakeChrome())
        r1 = await relay.direct_index(s, "http://lan:8088")
        r2 = await relay.direct_index(s, "http://lan:8088")
        return r1.status_code, r2.status_code, relay.client_for[s.id]

    assert asyncio.run(run()) == (200, 200, "httpx")
    assert calls == {"chrome": 1, "plain": 2}  # chrome tried once, then skipped


def test_relay_survives_expired_variant_links_and_flaky_upstream(tmp_path):
    """Variant URLs carry a token that rotates on every master fetch, and the
    origin throws occasional 503s. VLC keeps reloading the *old* variant URL;
    the relay must keep answering 200 with a fresh playlist."""
    import asyncio
    from urllib.parse import parse_qs, urlsplit

    import httpx

    from app.proxy import Relay, b64url_decode
    from app.store import Store, Stream

    state = {"tok": 0, "n": 0}

    def origin(request):
        state["n"] += 1
        if state["n"] % 4 == 0:  # flaky CDN
            return httpx.Response(503)
        url = request.url
        if url.path == "/master.m3u8":
            state["tok"] += 1
            return httpx.Response(200, text=f"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1000\nv.m3u8?tok={state['tok']}\n")
        if url.path == "/v.m3u8":
            if url.params.get("tok") != str(state["tok"]):
                return httpx.Response(403, text="token expired")
            return httpx.Response(200, text="#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nseg1.ts\n")
        return httpx.Response(404)

    async def run():
        store = Store(tmp_path)
        s = store.add(Stream(id="", source_url="https://site/a", title="t", kind="hls", method="yt-dlp",
                             is_live=True, created_at="now", upstream_url="https://cdn.example/master.m3u8"))
        relay = Relay(store, httpx.AsyncClient(transport=httpx.MockTransport(origin)), None, None)
        relay_retries = []
        master = await relay.direct_index(s, "http://lan:8088")
        variant_proxied = [l for l in master.body.decode().splitlines() if l.startswith("http")][0]
        variant = b64url_decode(parse_qs(urlsplit(variant_proxied).query)["u"][0])
        # VLC reloads the same variant URL many times; rotate the token in between.
        for _ in range(8):
            state["tok"] += 1  # someone else fetched the master: our link is now stale
            r = await relay.part(s, variant, "http://lan:8088", None)
            relay_retries.append(r.status_code)
            if hasattr(r, "body") and r.status_code == 200:
                assert "#EXTINF" in r.body.decode()
        return relay_retries

    assert asyncio.run(run()) == [200] * 8


def test_stalled_segment_is_cut_off_not_hung(tmp_path, monkeypatch):
    import asyncio

    import httpx

    import app.proxy as proxy
    from app.store import Store, Stream

    monkeypatch.setattr(proxy, "STALL_TIMEOUT", 0.3)

    class Stall(httpx.AsyncByteStream):
        def __init__(self, first: bool):
            self.first = first

        async def __aiter__(self):
            if self.first:
                yield b"\x47" * 188
            await asyncio.sleep(30)  # upstream goes silent
            yield b"never"

    def origin(request):
        return httpx.Response(200, headers={"content-type": "video/mp2t"},
                              stream=Stall(first="mid" in request.url.path))

    async def run():
        store = Store(tmp_path)
        s = store.add(Stream(id="", source_url="https://site/a", title="t", kind="hls", method="yt-dlp",
                             is_live=True, created_at="now", upstream_url="https://cdn.example/m.m3u8"))
        relay = proxy.Relay(store, httpx.AsyncClient(transport=httpx.MockTransport(origin)), None, None)
        before = await asyncio.wait_for(relay.part(s, "https://cdn.example/before.ts", "http://lan", None), 5)
        mid = await asyncio.wait_for(relay.part(s, "https://cdn.example/mid.ts", "http://lan", None), 5)
        got = b"".join([c async for c in mid.body_iterator])
        return before.status_code, len(got), [e["status"] for e in relay.events[s.id]]

    status, size, events = asyncio.run(asyncio.wait_for(run(), 10))
    assert status == 504 and size == 188
    assert events.count("stalled") == 2
