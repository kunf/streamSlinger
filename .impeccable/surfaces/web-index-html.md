---
version: 1
slug: "web-index-html"
primary_target: "web/index.html"
related_targets: []
---

# Surface: StreamSlinger web UI (web/index.html)

Scope: the only page of the app. Mode: Operate. Audience: one technical owner, phone (couch, dim TV room) and desktop equally.
Job: paste a stream page URL → wait 5–25 s → it's on the permanent VLC channel. Secondary: copy links, re-send an older stream to the channel, delete.
Constraints: LAN http (not a secure context, so no Clipboard API; copy needs an execCommand fallback). No build step. The user ranked "too slow to use" as the failure that matters most.

## Direction contract

- THESIS: The live channel is a stadium scoreboard. One lit board tells you what's on right now, and everything else serves it. It refuses the generic dark media-server dashboard of cards, sidebars and a single accent.
- OWN-WORLD: A matte bottle-green/black scoreboard panel, incandescent amber lamps for live data, lamp-white for names, home-red for failure. Doto dot-matrix only on the board. Painted condensed labels (Saira Condensed) for panel captions. System UI sans for everything you read or operate. Flat lamps, with no glow halos.
- STORY: I see what's on the channel. I paste a URL, and the board's clock counts while it works. The board relights with the new title, and the TV picks it up from the same channel link. Older streams below can be put back on the board with one tap.
- FIRST VIEWPORT: Mobile, top to bottom: a slim header (wordmark + server status), the scoreboard (LIVE CHANNEL caption, dot-matrix title, the channel URL with Copy), then the paste field with Send directly under it, all inside the first 640 px. On desktop the same column is centred at about 720 px, with recent streams below.
- FORM: candidate 2 of 7 (stadium scoreboard; user chose the pick card over assigned candidate 7, team kit) · seed:1a5ec39def7f49b0 (degraded roll, no challengers)
- FINISH: "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"

Signature move: the scoreboard's game clock counts elapsed seconds in lamp numerals during extraction, then the board relights row by row (about 240 ms, sweep disabled under reduced motion) with the new stream title.
