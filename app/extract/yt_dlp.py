"""yt-dlp backend (used as a library, never as a subprocess)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import yt_dlp

from . import Resolved, kind_from_url

log = logging.getLogger(__name__)

# Prefer a single HLS rendition set (yt-dlp exposes the master playlist as
# ``manifest_url``), then anything with audio+video in one URL.
FORMAT = "best[protocol^=m3u8]/best[protocol*=dash]/best"

YDL_OPTS: dict[str, Any] = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "skip_download": True,
    "format": FORMAT,
    "socket_timeout": 15,
    # Generic extractor on arbitrary pages is fine, but never let it shell out
    # or spend ages following embeds.
    "extract_flat": False,
    "playlist_items": "1",
}


def _pick_format(info: dict[str, Any]) -> dict[str, Any]:
    """Return the format dict yt-dlp selected (or the info itself for single-URL results)."""
    if info.get("requested_formats"):
        # Separate video+audio was chosen; prefer one that carries a manifest
        # (ffmpeg/VLC can then mux the renditions), else the video track.
        fmts = info["requested_formats"]
        return next((f for f in fmts if f.get("manifest_url")), fmts[0])
    return info


def info_to_resolved(info: dict[str, Any]) -> Resolved | None:
    """Map a yt-dlp info dict to a :class:`Resolved` (pure; unit-tested)."""
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            return None
        info = {**entries[0], "title": entries[0].get("title") or info.get("title")}

    fmt = _pick_format(info)
    protocol = str(fmt.get("protocol") or info.get("protocol") or "")
    manifest = fmt.get("manifest_url")
    url = fmt.get("url") or info.get("url")

    if protocol.startswith("m3u8"):
        kind, url = "hls", manifest or url
    elif "dash" in protocol:
        kind, url = "dash", manifest or url
    else:
        kind = kind_from_url(url or "") or "file"
        if kind == "hls" and manifest:
            url = manifest
    if not url:
        return None

    headers = dict(fmt.get("http_headers") or info.get("http_headers") or {})
    return Resolved(
        url=url,
        kind=kind,
        method="yt-dlp",
        title=str(info.get("fulltitle") or info.get("title") or ""),
        is_live=bool(info.get("is_live")),
        headers=headers,
    )


def _extract_sync(url: str) -> Resolved | None:
    with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
        info = ydl.extract_info(url, download=False)
        if not info:
            return None
        info = ydl.sanitize_info(info)
    return info_to_resolved(info)


async def extract(url: str) -> Resolved | None:
    """Run yt-dlp in a worker thread. Raises on extractor errors."""
    return await asyncio.to_thread(_extract_sync, url)
