# StreamSlinger

Paste a stream website URL on your phone or computer. A few seconds later it's playing in **VLC on your Apple TV**, and there's nothing to type on the TV.

StreamSlinger is a single Docker container for Unraid, or any Docker host. It:

1. **finds the real video** behind a stream page. It tries `yt-dlp` first, which handles Twitch and about a thousand other sites. If that fails, a headless Chromium opens the page, digs through the embedded players and clicks play, then captures the `.m3u8` it loads.
2. **relays it** through your server, adding the Referer, Origin, User-Agent and cookies the site expects. VLC can't send those headers itself, so without the relay these streams won't play.
3. **puts it on your channel**: a fixed link, `http://<unraid-ip>:8088/live.m3u8`, that always plays whatever you sent last.

> Not supported: DRM services (Netflix, Disney+, DAZN apps, etc.). Some sites actively block automated browsers. Only use it for streams you're allowed to watch.

---

## Install on Unraid

### Option A: template (recommended)
1. On the Unraid console (or over SSH), run:
   ```bash
   wget -O /boot/config/plugins/dockerMan/templates-user/my-streamslinger.xml https://raw.githubusercontent.com/kunf/streamSlinger/main/unraid/streamslinger.xml
   ```
2. **Docker** tab → **Add Container** → pick **StreamSlinger** from the *Template* dropdown → **Apply**.

### Option B: manual
**Docker → Add Container**:

| Field | Value |
|---|---|
| Repository | `ghcr.io/kunf/streamslinger:latest` |
| Network | `bridge` |
| Port | container `8088` → host `8088` |
| Path | container `/config` → `/mnt/user/appdata/streamslinger` |
| Extra Parameters (advanced view) | `--shm-size=1g` (Chromium needs it) |
| Variables | `PUID=99`, `PGID=100`, `UPDATE_YTDLP_ON_START=true` |

### docker compose (any host)
```bash
docker compose up -d
```
This uses the `docker-compose.yml` in this repo.

Then open **`http://<unraid-ip>:8088`** on your phone or computer. On a phone, *Add to Home Screen* makes it one tap away.

---

## One-time Apple TV setup
1. In the web page, copy the **Play this in VLC** link (`http://<unraid-ip>:8088/live.m3u8`).
2. On the Apple TV, open **VLC → Network Stream**, type that address once and play it.
3. VLC remembers it in the list under the address field on the **Network Stream** screen.

After that the routine is: paste a link on your phone, wait for the board to light up, then pick the saved channel address in VLC's Network Stream list.
If you send a new stream while VLC is already playing, press back and pick the channel again.

Every stream also gets its own direct link (the copy button in *Recent*) if you prefer to keep several.

---

## Settings (environment variables)

| Variable | Default | What it does |
|---|---|---|
| `PORT` | `8088` | Port the web UI and stream relay listen on |
| `PUID` / `PGID` | `99` / `100` | User/group that owns `/config` (Unraid's nobody:users) |
| `UPDATE_YTDLP_ON_START` | `true` | Updates yt-dlp on every start. Site extractors break often; keep this on. |
| `CONFIG_DIR` | `/config` | Where the stream history (`streams.json`) and the last failure's debug screenshot live |
| `UPSTREAM_CLIENT` | `auto` | `auto` fetches streams found by the browser with a Chrome-like connection and falls back to a plain one if refused; `httpx` always uses the plain one |
| `SNIFF_TIMEOUT` | `45` | Seconds the headless browser spends looking for the video on a page (long enough to sit through a pre-roll ad) |
| `AD_MAX_SECONDS` | `90` | A finished stream shorter than this is treated as a pre-roll ad and skipped while waiting for the real (live) stream |

---

## Troubleshooting

| Symptom | Try |
|---|---|
| "No playable video found" | Tap **screenshot and network log** under the error, or open `http://<unraid-ip>:8088/debug`. It shows what the server's browser saw on the last failed page and every network request it made, with likely video requests highlighted. If the player sits inside another page, paste the player page's own link instead (often an iframe or a "Link 1 / Link 2" page). |
| Plays a few seconds then freezes, or no sound | Open `http://<unraid-ip>:8088/debug`. It shows how the live channel is being played and every request to the stream's server (failures in red). Streams play through the **direct relay** by default. If one freezes or has no sound, switch it to **Compatibility** on that page, then reopen the channel in VLC. In compatibility mode ffmpeg combines picture and a separate sound track into one simple stream, and keeps reloading the live playlist through hiccups. |
| Twitch stopped working | Restart the container. It picks up the newest yt-dlp at startup. |
| VLC plays the old stream | Press back in VLC and pick the channel again. VLC doesn't reload a playlist mid-play. |
| VLC shows an error right away | Check that the Apple TV and Unraid are on the same network and that `http://<unraid-ip>:8088/live.m3u8` opens in a desktop VLC. |
| Stream buffers | The relay passes bytes straight through, so the bottleneck is usually the source site. Try another source link. |
| Container logs | Unraid Docker tab → StreamSlinger icon → **Logs**. |

---

## Development
```bash
pip install -r requirements-dev.txt
```
```bash
uvicorn app.main:app --reload --port 8088
```
```bash
pytest -q
```
The image is built and published to `ghcr.io/kunf/streamslinger` by GitHub Actions on every push to `main` and on `v*` tags. After the first publish, set the package to **Public** under GitHub → Packages → streamslinger → Package settings. Otherwise Unraid can't pull it.

Design notes for the web UI are in [`DESIGN.md`](DESIGN.md) and [`PRODUCT.md`](PRODUCT.md).
