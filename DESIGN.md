---
name: StreamSlinger
description: Paste a stream page, and the stadium scoreboard relights with what's on the live channel.
colors:
  ground: "#0b100d"
  panel: "#0f1f17"
  panel-2: "#142219"
  housing: "#1d2721"
  display: "#070b09"
  rule: "#26342c"
  rule-strong: "#3a4b40"
  amber: "#ffb31a"
  amber-hover: "#ffc24a"
  amber-pressed: "#e9a010"
  amber-low: "#a07a2a"
  amber-dim: "#6b5220"
  amber-ink: "#1a1203"
  lampwhite: "#f2ecdc"
  red: "#ff6a58"
  ink: "#e6ebe4"
  ink-2: "#a3b3a8"
  ink-3: "#7d8f83"
typography:
  board-display:
    fontFamily: "Doto, ui-monospace, monospace"
    fontSize: "1.875rem"
    fontWeight: 800
    lineHeight: 1.2
  board-clock:
    fontFamily: "Doto, ui-monospace, monospace"
    fontSize: "1.5rem"
    fontWeight: 800
    lineHeight: 1
    letterSpacing: "0.02em"
    fontFeature: "tnum"
  wordmark:
    fontFamily: "Saira Condensed, Arial Narrow, sans-serif-condensed, system-ui, sans-serif"
    fontSize: "1.375rem"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "0.06em"
  caption:
    fontFamily: "Saira Condensed, Arial Narrow, sans-serif-condensed, system-ui, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "0.1em"
  caption-sm:
    fontFamily: "Saira Condensed, Arial Narrow, sans-serif-condensed, system-ui, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "0.1em"
  tag:
    fontFamily: "Saira Condensed, Arial Narrow, sans-serif-condensed, system-ui, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 700
    lineHeight: 1.4
    letterSpacing: "0.1em"
  title:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "1rem"
    fontWeight: 600
    lineHeight: 1.5
  body:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.5
  body-sm:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.5
  meta:
    fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, Helvetica Neue, sans-serif"
    fontSize: "0.8125rem"
    fontWeight: 400
    lineHeight: 1.5
  link-mono:
    fontFamily: "ui-monospace, SF Mono, Menlo, Consolas, monospace"
    fontSize: "0.9375rem"
    fontWeight: 500
    lineHeight: 1.3
rounded:
  lamp: "3px"
  board: "6px"
  control: "8px"
  round: "50%"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  board-pad: "16px"
  board-pad-wide: "24px"
  section: "24px"
  section-lg: "40px"
components:
  button-primary:
    backgroundColor: "{colors.amber}"
    textColor: "{colors.amber-ink}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "52px"
    width: "6.5rem"
  button-primary-hover:
    backgroundColor: "{colors.amber-hover}"
  button-primary-active:
    backgroundColor: "{colors.amber-pressed}"
  button-ghost:
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "44px"
  button-ghost-hover:
    backgroundColor: "{colors.panel-2}"
  button-icon:
    textColor: "{colors.ink-2}"
    rounded: "{rounded.control}"
    size: "44px"
  input-send:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    padding: "0 14px"
    height: "52px"
  channel-url:
    backgroundColor: "{colors.ground}"
    textColor: "{colors.lampwhite}"
    typography: "{typography.link-mono}"
    rounded: "{rounded.control}"
    padding: "10px 12px"
    height: "44px"
  board:
    backgroundColor: "{colors.panel}"
    rounded: "{rounded.board}"
  lamp-window:
    backgroundColor: "{colors.display}"
    textColor: "{colors.amber}"
    typography: "{typography.board-display}"
    rounded: "{rounded.lamp}"
    padding: "0.1em 0.2em"
  onair-tag:
    backgroundColor: "{colors.amber}"
    textColor: "{colors.amber-ink}"
    typography: "{typography.tag}"
    rounded: "{rounded.lamp}"
    padding: "0 6px"
  toast:
    backgroundColor: "{colors.lampwhite}"
    textColor: "{colors.ground}"
    rounded: "{rounded.control}"
    padding: "10px 16px"
