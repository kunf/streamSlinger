"use strict";

const $ = (id) => document.getElementById(id);
const el = {
  status: $("status"), statusText: $("status-text"),
  board: $("board"), clock: $("clock"), title: $("board-title"), sub: $("board-sub"),
  channelUrl: $("channel-url"),
  form: $("send"), input: $("url"), btn: $("send-btn"), cancel: $("cancel-btn"), msg: $("send-msg"),
  list: $("list"), empty: $("empty"), tpl: $("row-tpl"), toast: $("toast"),
};

const state = { items: [], liveId: null, busy: false, pending: null };
const liveUrl = `${location.origin}/live.m3u8`;
// Break only between host and path, never inside the address the owner types on the TV.
el.channelUrl.replaceChildren(location.origin, document.createElement("wbr"), "/live.m3u8");

/* ---------- API ---------- */
async function api(path, opts = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), opts.timeout ?? 15000);
  opts.signal?.addEventListener("abort", () => ctrl.abort());
  try {
    const res = await fetch(path, {
      ...opts,
      signal: ctrl.signal,
      headers: opts.body ? { "Content-Type": "application/json" } : undefined,
    });
    if (res.status === 204) return null;
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.message || `Server answered ${res.status}.`);
      err.code = data.error;
      throw err;
    }
    return data;
  } catch (e) {
    if (e.name === "AbortError") {
      const err = new Error("The server took too long to answer.");
      err.code = "timeout";
      throw err;
    }
    if (e instanceof TypeError) {
      const err = new Error("Can't reach the StreamSlinger server. Is the container running?");
      err.code = "offline";
      throw err;
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

/* ---------- Rendering ---------- */
const hostOf = (u) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };
const pad = (n) => String(n).padStart(2, "0");
const rel = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
function ago(iso) {
  const s = (Date.parse(iso) - Date.now()) / 1000;
  if (!isFinite(s)) return "";
  const a = Math.abs(s);
  if (a < 45) return "just now";
  if (a < 3600) return rel.format(Math.round(s / 60), "minute");
  if (a < 86400) return rel.format(Math.round(s / 3600), "hour");
  return rel.format(Math.round(s / 86400), "day");
}

function renderBoard({ relight = false } = {}) {
  if (state.busy) return;
  const live = state.items.find((s) => s.id === state.liveId);
  el.board.dataset.state = live ? "live" : "empty";
  if (live) {
    el.title.textContent = live.title || hostOf(live.source_url);
    el.sub.textContent = `${hostOf(live.source_url)}${live.is_live ? " · live" : ""}`;
  } else {
    el.title.textContent = "No signal";
    el.sub.textContent = "Send a stream below. It plays here and on your Apple TV.";
  }
  if (relight) {
    el.title.classList.remove("relight");
    void el.title.offsetWidth; // restart the animation
    el.title.classList.add("relight");
  }
}

function renderList() {
  el.list.replaceChildren();
  el.empty.hidden = state.items.length > 0;
  state.items.forEach((s) => {
    const row = el.tpl.content.firstElementChild.cloneNode(true);
    const name = s.title || hostOf(s.source_url);
    row.dataset.id = s.id;
    row.classList.toggle("is-live", s.id === state.liveId);
    row.querySelector(".title").textContent = name;
    row.querySelector(".title").title = name;
    const src = row.querySelector(".act-src");
    src.title = `Copy source link: ${s.source_url}`;
    src.setAttribute("aria-label", `Copy source link ${s.source_url}`);
    row.querySelector(".host-name").textContent = hostOf(s.source_url);
    const t = row.querySelector("time");
    t.dateTime = s.created_at;
    t.textContent = ago(s.created_at);
    row.querySelector(".act-live").setAttribute("aria-label", `Put ${name} on the channel`);
    row.querySelector(".act-copy").setAttribute("aria-label", `Copy direct link for ${name}`);
    row.querySelector(".act-copy").title = "Copy direct link";
    row.querySelector(".act-del").setAttribute("aria-label", `Remove ${name}`);
    row.querySelector(".act-del").title = "Remove";
    el.list.append(row);
  });
}

function render(opts) { renderBoard(opts); renderList(); }

// Doto's own colon is a cross at board weight; draw the separator as two lamps.
function setClock(mm, ss) {
  el.clock.replaceChildren(mm, Object.assign(document.createElement("span"), { className: "sep" }), ss);
}
setClock("--", "--");

/* ---------- Status ---------- */
function setStatus(kind, text) {
  el.status.dataset.state = kind;
  el.statusText.textContent = text;
}

async function refresh() {
  try {
    const data = await api("/api/streams");
    state.items = data.items || [];
    state.liveId = data.live_id ?? null;
    setStatus("ok", "Server ready");
    if (!state.build) api("/api/health").then((h) => { state.build = h.build; el.status.title = `Build ${h.build}`; $("build").textContent = `Build ${h.build} · `; }).catch(() => {});
    render();
  } catch (e) {
    setStatus("down", "Server offline");
  }
}

/* ---------- Send ---------- */
let clockTimer = null;
function startClock() {
  const t0 = Date.now();
  const onAir = state.items.find((s) => s.id === state.liveId);
  const keep = onAir ? ` The TV keeps playing ${onAir.title || hostOf(onAir.source_url)} until then.` : "";
  const tick = () => {
    const s = Math.floor((Date.now() - t0) / 1000);
    setClock(`${pad(Math.floor(s / 60))}`, `${pad(s % 60)}`);
    if (s === 10) el.sub.textContent = `Still looking. Sports sites can take up to a minute.${keep}`;
  };
  tick();
  clockTimer = setInterval(tick, 250);
}
function stopClock() { clearInterval(clockTimer); clockTimer = null; }

function setBusy(on, url) {
  state.busy = on;
  el.form.classList.toggle("is-busy", on);
  el.input.readOnly = on;
  if (on) {
    el.board.dataset.state = "busy";
    el.title.textContent = "Finding stream";
    el.sub.textContent = `Looking for the video on ${hostOf(url)}…`;
    startClock();
    el.cancel.focus({ preventScroll: true });
  } else {
    stopClock();
  }
}

// Cancel: abort our request and tell the server not to put the result on the channel.
el.cancel.addEventListener("click", async () => {
  const p = state.pending;
  if (!p) return;
  p.cancelled = true;
  state.pending = null;
  p.ctrl.abort();
  let ok = false;
  try { ok = (await fetch(`/api/requests/${encodeURIComponent(p.rid)}`, { method: "DELETE" })).ok; } catch {}
  setBusy(false);
  setClock("--", "--");
  renderBoard();
  if (ok) showMsg("Cancelled. Nothing changed on the channel.");
  else showMsg("Couldn't reach the server to cancel. The stream may still go on the channel.", "error");
  el.input.readOnly = false;
  el.input.focus();
  el.input.select();
});

function showMsg(text, tone) {
  el.msg.hidden = !text;
  el.msg.textContent = text || "";
  if (tone) el.msg.dataset.tone = tone; else delete el.msg.dataset.tone;
}

function normalise(raw) {
  let v = raw.trim();
  if (!v) return null;
  if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(v)) v = `https://${v}`;
  try {
    const u = new URL(v);
    if (!/^https?:$/.test(u.protocol) || !u.hostname.includes(".")) return null;
    return u.href;
  } catch { return null; }
}

