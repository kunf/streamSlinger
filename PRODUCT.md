# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack
delegated: static HTML/CSS/vanilla JS in `web/`, served by the container's FastAPI app. No build step, so the Docker image stays simple and the page works offline on the LAN.

## Users
One technical owner (the person who runs the Unraid server). They know VLC and their network. They paste a stream page URL from a phone or a computer (equal priority), then watch on an Apple TV using VLC.

## Product Purpose
Turn a streaming *website* (Twitch, sports streaming sites with embedded players) into a plain stream URL that VLC on Apple TV can play, with no manual digging through dev tools, no header tricks, and no typing long URLs on a TV remote. Success: paste → about 5–25 s later → it's playing on the TV.

## Positioning
A "channel" link that never changes (`http://<host>:8088/live.m3u8`). You enter it in VLC on the Apple TV once; VLC's Network Stream screen remembers it, and whatever was sent last plays there. (VLC for tvOS has no verified way to favourite a network URL, so the product never promises one.) The container also relays the stream with the headers the site requires, which VLC can't send itself.

## Operating Context
Home LAN. Unraid server running Docker. Phone or laptop browser on the same network. VLC for tvOS: Network Stream (remembers recent addresses). Streams are often live sports with a kickoff deadline, so speed and confidence matter.

## Capabilities and Constraints
- Paste URL → extraction (yt-dlp, then headless-browser sniffing). Takes 5–25 s and can fail (no stream found, timeout).
- Returns a per-stream play URL and makes it the current live channel.
- History of the last 20: set as live, copy link, delete.
- LAN-only, no authentication. Port 8088.
- Cannot play DRM services. Some sites block automation.
- Terminology: "stream" (an extracted item), "live channel" (the permanent link), "send" (the action).

## Brand Commitments
Name: StreamSlinger. No other assets exist yet.

## Evidence on Hand
None. No users, testimonials or metrics. Don't fabricate any.

## Product Principles
1. One action. Pasting is the whole job; everything else is secondary.
2. Set up once. The live channel removes the TV-side step after the first time.
3. Honest waiting. Extraction is slow and fallible; always show what's happening and why it failed.
4. Terse for an expert. No marketing and no hand-holding beyond the one-time VLC setup hint.

## Accessibility & Inclusion
WCAG AA contrast and target sizes; keyboard-operable; respects reduced motion.
