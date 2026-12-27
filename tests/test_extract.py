"""yt-dlp mapping and resolve() orchestration, with yt-dlp / browser mocked."""

import asyncio

import pytest

import app.extract as extract
from app.extract import NoStreamFound, Resolved, browser, kind_from_url
from app.extract import yt_dlp as ytb

TWITCH_INFO = {
    "id": "somechannel",
    "title": "somechannel (live) 2026-12-15 15:00",
    "fulltitle": "Playing games",
    "is_live": True,
    "extractor_key": "TwitchStream",
    "format_id": "1080p60",
    "protocol": "m3u8_native",
    "url": "https://video-weaver.fra05.hls.ttvnw.net/v1/playlist/abc.m3u8",
    "manifest_url": "https://usher.ttvnw.net/api/channel/hls/somechannel.m3u8?sig=x&token=y",
    "http_headers": {"User-Agent": "Mozilla/5.0 yt", "Accept": "*/*"},
}


def test_twitch_info_uses_master_manifest():
    r = ytb.info_to_resolved(TWITCH_INFO)
    assert r == Resolved(
        url=TWITCH_INFO["manifest_url"], kind="hls", method="yt-dlp", title="Playing games",
        is_live=True, headers={"User-Agent": "Mozilla/5.0 yt", "Accept": "*/*"},
    )


def test_dash_and_file_and_playlist_mapping():
    dash = {"title": "d", "protocol": "http_dash_segments", "url": "https://x/frag", "manifest_url": "https://x/m.mpd"}
    assert ytb.info_to_resolved(dash).kind == "dash"
    assert ytb.info_to_resolved(dash).url == "https://x/m.mpd"

    vod = {"title": "v", "protocol": "https", "url": "https://x/video.mp4", "http_headers": {"Referer": "https://p/"}}
    r = ytb.info_to_resolved(vod)
    assert (r.kind, r.url, r.is_live, r.headers) == ("file", "https://x/video.mp4", False, {"Referer": "https://p/"})

    merged = {
        "title": "m",
        "requested_formats": [
            {"protocol": "https", "url": "https://x/v.mp4"},
            {"protocol": "https", "url": "https://x/a.m4a"},
        ],
    }
    assert ytb.info_to_resolved(merged).url == "https://x/v.mp4"

    playlist = {"_type": "playlist", "title": "list", "entries": [None, {"protocol": "m3u8", "url": "https://x/a.m3u8"}]}
    r = ytb.info_to_resolved(playlist)
    assert (r.kind, r.url, r.title) == ("hls", "https://x/a.m3u8", "list")
    assert ytb.info_to_resolved({"_type": "playlist", "entries": []}) is None
    assert ytb.info_to_resolved({"title": "nothing"}) is None


def test_extract_sync_with_mocked_youtubedl(monkeypatch):
    seen = {}

    class FakeYDL:
        def __init__(self, opts):
            seen["opts"] = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download):
            seen["url"], seen["download"] = url, download
            return dict(TWITCH_INFO)

        @staticmethod
        def sanitize_info(info):
            return info

    monkeypatch.setattr(ytb.yt_dlp, "YoutubeDL", FakeYDL)
    r = asyncio.run(ytb.extract("https://www.twitch.tv/somechannel"))
    assert r.url == TWITCH_INFO["manifest_url"]
    assert seen["download"] is False and seen["opts"]["noplaylist"] is True


def test_kind_from_url():
    assert kind_from_url("https://x/a.m3u8?x=1") == "hls"
    assert kind_from_url("https://x/manifest", "application/dash+xml") == "dash"
    assert kind_from_url("https://x/v.mp4") == "file"
    assert kind_from_url("https://x/api/thing") is None


def _patch(monkeypatch, ytdlp_result=None, ytdlp_error=None, sniff_result=None):
    calls = {"ytdlp": 0, "sniff": 0}

    async def fake_extract(url):
        calls["ytdlp"] += 1
        if ytdlp_error:
            raise ytdlp_error
        return ytdlp_result

    async def fake_sniff(url, timeout=None):
        calls["sniff"] += 1
        if sniff_result is None:
            raise NoStreamFound("nothing sniffed")
        return sniff_result

    monkeypatch.setattr(ytb, "extract", fake_extract)
    monkeypatch.setattr(browser, "sniff", fake_sniff)
    return calls