async function send(raw) {
  if (state.busy) return;
  const url = normalise(raw);
  if (!url) {
    el.input.setAttribute("aria-invalid", "true");
    showMsg("That doesn't look like a web address. Paste the full link to the stream page.", "error");
    el.input.focus();
    return;
  }
  el.input.removeAttribute("aria-invalid");
  el.input.value = url;
  showMsg("");
  const pending = { rid: Math.random().toString(36).slice(2, 12), ctrl: new AbortController(), cancelled: false };
  state.pending = pending;
  setBusy(true, url);
  try {
    const stream = await api("/api/streams", {
      method: "POST", body: JSON.stringify({ url, request_id: pending.rid }), timeout: 90000, signal: pending.ctrl.signal,
    });
    if (pending.cancelled) return;
    state.pending = null;
    state.items = [stream, ...state.items.filter((s) => s.id !== stream.id)].slice(0, 20);
    state.liveId = stream.id;
    setBusy(false);
    el.input.value = "";
    render({ relight: true });
    toast("On the channel. Press play in VLC.");
  } catch (e) {
    if (pending.cancelled) return;
    state.pending = null;
    setBusy(false);
    setClock("--", "--");
    renderBoard();
    const msg = {
      no_stream_found: "No playable video found on that page. If the player sits inside another page, open just the player and paste that link. See what the server saw:",
      timeout: "The page took too long to give up its video. Try again, or paste the player page directly.",
      invalid_url: "The server rejected that address. Check the link and try again.",
    }[e.code] || e.message;
    showMsg(msg, "error");
    if (e.code === "no_stream_found" || e.code === "timeout") {
      const a = Object.assign(document.createElement("a"), { href: "/debug", target: "_blank", rel: "noopener", textContent: "screenshot and network log" });
      el.msg.append(" ", a);
    }
    if (e.code === "offline") setStatus("down", "Server offline");
  }
}