---

# Design System: StreamSlinger

## Overview

**Creative North Star: "The Stadium Scoreboard"**

The live channel is a lit scoreboard bolted into a dark stand. One board, a matte bottle-green face in a painted steel housing, tells you what is on right now in amber dot-matrix lamps; everything else on the page (the paste field, the recent list, the setup hint) serves that board and stays quiet around it. The board is the only place lamps burn, so its state is legible at a glance from across a room: unlit lamps for no signal, half-lit and pulsing while a stream is being extracted, full amber when the channel is set.

Everything outside the lamp window is read or operated, not watched, and speaks in the platform's own sans. Panel captions are painted on, in a condensed uppercase face, the way a stadium stencils section names onto steel. The board relights row by row when a new title lands and its clock counts elapsed seconds in lamp numerals while work is in progress; that is the motion vocabulary, and it is mechanical (stepped), not fluid.

The world refuses the generic dark media-server dashboard: no card grids, no sidebar, no single-accent-on-grey chrome, and no neon glow. Lamps are flat discs of colour, the way a photographed scoreboard reads, never haloed.

**Key Characteristics:**
- One lit object per screen: the scoreboard, with amber lamps only inside it (plus the Send button and the On channel tag, which are the board's own colour carried to the actions that feed it).
- Three voices with strict territories: Doto lamps on the board, Saira Condensed painted captions, system sans for everything else.
- Dark green-black ground, tonal panels, hairline rules; one soft drop shadow, on the board alone.
- Single centred column, 720px max, phone-first.
- Stepped, mechanical motion that vanishes under reduced motion.

## Colors

A night-stadium palette: green-black steel, incandescent amber lamps, one paper-warm lamp-white, and home-team red for failure.

### Primary
- **Incandescent Amber** (#ffb31a): lit lamps. The board title when a stream is on the channel, the busy clock, the status lamp when the server is up, the Send button, the On channel tag, focus rings, text caret and selection.
- **Half-Lit Amber** (#a07a2a): lamps warming up. The idle clock and the board title in the empty and busy states (busy pulses between this and full amber). Reads at 5.0:1 inside the lamp window; on the open panel it is used only for the large bold clock numerals (4.3:1, large-text range).
- **Unlit Lamp** (#6b5220): a dark bulb. Decorative only: the status lamp before the first health check and the unlit dots in the icon. Never text.
- **Lamp Ink** (#1a1203): text on amber (10.4:1).

### Secondary
- **Lamp White** (#f2ecdc): names. Board caption, the subtitle under a lit title, the channel URL, the wordmark, and the toast face.
- **Home Red** (#ff6a58): failure only. Server down status, error messages, invalid input border, delete hover.

### Neutral
- **Stand** (#0b100d): page ground; also the recessed channel-URL well and toast text.
- **Board Face** (#0f1f17): the scoreboard panel and the send input.
- **Board Face Lower** (#142219): the channel strip under the lamp window; hover fill for ghost and icon buttons.
- **Painted Steel** (#1d2721): the 6px board housing.
- **Lamp Window** (#070b09): the near-black display behind the dot grid.
- **Rule** (#26342c) and **Rule Strong** (#3a4b40): hairlines between rows and panels; ghost button and input borders.
- **Ink** (#e6ebe4), **Ink 2** (#a3b3a8), **Ink 3** (#7d8f83): painted text in three steps: primary, secondary (captions, status, meta), tertiary (hint, placeholder, disclosure chevron). Ink 3 holds 5.0:1 on the board face.

### Named Rules
**The Lamps Live On The Board Rule.** Amber is light, not decoration: it appears as text only inside the board (title, clock) and as a fill only on things that put a stream on the board (Send, On channel tag) or confirm it is reachable (status lamp, focus). If amber shows up somewhere that is neither, it is wrong.

**The Red Means Failed Rule.** Home Red is reserved for something that did not work. It is never a brand accent, a hover colour for neutral actions, or a highlight.

## Typography

**Lamp Font:** Doto (variable, self-hosted `fonts/doto-latin.woff2`, fallback ui-monospace). A dot-matrix face drawn on a 0.1em dot grid; it is the scoreboard's lamps, so it appears on the board and nowhere else.
**Painted Font:** Saira Condensed 700 (self-hosted, fallback Arial Narrow). Always uppercase, always tracked; stencilled panel captions, the wordmark, the On channel tag.
**Reading Font:** the system UI sans stack. Everything a person reads or operates: titles, buttons, inputs, hints, messages.
**Link Font:** the system monospace stack, only for the channel URL so it can be read and retyped exactly.

### Hierarchy
- **Board Display** (Doto 800, 1.875rem, 2.5rem at 640px and up, line-height 1.2, clamped to two lines): the stream title in the lamp window.
- **Board Clock** (Doto 800, 1.5rem, 1.75rem at 640px and up, line-height 1, 0.02em, tabular numerals): elapsed time while sending; the colon is drawn as two lamp dots on the same 0.1em pitch.
- **Wordmark** (Saira Condensed 700, 1.375rem, 0.06em, uppercase, Lamp White).
- **Caption** (Saira Condensed 700, 0.875rem, 0.1em, uppercase, Ink 2; Lamp White on the board head): section headings and field labels. Caption Small (0.8125rem) for the caption inside the channel strip.
- **Tag** (Saira Condensed 700, 0.75rem, 0.1em, uppercase): the On channel tag.
- **Title** (system 600, 1rem, clamped to two lines): recent stream names.
- **Body** (system 400, 1rem/1.5) and **Body Small** (0.9375rem): board subtitle, messages, setup steps, buttons (600).
- **Meta** (system 400, 0.8125rem): status text, host and time, hint.

### Named Rules
**The Dot Grid Rule.** Doto is set only at line-height 1.2 (twelve dot rows per line) with padding in tenths of an em, and the unlit lamp pattern behind it is a 0.1em radial-gradient grid offset to the same origin, so lit and unlit lamps share one pitch. Any new lamp surface keeps font size, line-height and padding in em multiples of 0.1, or the dots drift off the bulbs.

**The Three Voices Rule.** Lamp, paint, and reading type never trade places: no Doto outside the board, no Saira Condensed in sentence case or for body copy, no system sans inside the lamp window.

## Layout

A single column, max 720px, centred, with the header and main sharing that measure. Body padding is 16px on phones (32px bottom, safe-area aware) and 32px top at 640px and up. The order is fixed: header (wordmark left, server status right), the board, the send form 24px below it, the recent list 40px below that. On phones the board, the paste field and Send all sit within the first 640px.

Inside the board, padding is 16px on phones and 24px from 640px. Rhythm runs on 4/8/12/16/24/40px; small internal gaps are 8px. Recent rows are a two-row grid on phones (meta and tools, then the Put on channel button below) and a single row from 640px (meta, button, tools). One breakpoint at 640px, plus a 399px step that shrinks the channel URL to 0.8125rem.

## Elevation & Depth

Depth comes from tone, not shadow: Stand, then Board Face, then the darker recessed Lamp Window and URL well. Hairline rules separate strips and rows.

**Shadow Vocabulary**
- **Board mount** (`0 0 0 1px #000, 0 10px 30px -12px rgba(0, 0, 0, .7)`): the scoreboard only; a black seam plus a soft drop so the board hangs off the stand.
- **Toast lift** (`0 6px 24px rgba(0, 0, 0, .45)`): the transient toast only.
- **Input focus** (`0 0 0 1px var(--amber)`): doubles the input border to 2px amber on focus; a ring, not a glow.

### Named Rules
**The Flat Lamp Rule.** Lamps never glow. No text-shadow, blur, bloom or amber box-shadow on lit elements; brightness is carried by colour alone (full, half-lit, unlit).

## Shapes

Small, engineered radii. The board housing is 6px; the lamp window and On channel tag are 3px; buttons, inputs, URL well and toast are 8px; status lamps are circles. The housing is a solid 6px Painted Steel border, the only thick stroke in the system. Every other edge is a 1px hairline. Icons are 24-unit stroked outlines at 1.75 stroke width with round caps, inherited from currentColor, rendered at 20px.

## Components

### The Scoreboard (signature)
A bottle-green board in a 6px steel housing with the board mount shadow. Head: Lamp White caption left, Doto clock right. Face: the lamp window (dot-grid background, Doto title) and a Lamp White subtitle below. Lower strip (Board Face Lower, top hairline): Caption Small, the channel URL well with Copy, and the setup disclosure. States are set on `data-state`: **empty** shows "No signal" in Half-Lit Amber with an Ink 2 subtitle; **busy** pulses the title between Half-Lit and full Amber (1.6s) and lights the clock to full amber while it counts; **live** shows the title in full Amber with a Lamp White subtitle. When a new title lands it **relights** top to bottom in 24 stepped bands over 288ms (clip-path), disabled under reduced motion.

### Buttons
- **Primary (Send):** Amber fill, Lamp Ink text, 600 weight at 1rem, 8px radius, 52px tall and at least 6.5rem wide beside the input. Hover #ffc24a, pressed #e9a010. One per screen.
- **Ghost (Copy, Cancel, Put on channel):** transparent with a Rule Strong border and Ink text, 44px tall, 14px side padding, optional 20px leading icon. Hover fills Board Face Lower with an Ink 3 border; pressed fills Rule.
- **Icon (row copy, delete):** 44px square, Ink 2 icon. Hover goes to Ink on Board Face Lower; delete hovers to Home Red.
- All: transitions 150ms on the shared ease; disabled is 45% opacity. Focus is the global 2px amber outline at 2px offset.

### Input (stream URL)
Board Face fill, Rule Strong border, 8px radius, 52px tall, 14px padding, amber caret, Ink 3 placeholder. Hover border Ink 3; focus border plus 1px ring in Amber (no outline); invalid border Home Red. While busy, text dims to Ink 2 and Send swaps for Cancel.

### Channel URL Well
A recessed Stand well with a Rule border, 8px radius, min 44px tall, monospace Lamp White text that wraps and selects whole on tap.

### Status Lamp
An 8px circle beside Meta text in the header: Unlit Lamp while checking, Amber when the server answers, Home Red (text too) when it is down.

### Recent Row
Hairline-separated list. Title (600, two-line clamp), meta line (host, time) in Ink 2, and when the row is on the channel an **On channel tag** (Amber fill, Lamp Ink, painted Tag type, 3px radius) replaces the Put on channel button. Pending rows drop to 50% opacity.

### Toast
Lamp White rectangle (8px radius) with Stand text, 600 at 0.9375rem, bottom-centred, rising 12px and fading in over 180ms, held 2.4s.

## Do's and Don'ts

### Do:
- **Do** keep amber (#ffb31a) for lamps on the board and for the actions that feed the board (Send, On channel tag, focus).
- **Do** set every Doto surface at line-height 1.2 with em padding in multiples of 0.1, over the 0.1em unlit-lamp grid.
- **Do** use Saira Condensed 700 uppercase with 0.1em tracking for captions and labels (0.06em for the wordmark).
- **Do** keep lamp states to three brightnesses: full (#ffb31a), half-lit (#a07a2a), unlit (#6b5220, decorative only).
- **Do** keep touch targets at 44px minimum (52px for the send row).
- **Do** make motion stepped and mechanical (the 24-step relight, the ticking clock) and drop it entirely under reduced motion.

### Don't:
- **Don't** put Doto anywhere off the board: not headings, not buttons, not empty states.
- **Don't** add glow, bloom, text-shadow or amber box-shadows to lamps.
- **Don't** use Home Red (#ff6a58) for anything but failure.
- **Don't** add cards, sidebars or a second accent hue; new content goes into the single 720px column as hairline-separated rows.
- **Don't** use Half-Lit Amber (#a07a2a) for small text on the open panel; it is text-safe only inside the lamp window or at clock size.
- **Don't** shadow anything except the board and the toast.
