"""Stream extraction: yt-dlp first, headless-browser sniffer as fallback.

``resolve(url)`` returns a :class:`Resolved` describing the upstream media URL
and the request headers it needs, or raises :class:`NoStreamFound` /
:class:`ExtractTimeout`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

# Overall budget for one resolve() call (yt-dlp attempt + browser sniff).
RESOLVE_TIMEOUT = float(os.environ.get("RESOLVE_TIMEOUT", "75"))
YTDLP_TIMEOUT = float(os.environ.get("YTDLP_TIMEOUT", "30"))

# Sites where the browser fallback is pointless (yt-dlp is authoritative and a
# browser sniff would only find ad/preview streams).
YTDLP_ONLY_HOSTS = ("twitch.tv",)

# Media URLs that look like ad creatives rather than the actual stream.
AD_MEDIA_HINTS = re.compile(r"/ads?/|preroll|vast|advert|creative|doubleclick", re.I)


def looks_like_ad(url: str) -> bool:
    return bool(AD_MEDIA_HINTS.search(url))


class ExtractError(Exception):
    """Base class for extraction failures."""


class NoStreamFound(ExtractError):
    pass


class ExtractTimeout(ExtractError):
    pass


@dataclass
class Resolved:
    url: str
    kind: str  # "hls" | "dash" | "file"
    method: str  # "yt-dlp" | "browser"
    title: str = ""
    is_live: bool = False
    headers: dict[str, str] = field(default_factory=dict)


def kind_from_url(url: str, content_type: str = "") -> str | None:
    """Classify a media URL (or response content type) as hls/dash/file."""
    ct = content_type.lower()
    path = urlsplit(url).path.lower()
    if "mpegurl" in ct or path.endswith((".m3u8", ".m3u")):
        return "hls"
    if "dash+xml" in ct or path.endswith(".mpd"):
        return "dash"
    if ct.startswith("video/") or path.endswith((".mp4", ".m4v", ".mkv", ".webm", ".ts", ".mov")):
        return "file"
    return None


def _host_matches(url: str, domains: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


async def resolve(url: str) -> Resolved:
    """Resolve a page URL into a playable upstream stream."""
    try:
        return await asyncio.wait_for(_resolve(url), RESOLVE_TIMEOUT)
    except asyncio.TimeoutError as exc:
        raise ExtractTimeout(f"gave up after {RESOLVE_TIMEOUT:.0f}s") from exc


async def _resolve(url: str) -> Resolved:
    # Imported lazily so tests can monkeypatch the submodules and so the app
    # starts even if one of the optional backends is broken.
    from . import browser, yt_dlp as ytdlp_backend

    ytdlp_error: Exception | None = None
    try:
        res = await asyncio.wait_for(ytdlp_backend.extract(url), YTDLP_TIMEOUT)
        if res is not None and looks_like_ad(res.url):
            # yt-dlp's generic extractor grabbed the first <video> on the page,
            # which on sports sites is usually a pre-roll ad: sniff instead.
            log.info("yt-dlp result for %s looks like an ad (%s); trying the browser", url, res.url)
            res = None
        if res is not None and not _host_matches(url, YTDLP_ONLY_HOSTS) and await browser.is_short_ad(res, {}):
            # A short finished clip from a sports page is a pre-roll ad, not the game.
            log.info("yt-dlp result for %s is a short clip (%s); trying the browser", url, res.url)
            res = None
        if res is not None:
            return res
    except asyncio.TimeoutError as exc:
        ytdlp_error = exc
        log.info("yt-dlp timed out for %s", url)
    except Exception as exc:  # noqa: BLE001 - any yt-dlp failure means "try the browser"
        ytdlp_error = exc
        log.info("yt-dlp failed for %s: %s", url, exc)

    if _host_matches(url, YTDLP_ONLY_HOSTS):
        msg = str(ytdlp_error) if ytdlp_error else "yt-dlp found no playable format"
        raise NoStreamFound(f"Twitch: {msg} (is the channel offline?)")

    return await browser.sniff(url)


async def probe_is_live(url: str, kind: str, headers: dict[str, str]) -> bool:
    """Best-effort live/VOD detection by peeking at the manifest.

    HLS: live unless the media playlist has ``#EXT-X-ENDLIST`` or is a VOD
    playlist. DASH: ``type="dynamic"``. Progressive files are never live.
    Any network error yields ``True`` for manifests (sports streams are
    overwhelmingly live).
    """
    if kind == "file":
        return False
    import httpx
    from urllib.parse import urljoin

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=8, headers=headers) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            text = resp.text
            if kind == "dash":
                return 'type="dynamic"' in text
            if "#EXT-X-STREAM-INF" in text:
                # Master playlist: inspect the first variant.
                lines = text.splitlines()
                for i, line in enumerate(lines):
                    if line.startswith("#EXT-X-STREAM-INF"):
                        variant = next((l.strip() for l in lines[i + 1 :] if l.strip() and not l.startswith("#")), None)
                        if variant:
                            resp = await client.get(urljoin(str(resp.url), variant))
                            resp.raise_for_status()
                            text = resp.text
                        break
            return "#EXT-X-ENDLIST" not in text and "PLAYLIST-TYPE:VOD" not in text
    except Exception as exc:  # noqa: BLE001
        log.debug("live probe failed for %s: %s", url, exc)
        return True
