"""Headless-Chromium network sniffer (Playwright, async).

Loads the page like a real browser, walks into (nested) iframes, tries to start
playback, closes ad popups, and captures the first media manifest request
together with the exact headers Chromium sent with it (Referer, Origin,
User-Agent, Cookie, ...). Those headers are later replayed by the proxy.
"""

from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import AD_MEDIA_HINTS, ExtractTimeout, NoStreamFound, Resolved, kind_from_url, probe_is_live

log = logging.getLogger(__name__)

SNIFF_TIMEOUT = float(os.environ.get("SNIFF_TIMEOUT", "45"))
# A finished (#EXT-X-ENDLIST) HLS playlist shorter than this is treated as a
# pre-roll ad: keep watching the page for the real (live) stream.
AD_MAX_SECONDS = float(os.environ.get("AD_MAX_SECONDS", "90"))
# A master playlist whose variants we haven't seen after this long is accepted as is.
MASTER_GRACE = 5.0
_EXTINF = re.compile(r"#EXTINF:\s*([0-9.]+)")


async def _fetch_text(url: str, headers: dict[str, str]) -> str | None:
    import httpx

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=6, headers=headers) as client:
            r = await client.get(url)
            return r.text if r.status_code < 400 else None
    except Exception:  # noqa: BLE001
        return None


async def _media_duration(url: str, headers: dict[str, str]) -> float | None:
    """Duration of a progressive media file via ffprobe (None if unknown)."""
    import shutil

    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    h = dict(headers)
    ua = next((h.pop(k) for k in list(h) if k.lower() == "user-agent"), None)
    cmd = [ffprobe, "-v", "error", "-rw_timeout", "8000000"]
    if ua:
        cmd += ["-user_agent", ua]
    if h:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in h.items())]
    cmd += ["-show_entries", "format=duration", "-of", "csv=p=0", url]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
        )
        out, _ = await asyncio.wait_for(proc.communicate(), 12)
        return float(out.decode().strip().splitlines()[0])
    except Exception:  # noqa: BLE001 - unknown length: don't treat it as an ad
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        return None


async def is_short_ad(cand, bodies: dict[str, str]) -> bool:
    """True if the candidate is a finished stream shorter than AD_MAX_SECONDS."""
    if cand.kind == "file":
        d = await _media_duration(cand.url, cand.headers)
        return d is not None and 0 < d < AD_MAX_SECONDS
    if cand.kind != "hls":
        return False
    text = bodies.get(cand.url) or await _fetch_text(cand.url, cand.headers)
    if not text:
        return False
    url = cand.url
    if "#EXT-X-STREAM-INF" in text:
        from ..proxy import variant_urls

        variants = variant_urls(text, url)
        if not variants:
            return False
        url = variants[0]
        text = bodies.get(url) or await _fetch_text(url, cand.headers)
        if not text:
            return False
    return playlist_verdict(url, {url: text}) == "ad"


def playlist_verdict(url: str, bodies: dict[str, str]) -> str:
    """'ad' for a short finished playlist, 'real' otherwise, 'unknown' for a
    master playlist none of whose variants has been seen yet."""
    body = bodies.get(url)
    if body is None:
        return "real"  # DASH or body unavailable: trust it
    if "#EXT-X-STREAM-INF" in body:
        from ..proxy import variant_urls

        verdicts = {playlist_verdict(v, bodies) for v in variant_urls(body, url) if v in bodies}
        if not verdicts:
            return "unknown"
        return "real" if "real" in verdicts else "ad"
    if "#EXT-X-ENDLIST" in body:
        total = sum(float(x) for x in _EXTINF.findall(body))
        if total < AD_MAX_SECONDS:
            return "ad"
    return "real"
# Responses whose body we peek at for a disguised HLS playlist (#EXTM3U).
_PEEK_TYPES = {"xhr", "fetch", "other", "media", "image", "script", "stylesheet"}
_PEEK_MAX_BYTES = 2_000_000

# Hide the usual automation giveaways; many stream sites refuse to start the
# player (or redirect) when they detect a headless/automated browser.
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = window.chrome || {runtime: {}};
Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
const _q = window.navigator.permissions && window.navigator.permissions.query;
if (_q) window.navigator.permissions.query = (p) => p && p.name === 'notifications'
  ? Promise.resolve({state: Notification.permission}) : _q(p);
