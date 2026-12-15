# StreamSlinger — internal contract

Single container. LAN-only, no auth. Listens on **port 8088** (env `PORT`, default 8088).
Image: `ghcr.io/kunf/streamslinger`. Appdata volume: `/config` (history JSON, settings).

## Layout

```
app/
  main.py            FastAPI app, routes below, serves web/ as static
  extract/           yt_dlp.py, browser.py (Playwright sniffer), __init__.py (resolve())
  proxy.py           HLS/DASH/progressive relay with header injection + playlist rewrite
  store.py           in-memory + /config/streams.json persistence
web/
  index.html, app.css, app.js   (no build step, vanilla)
tests/
Dockerfile, docker-compose.yml, unraid/streamslinger.xml, .github/workflows/docker.yml
```

## Primary targets
- **Twitch** (live + VODs): yt-dlp. Twitch HLS URLs expire; re-resolve on demand
  (store the source page URL; when the upstream master playlist returns 4xx, re-extract once).
- **Sports streaming sites**: pages with nested iframes, ad popups, referer/origin-protected
  HLS. Playwright sniffer: load page, follow into iframes, attempt clicking play
  (center of largest video/iframe), close popup pages, capture first media request
  (`.m3u8`, `.mpd`, `.mp4`, content-type `application/vnd.apple.mpegurl` /
  `application/x-mpegurl` / `application/dash+xml`), and record the request headers
  that accompanied it (Referer, Origin, User-Agent, Cookie). Timeout ~25s.

## Stream object
```json
{
  "id": "a1b2c3",               // short slug, 6 chars [a-z0-9]
  "source_url": "https://...",  // what the user pasted
  "title": "string",
  "kind": "hls" | "dash" | "file",
  "method": "yt-dlp" | "browser",
  "is_live": true,
  "created_at": "ISO-8601",
  "play_url": "http://<host>/s/a1b2c3/index.m3u8",   // absolute, built from request Host header
  "live_url": "http://<host>/live.m3u8"
}
```
Upstream URL + headers are stored server-side only, never returned.

## HTTP API
| Method | Path | Notes |
|---|---|---|
| POST | `/api/streams` | body `{"url": "...", "request_id": "..."}` → 201 Stream. Also sets it as the current "live" channel. `request_id` is optional (1-64 chars `[A-Za-z0-9_-]`, client-generated) and makes the request cancellable. Errors: 400 `{"error":"invalid_url","message":...}`, 400 `{"error":"invalid_request_id",...}`, 409 `{"error":"cancelled",...}`, 422 `{"error":"no_stream_found","message":...}`, 504 `{"error":"timeout",...}` |
| DELETE | `/api/requests/{request_id}` | → 204 always (idempotent). Cancels that pending POST: its extraction is cancelled (browser sniff aborted; a running yt-dlp thread is abandoned) and its result is never stored nor made live; the POST answers 409 `cancelled`. Cancelled ids are remembered for 10 min, so a DELETE that arrives before the POST still wins. |
| GET | `/api/streams` | → `{"items":[Stream...], "live_id": "a1b2c3"|null}` newest first, max 20 |
| DELETE | `/api/streams/{id}` | → 204 |
| POST | `/api/streams/{id}/live` | make this the live channel → 200 Stream |
| GET | `/api/health` | → `{"ok":true,"version":"..."}` |
| GET | `/s/{id}/index.m3u8` | proxied playlist (HLS) — always `application/vnd.apple.mpegurl` |
| GET | `/s/{id}/p?u=<b64url>` | proxied sub-playlist/segment/key; playlists rewritten recursively |
| POST | `/api/streams/{id}/mode` | body `{"mode": "auto"|"remux"|"direct"}` → 200 Stream. `auto` = compatibility (ffmpeg remux) for streams found by the browser sniffer, direct relay for yt-dlp ones. |
| GET | `/s/{id}/direct.m3u8` | the relayed upstream playlist, never remuxed (`?best=1` keeps only the top variant); compatibility mode's ffmpeg reads this |
| GET | `/debug` | HTML diagnostics: live channel playback mode, ffmpeg state, recent upstream requests, upstream playlists, last failed lookup |
| GET | `/live.m3u8` | 302 → `/s/{live_id}/index.m3u8`; 404 if none. (Also `/live` alias.) |

For `kind: "file"` or `"dash"`: `/s/{id}/index.m3u8` still exists — for dash/file, it
remuxes via ffmpeg to HLS on the fly (`-c copy`, HLS into a temp dir) so VLC always gets one URL shape.
Proxy must stream bytes (no full buffering), forward Range, and rewrite every URI in
playlists (variant playlists, `#EXT-X-KEY URI=`, `#EXT-X-MAP URI=`, `#EXT-X-MEDIA URI=`) to absolute `/s/{id}/p?u=...` URLs.