def test_resolve_prefers_ytdlp(monkeypatch):
    res = Resolved("https://x/a.m3u8", "hls", "yt-dlp")
    calls = _patch(monkeypatch, ytdlp_result=res)
    assert asyncio.run(extract.resolve("https://site.example/v")) is res
    assert calls == {"ytdlp": 1, "sniff": 0}


def test_resolve_falls_back_to_browser(monkeypatch):
    sniffed = Resolved("https://cdn/x.m3u8", "hls", "browser", headers={"Referer": "https://embed/"})
    calls = _patch(monkeypatch, ytdlp_error=RuntimeError("Unsupported URL"), sniff_result=sniffed)
    assert asyncio.run(extract.resolve("https://sports.example/game")) is sniffed
    assert calls == {"ytdlp": 1, "sniff": 1}

    calls = _patch(monkeypatch, ytdlp_result=None, sniff_result=sniffed)
    assert asyncio.run(extract.resolve("https://sports.example/game")) is sniffed


def test_ytdlp_ad_result_falls_back_to_browser(monkeypatch):
    # Generic extractor picked the pre-roll <video> on a sports page.
    ad = Resolved("https://site.example/ads/preroll.mp4", "file", "yt-dlp")
    sniffed = Resolved("https://cdn/x.m3u8", "hls", "browser")
    calls = _patch(monkeypatch, ytdlp_result=ad, sniff_result=sniffed)
    assert asyncio.run(extract.resolve("https://sports.example/game")) is sniffed
    assert calls == {"ytdlp": 1, "sniff": 1}


def test_twitch_never_uses_browser(monkeypatch):
    calls = _patch(monkeypatch, ytdlp_error=RuntimeError("channel is offline"))
    with pytest.raises(NoStreamFound, match="offline"):
        asyncio.run(extract.resolve("https://www.twitch.tv/somechannel"))
    assert calls == {"ytdlp": 1, "sniff": 0}


def test_resolve_timeout(monkeypatch):
    async def slow(url):
        await asyncio.sleep(5)

    monkeypatch.setattr(ytb, "extract", slow)
    monkeypatch.setattr(extract, "RESOLVE_TIMEOUT", 0.2)
    with pytest.raises(extract.ExtractTimeout):
        asyncio.run(extract.resolve("https://sports.example/game"))


def test_clean_headers():
    out = browser.clean_headers({
        ":authority": "x", "referer": "https://p/", "user-agent": "UA", "cookie": "a=1",
        "accept-encoding": "gzip", "range": "bytes=0-", "host": "cdn", "sec-fetch-mode": "cors",
    })
    assert out == {"Referer": "https://p/", "User-Agent": "UA", "Cookie": "a=1", "Sec-Fetch-Mode": "cors"}


def test_playlist_verdict_tells_preroll_ads_from_live_streams():
    from app.extract.browser import playlist_verdict

    ad = "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:5,\na1.ts\n#EXTINF:5,\na2.ts\n#EXTINF:5,\na3.ts\n#EXT-X-ENDLIST\n"
    live = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:9001\n#EXTINF:6,\ns1.ts\n#EXTINF:6,\ns2.ts\n"
    movie = "#EXTM3U\n" + "#EXTINF:10,\nm.ts\n" * 30 + "#EXT-X-ENDLIST\n"
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nv.m3u8\n"
    bodies = {"https://ads.example/ad.m3u8": ad, "https://cdn.example/live.m3u8": live,
              "https://cdn.example/movie.m3u8": movie, "https://cdn.example/master.m3u8": master}
    assert playlist_verdict("https://ads.example/ad.m3u8", bodies) == "ad"
    assert playlist_verdict("https://cdn.example/live.m3u8", bodies) == "real"
    assert playlist_verdict("https://cdn.example/movie.m3u8", bodies) == "real"  # long VOD is fine
    assert playlist_verdict("https://cdn.example/master.m3u8", bodies) == "unknown"  # variant not seen yet
    bodies["https://cdn.example/v.m3u8"] = ad
    assert playlist_verdict("https://cdn.example/master.m3u8", bodies) == "ad"  # judged by its variant
    bodies["https://cdn.example/v.m3u8"] = live
    assert playlist_verdict("https://cdn.example/master.m3u8", bodies) == "real"