"""
MAX_CONCURRENT_SNIFFS = int(os.environ.get("SNIFF_CONCURRENCY", "2"))

USER_AGENT = os.environ.get(
    "SNIFF_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
)

# Cheap ad/popup/tracker blocking by registrable-domain suffix. Not meant to
# be complete - just enough to keep the page fast and the popups away.
AD_DOMAINS: tuple[str, ...] = (
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "google-analytics.com", "googletagmanager.com", "googletagservices.com",
    "adservice.google.com", "amazon-adsystem.com", "adnxs.com", "criteo.com",
    "rubiconproject.com", "pubmatic.com", "openx.net", "taboola.com",
    "outbrain.com", "mgid.com", "popads.net", "popcash.net", "propellerads.com",
    "adsterra.com", "exoclick.com", "juicyads.com", "trafficjunky.net",
    "onclickads.net", "onclickperformance.com", "hilltopads.net", "a-ads.com",
    "admaven.com", "ad-maven.com", "clickadu.com", "adskeeper.com",
    "bidvertiser.com", "histats.com", "mc.yandex.ru", "scorecardresearch.com",
    "quantserve.com", "facebook.net", "connect.facebook.net", "hotjar.com",
    "rtmark.net", "dtscout.com", "adcash.com", "revcontent.com",
    "zeropark.com", "pushwhy.com", "richpush.co", "monetag.com",
    "highperformanceformat.com", "profitablecpmrate.com", "effectivegatecpm.com",
) + tuple(d.strip() for d in os.environ.get("SNIFF_BLOCK_DOMAINS", "").split(",") if d.strip())

# Typical play-button selectors of common web players (video.js, JW Player,
# Clappr, Plyr, Flowplayer, MediaElement, generic).
PLAY_SELECTORS = (
    ".vjs-big-play-button", ".jw-icon-display", ".jw-display-icon-container",
    ".plyr__control--overlaid", "[data-plyr='play']", ".fp-play", ".fp-ui",
    ".mejs__overlay-button", ".play-wrapper", ".clappr-player .play",
    "button[aria-label*='play' i]", "[title*='play' i]", ".play-button",
    ".playButton", "#play", ".btn-play", "button.play", ".play",
)

# Navigation failures that mean the page itself is unreachable.
FATAL_NAV_ERRORS = (
    "ERR_NAME_NOT_RESOLVED", "ERR_CONNECTION_REFUSED", "ERR_ADDRESS_UNREACHABLE",
    "ERR_INTERNET_DISCONNECTED", "ERR_NAME_RESOLUTION_FAILED", "ERR_CONNECTION_RESET",
    "ERR_UNSAFE_PORT",
)

# Request headers that must not be replayed upstream (hop-by-hop, per-request).
_DROP_HEADERS = {
    "host", "connection", "content-length", "range", "accept-encoding",
    "if-range", "if-none-match", "if-modified-since", "upgrade",
    "proxy-connection", "keep-alive", "transfer-encoding", "te",
}


def _host_in(url: str, domains: tuple[str, ...]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def clean_headers(headers: dict[str, str]) -> dict[str, str]:
    """Keep the headers worth replaying; normalise names to Title-Case."""
    out = {}
    for name, value in headers.items():
        lname = name.lower()
        if lname.startswith(":") or lname in _DROP_HEADERS:
            continue
        out["-".join(p.capitalize() for p in lname.split("-"))] = value
    return out


@dataclass
class _Candidate:
    url: str
    kind: str
    headers: dict[str, str] = field(default_factory=dict)
    seen_at: float = 0.0


@dataclass
class _Capture:
    manifest: _Candidate | None = None  # hls / dash (the chosen one)
    manifests: list = field(default_factory=list)  # every served hls/dash, in order
    bodies: dict = field(default_factory=dict)  # url -> HLS playlist text seen
    skipped_ads: list = field(default_factory=list)
    rejected: set = field(default_factory=set)  # verified ads: never choose again
    file: _Candidate | None = None  # progressive media, lower priority
    found: asyncio.Event = field(default_factory=asyncio.Event)
    file_found_at: float | None = None


_semaphores: dict[int, asyncio.Semaphore] = {}


def _semaphore() -> asyncio.Semaphore:
    # One semaphore per event loop (tests run several loops).
    loop = asyncio.get_running_loop()
    return _semaphores.setdefault(id(loop), asyncio.Semaphore(MAX_CONCURRENT_SNIFFS))


def _fallback_executables() -> list[str]:
    patterns = [
        "/opt/pw-browsers/chromium-*/chrome-linux*/chrome",
        "/ms-playwright/chromium-*/chrome-linux*/chrome",
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome"),
        "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
    ]
    found: list[str] = []
    for pat in patterns:
        found.extend(sorted(glob.glob(pat), reverse=True))
    return [p for p in found if os.access(p, os.X_OK)]


async def launch_browser(pw):
    """Launch Chromium: ``$CHROMIUM_PATH`` > Playwright default > any found binary."""
    args = [
        "--autoplay-policy=no-user-gesture-required",
        "--mute-audio",
        "--disable-blink-features=AutomationControlled",
        "--disable-dev-shm-usage",
        # No phoning home (component updates, safe-browsing lists, ...).
        "--disable-component-update",
        "--disable-background-networking",
        "--no-first-run",
    ]
    explicit = os.environ.get("CHROMIUM_PATH")
    if explicit:
        return await pw.chromium.launch(executable_path=explicit, args=args)
    try:
        # "chromium" channel = the full browser in new headless mode, which
        # looks like regular Chrome; the default is the stripped headless shell.
        return await pw.chromium.launch(channel="chromium", args=args)
    except Exception:  # noqa: BLE001
        pass
    try:
        return await pw.chromium.launch(args=args)
    except Exception as first_error:  # noqa: BLE001
        for exe in _fallback_executables():
            try:
                return await pw.chromium.launch(executable_path=exe, args=args)
            except Exception:  # noqa: BLE001
                continue
        raise first_error


async def _click_play(page) -> None:
    """One round of "make it play": play() videos, click play buttons, click
    the centre of the biggest player."""
    frames = [f for f in page.frames if not f.is_detached()]
    for frame in frames:
        try:
            await frame.evaluate(
                "() => document.querySelectorAll('video').forEach(v => {"
                " v.muted = true; const p = v.play(); if (p) p.catch(() => {}); })"
            )
        except Exception:  # noqa: BLE001 - frames come and go
            pass
    for frame in frames:
        for sel in PLAY_SELECTORS:
            try:
                loc = frame.locator(sel).first
                if await loc.count() and await loc.is_visible():
                    await loc.click(timeout=1000)
                    break
            except Exception:  # noqa: BLE001
                continue

    # Real mouse click at the centre of the largest <video> in any frame, or
    # the largest top-level <iframe>. A real click at page coordinates lands
    # on whatever is deepest at that point, including nested iframes.
    best, best_area = None, 0.0
    for frame in frames:
        selector = (
            "video, [id*='player' i], [class*='player' i], [class*='jwplayer' i], [class*='video-js' i]"
            if frame is not page.main_frame
            else "video, iframe, [id*='player' i], [class*='player' i]"
        )
        try:
            handles = await frame.query_selector_all(selector)
        except Exception:  # noqa: BLE001
            continue
        for h in handles:
            try:
                box = await h.bounding_box()
            except Exception:  # noqa: BLE001
                box = None
            if box and box["width"] >= 200 and box["height"] >= 120 and box["width"] * box["height"] > best_area:
                best, best_area = box, box["width"] * box["height"]
    vp = page.viewport_size or {"width": 1280, "height": 720}
    if best:
        x, y = best["x"] + best["width"] / 2, best["y"] + best["height"] / 2
    else:
        x, y = vp["width"] / 2, vp["height"] / 2
    if 0 <= x <= vp["width"] and 0 <= y <= vp["height"]:
        try:
            await page.mouse.click(x, y)
        except Exception:  # noqa: BLE001
            pass


async def sniff(url: str, timeout: float | None = None) -> Resolved:
    """Load ``url`` in headless Chromium and capture the stream it plays."""
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover - dependency is required
        raise NoStreamFound("browser sniffer unavailable (playwright not installed)") from exc

    timeout = SNIFF_TIMEOUT if timeout is None else timeout
    async with _semaphore():
        async with async_playwright() as pw:
            browser = await launch_browser(pw)
            try:
                return await _sniff_with_browser(browser, url, timeout)
            finally:
                await browser.close()


async def _sniff_with_browser(browser, url: str, timeout: float) -> Resolved:
    deadline = time.monotonic() + timeout
    remaining = lambda: max(0.0, deadline - time.monotonic())  # noqa: E731

    context = await browser.new_context(
        user_agent=USER_AGENT,
        viewport={"width": 1280, "height": 720},
        ignore_https_errors=True,
        locale="en-US",
    )
    await context.add_init_script(STEALTH_JS)
    cap = _Capture()
    netlog: list[dict] = []
    page = await context.new_page()
    origin_host = urlsplit(url).hostname
    loaded = False

    async def route_handler(route):
        req = route.request
        if _host_in(req.url, AD_DOMAINS):
            try:
                return await route.abort()
            except Exception:  # noqa: BLE001
                return
        # Once loaded, don't let ad clicks navigate the main page off-site.
        if loaded and req.is_navigation_request() and urlsplit(req.url).hostname != origin_host:
            try:
                is_main = req.frame == page.main_frame
            except Exception:  # noqa: BLE001 - popup navigations have no frame yet
                is_main = False
            if is_main:
                return await route.abort()
        try:
            await route.continue_()
        except Exception:  # noqa: BLE001 - page/popup closed meanwhile
            pass

    await context.route("**/*", route_handler)

    async def consider(request, kind: str | None) -> None:
        if kind is None or _host_in(request.url, AD_DOMAINS) or AD_MEDIA_HINTS.search(request.url):
            return
        if kind == "file" and request.resource_type != "media":
            return
        if kind != "file" and any(c.url == request.url for c in cap.manifests):
            return
        if kind == "file" and (cap.file is not None or cap.manifest is not None or request.url in cap.rejected):
            return
        try:
            headers = clean_headers(await request.all_headers())
        except Exception:  # noqa: BLE001 - request may be gone already
            headers = clean_headers(request.headers)
        if "Cookie" not in headers:
            try:
                cookies = await context.cookies([request.url])
                if cookies:
                    headers["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
            except Exception:  # noqa: BLE001
                pass
        cand = _Candidate(request.url, kind, headers, time.monotonic())
        if kind == "file":
            if cap.file is None:
                cap.file, cap.file_found_at = cand, time.monotonic()
        else:
            cap.manifests.append(cand)
        log.info("sniffer saw %s %s", kind, request.url)
        choose()

    def choose(final: bool = False) -> None:
        """Pick the first manifest that isn't a pre-roll ad. A master playlist
        is judged by its variants once the player fetches one."""
        if cap.manifest is not None:
            return
        now = time.monotonic()
        for c in cap.manifests:
            if c.url in cap.rejected:
                continue
            verdict = playlist_verdict(c.url, cap.bodies)
            if verdict == "unknown" and (final or now - c.seen_at > MASTER_GRACE):
                verdict = "real"
            if verdict == "ad":
                if c.url not in cap.skipped_ads:
                    cap.skipped_ads.append(c.url)
                    log.info("sniffer skipped short ad playlist %s", c.url)
                continue
            if verdict == "real":
                cap.manifest = c
                cap.found.set()
                log.info("sniffer chose %s %s", c.kind, c.url)
                return

    async def on_response(response):
        ct = (await _safe_header(response, "content-type")).lower()
        if len(netlog) < 300:
            try:
                rtype = response.request.resource_type
            except Exception:  # noqa: BLE001
                rtype = "?"
            netlog.append({"status": response.status, "type": rtype, "content_type": ct[:60], "url": response.url[:400]})
        # Only take media the server actually served. Players often try one
        # CDN, get refused (403) and fail over to another; the refused URL
        # would be useless to us too.
        kind = kind_from_url(response.url, ct)
        if kind is not None:
            if response.status >= 400:
                log.info("sniffer skipped refused %s (%s) %s", kind, response.status, response.url)
                return
            if kind == "hls" and response.status == 200:
                try:
                    body = await response.body()
                except Exception:  # noqa: BLE001 - body unavailable: trust the URL/type
                    body = b"#EXTM3U"
                if not body[:64].lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"#EXTM3U"):
                    log.info("sniffer skipped non-playlist response %s", response.url)
                    return
                if body != b"#EXTM3U":
                    cap.bodies[response.url] = body[:_PEEK_MAX_BYTES].decode("utf-8", errors="replace")
            await consider(response.request, kind)
            choose()
            return
        # Disguised playlists (served as .png/.txt/.js/json, octet-stream...):
        # peek at the body for the HLS signature.
        if response.status != 200 or "html" in ct or "video/" in ct:
            return
        try:
            if response.request.resource_type not in _PEEK_TYPES:
                return
            length = int(await _safe_header(response, "content-length") or 0)
            if length > _PEEK_MAX_BYTES:
                return
            body = await response.body()
        except Exception:  # noqa: BLE001 - body not available (redirect, aborted...)
            return
        if body[:64].lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"#EXTM3U"):
            log.info("sniffer found disguised HLS playlist %s (content-type %r)", response.url, ct)
            cap.bodies[response.url] = body.decode("utf-8", errors="replace")
            await consider(response.request, "hls")
            choose()

    async def on_page(new_page):
        if new_page is not page:  # popup / new tab: almost always an ad
            try:
                await new_page.close()
            except Exception:  # noqa: BLE001
                pass

    context.on("response", on_response)
    context.on("page", on_page)

    nav_error: Exception | None = None
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=max(1000, remaining() * 1000 * 0.8))
    except Exception as exc:  # noqa: BLE001 - keep sniffing even if load is slow
        nav_error = exc
        log.info("navigation issue for %s: %s", url, exc)
        if any(code in str(exc) for code in FATAL_NAV_ERRORS):
            # Nothing to sniff on Chromium's error page; don't burn the whole timeout.
            await context.close()
            raise NoStreamFound(f"could not load page: {_first_line(exc)}") from exc
    loaded = True

    # Give autoplaying players a moment before we start clicking.
    await _wait(cap.found, min(3.0, remaining()))

    def open_manifests() -> bool:
        return any(c.url not in cap.rejected and c.url not in cap.skipped_ads for c in cap.manifests)

    chosen = None
    while remaining() > 0:
        while not cap.found.is_set() and remaining() > 0:
            choose()
            if cap.found.is_set():
                break
            # A progressive file was seen a while ago and no manifest followed: try it.
            if cap.file_found_at is not None and not open_manifests() and time.monotonic() - cap.file_found_at > 4:
                break
            # While a pre-roll ad plays, don't click around: the player moves on by itself.
            if not cap.skipped_ads:
                await _click_play(page)
            await _wait(cap.found, min(3.0 if not cap.skipped_ads else 1.5, remaining()))
        choose(final=True)
        cand = cap.manifest or (cap.file if not open_manifests() else None)
        if cand is None:
            break
        # Check the candidate's real length ourselves: the page may have shown
        # us a pre-roll ad (a short finished playlist or a short MP4).
        if await is_short_ad(cand, cap.bodies):
            log.info("sniffer rejected %s as a pre-roll ad (shorter than %.0fs): %s", cand.kind, AD_MAX_SECONDS, cand.url)
            cap.rejected.add(cand.url)
            cap.skipped_ads.append(cand.url)
            if cand is cap.manifest:
                cap.manifest = None
                cap.found.clear()
            else:
                cap.file, cap.file_found_at = None, None
            continue
        chosen = cand
        break
    title = ""
    try:
        title = await asyncio.wait_for(page.title(), 2)
    except Exception:  # noqa: BLE001
        pass
    if chosen is None:
        await _save_failure(page, url, title, netlog)
    await context.close()

    if chosen is None:
        if nav_error is not None and "Timeout" in type(nav_error).__name__:
            raise ExtractTimeout(f"page did not load within {timeout:.0f}s")
        if nav_error is not None:
            raise NoStreamFound(f"could not load page: {_first_line(nav_error)}")
        if cap.skipped_ads:
            raise NoStreamFound(
                f"only a short ad played within {timeout:.0f}s; the real stream never started"
            )
        raise NoStreamFound("no media stream was requested by the page")

    is_live = await probe_is_live(chosen.url, chosen.kind, chosen.headers)
    return Resolved(
        url=chosen.url,
        kind=chosen.kind,
        method="browser",
        title=title or urlsplit(url).hostname or "",
        is_live=is_live,
        headers=chosen.headers,
    )


def debug_dir():
    from ..store import resolve_config_dir

    return resolve_config_dir() / "debug"


async def _save_failure(page, url: str, title: str, netlog: list[dict]) -> None:
    """Keep a screenshot + network log of the last failed sniff for /debug."""
    try:
        d = debug_dir()
        d.mkdir(parents=True, exist_ok=True)
        try:
            await page.screenshot(path=str(d / "last-failure.png"), timeout=5000)
        except Exception:  # noqa: BLE001
            (d / "last-failure.png").unlink(missing_ok=True)
        frames = []
        for f in page.frames:
            try:
                frames.append(f.url[:400])
            except Exception:  # noqa: BLE001
                pass
        info = {
            "source_url": url,
            "final_url": page.url[:400],
            "title": title,
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "frames": frames,
            "responses": netlog,
        }
        (d / "last-failure.json").write_text(json.dumps(info, indent=1), "utf-8")
    except Exception as exc:  # noqa: BLE001 - debugging aid only
        log.warning("could not save sniff debug info: %s", exc)


def _first_line(exc: Exception) -> str:
    """Playwright errors carry a multi-line call log; keep the useful part."""
    return (str(exc).strip().splitlines() or [type(exc).__name__])[0].removeprefix("Page.goto: ")


async def _safe_header(response, name: str) -> str:
    try:
        return await response.header_value(name) or ""
    except Exception:  # noqa: BLE001
        return ""


async def _wait(event: asyncio.Event, seconds: float) -> None:
    if seconds <= 0:
        return
    try:
        await asyncio.wait_for(event.wait(), seconds)
    except asyncio.TimeoutError:
        pass