el.form.addEventListener("submit", (e) => { e.preventDefault(); send(el.input.value); });
el.input.addEventListener("input", () => { el.input.removeAttribute("aria-invalid"); if (!state.busy) showMsg(""); });
// Paste into an empty field = send immediately (one action from phone to TV).
el.input.addEventListener("paste", (e) => {
  const text = (e.clipboardData || window.clipboardData)?.getData("text") || "";
  if (el.input.value.trim() === "" && normalise(text)) {
    e.preventDefault();
    send(text);
  }
});

/* ---------- Row actions ---------- */
el.list.addEventListener("click", async (e) => {
  const btn = e.target.closest("button");
  const row = e.target.closest(".row");
  if (!btn || !row) return;
  const id = row.dataset.id;
  const item = state.items.find((s) => s.id === id);
  if (!item) return;

  if (btn.classList.contains("act-src")) {
    copy(item.source_url, "Source link copied");
    return;
  }
  if (btn.classList.contains("act-copy")) {
    copy(item.play_url, "Direct link copied");
    return;
  }
  btn.disabled = true;
  row.classList.add("is-pending");
  try {
    if (btn.classList.contains("act-live")) {
      await api(`/api/streams/${encodeURIComponent(id)}/live`, { method: "POST" });
      state.liveId = id;
      render({ relight: true });
      toast("On the channel. Press play in VLC.");
    } else if (btn.classList.contains("act-del")) {
      await api(`/api/streams/${encodeURIComponent(id)}`, { method: "DELETE" });
      state.items = state.items.filter((s) => s.id !== id);
      if (state.liveId === id) state.liveId = null;
      render();
      el.input.focus({ preventScroll: true });
    }
  } catch (err) {
    btn.disabled = false;
    row.classList.remove("is-pending");
    toast(err.message);
  }
});

/* ---------- Copy (works on plain-http LAN where Clipboard API is unavailable) ---------- */
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-copy-from]");
  if (b) copy($(b.dataset.copyFrom).textContent.trim(), "Channel link copied");
});

function legacyCopy(text) {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:0;left:0;opacity:0";
  document.body.append(ta);
  ta.select();
  ta.setSelectionRange(0, text.length);
  let ok = false;
  try { ok = document.execCommand("copy"); } catch {}
  ta.remove();
  return ok;
}

// Clipboard API first (needs a secure context and permission); fall back to
// execCommand, which is what works on a plain-http LAN address.
async function copy(text, done) {
  let ok = false;
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); ok = true; } catch {}
  }
  if (!ok) ok = legacyCopy(text);
  toast(ok ? done : "Couldn't copy. Long-press the link to copy it.");
}

let toastTimer;
function toast(text) {
  el.toast.textContent = text;
  el.toast.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.toast.classList.remove("show"), 2400);
}

/* ---------- Boot ---------- */
refresh();
setInterval(() => { if (!state.busy && document.visibilityState === "visible") refresh(); }, 30000);
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible" && !state.busy) refresh(); });
