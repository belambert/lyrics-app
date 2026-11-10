// Live lyrics view: polls the local server for playback position, interpolates
// between polls with the browser clock, and highlights the current line.

const $ = (id) => document.getElementById(id);
const scroller = $("scroller");
const linesEl = $("lines");

const POLL_MS = 500;          // how often we ask Spotify where it is
const JITTER_MS = 250;        // ignore corrections smaller than this (avoids flicker)
const MANUAL_SCROLL_MS = 4000; // pause auto-scroll after the user scrolls
const OFFSET_STEP_MS = 100;   // one tap of − / +, or one press of [ / ]
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

const S = {
  trackId: null,
  base: { pos: 0, at: 0, playing: false, duration: 0 }, // last trusted sample
  lines: [],        // [{t, text}]
  lineEls: [],
  synced: false,
  active: -2,
  offset: 0,
  renderKey: null,
  lyricsTimer: null,
  userScrollUntil: 0,
  needsRecenter: false,
  autoY: null,      // exact scroll position while auto-scrolling unsynced lyrics
  adoptScroll: false,  // the user scrolled; take their position as the new progress when we resume
  progressOffset: 0,   // how far (fraction of the lyrics) the user has moved us from the song's progress
  tickTimer: null, tickFrame: null,
  progressFor: null, progressAnim: null,  // the sample the progress bar is animating from
};

// ------------------------------------------------------------ timing

function position() {
  const b = S.base;
  const p = b.playing ? b.pos + (Date.now() - b.at) : b.pos;
  return Math.max(0, b.duration ? Math.min(p, b.duration) : p);
}

function findLine(p) {
  // index of the last line whose timestamp has passed (-1 = before first line)
  let lo = 0, hi = S.lines.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (S.lines[mid].t <= p) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}

// ------------------------------------------------------------ polling

const poll = { timer: null, busy: false };

async function pollNow() {
  poll.timer = null;
  poll.busy = true;
  try {
    let info = null;
    try { info = await (await fetch("/api/now")).json(); } catch {}
    if (info) {
      $("offline").hidden = true;
      handleNow(info);
    } else handleOffline();
  } finally {
    poll.busy = false;
    if (!document.hidden) poll.timer = setTimeout(pollNow, POLL_MS); // resumed on visibilitychange
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && !poll.timer && !poll.busy) pollNow();
});

function handleOffline() {
  // Keep the lyrics up, scrolling on the browser clock, until the song would have
  // ended (after that we can't know what's playing). A paused song never ends.
  const songOver = S.base.playing && S.base.duration && position() >= S.base.duration;
  if (S.trackId !== null && !songOver) {
    $("offline").hidden = false;
    return;
  }
  $("offline").hidden = true;
  idle("Can’t reach the lyrics server", "Is `uv run lyrics` still running?");
}

const NEXT_TITLES = {
  ready: "Next song’s lyrics are ready",
  failed: "Couldn’t prefetch the next song’s lyrics",
};

function setNextIndicator(status) {
  const el = $("next-ready");
  el.classList.toggle("ready", status === "ready");
  el.classList.toggle("failed", status === "failed");
  // keep the last tooltip while fading out, so it doesn't flash empty
  if (status in NEXT_TITLES) {
    el.title = NEXT_TITLES[status];
    el.setAttribute("aria-label", NEXT_TITLES[status]);
  }
}

function handleNow(info) {
  setNextIndicator(info.next_status);
  switch (info.state) {
    case "not_running": return idle("Spotify isn’t open", "Open Spotify and play a song.");
    case "stopped": return idle("Nothing playing", "Press play in Spotify.");
    case "error": return idle("Couldn’t read Spotify", info.error);
  }
  if (info.is_ad) return idle("Ad break", "Lyrics will be back after this.");

  const t = info.track;
  const playing = info.state === "playing";
  keepAwake(playing);
  const at = info.sampled_at + (Date.now() - info.server_time);  // server clock -> ours
  const sampleNow = playing ? info.position_ms + (Date.now() - at) : info.position_ms;
  const smooth = t.id === S.trackId && playing && S.base.playing &&
                 Math.abs(position() - sampleNow) < JITTER_MS;
  if (!smooth) S.base = { pos: info.position_ms, at, playing, duration: t.duration_ms };

  if (t.id !== S.trackId) newTrack(t);
  tick();
}

function idle(title, detail) {
  keepAwake(false);
  if (S.trackId !== null || !linesEl.childElementCount) {
    S.trackId = null;
    clearLyrics();
    $("title").textContent = "Lyrics";
    $("artist").textContent = "";
    $("art").hidden = true;
    $("lang").hidden = true;
    $("bg").style.backgroundImage = "";
  }
  tick();
  showMessage(title, detail);
}

function newTrack(t) {
  S.trackId = t.id;
  S.offset = store.get(`offset:${t.id}`, 0);
  syncOffsetUI();
  $("title").textContent = t.name;
  $("artist").textContent = `${t.artist} — ${t.album}`;
  document.title = `${t.name} · Lyrics`;
  if (t.artwork_url) {
    $("art").src = t.artwork_url; $("art").hidden = false;
    $("bg").style.backgroundImage = `url("${t.artwork_url}")`;
  } else {
    $("art").hidden = true; $("bg").style.backgroundImage = "";
  }
  $("lang").hidden = true;
  clearLyrics();
  showMessage("Finding lyrics…");
  loadLyrics(t.id);
}

async function loadLyrics(id) {
  clearTimeout(S.lyricsTimer);
  let entry = null;
  try {
    const r = await fetch(`/api/lyrics?id=${encodeURIComponent(id)}`);
    if (r.ok) entry = await r.json();
  } catch {}
  if (id !== S.trackId) return; // song changed while we were waiting
  if (entry) render(entry);
  if (!entry || !entry.done) S.lyricsTimer = setTimeout(() => loadLyrics(id), 1000);
}

// ------------------------------------------------------------ wake lock

// Keep a phone's screen on while a song plays. Browsers drop the lock whenever the page
// is hidden, so each poll asks again; that's a no-op while we still hold it.
const wake = { want: false, lock: null, pending: false };

async function keepAwake(on) {
  if (!navigator.wakeLock) return;  // older browsers, or plain http
  wake.want = on;
  if (!on) {
    wake.lock?.release();
    wake.lock = null;
    return;
  }
  if ((wake.lock && !wake.lock.released) || wake.pending || document.hidden) return;
  wake.pending = true;
  try {
    const lock = await navigator.wakeLock.request("screen");
    if (wake.want) wake.lock = lock;
    else lock.release();  // playback stopped while we waited
  } catch {
    // refused, e.g. in battery saver; the next poll tries again
  } finally {
    wake.pending = false;
  }
}

// ------------------------------------------------------------ rendering

function clearLyrics() {
  clearTimeout(S.lyricsTimer);
  linesEl.replaceChildren();
  S.lines = []; S.lineEls = []; S.synced = false; S.active = -2; S.renderKey = null;
  S.progressOffset = 0; S.adoptScroll = false;
  scroller.scrollTop = 0;
}

function showMessage(title, detail) {
  const m = $("message");
  m.replaceChildren();
  if (!title) return;
  m.append(title);
  if (detail) { const s = document.createElement("small"); s.textContent = detail; m.append(s); }
}

function render(entry) {
  const L = entry.lyrics, T = entry.translation;
  const key = `${L.status}|${T.status}|${L.steps?.length}`;
  if (key === S.renderKey) return;
  S.renderKey = key;
  $("status").hidden = true;
  $("autoscroll-toggle").hidden = true;

  if (L.status === "loading") return showMessage("Finding lyrics…", (L.steps || []).slice(-4).join("\n"));
  if (L.status === "not_found") {
    clearLyrics(); S.renderKey = key;
    return showMessage("No lyrics found for this song", "Try ↻ Refetch later, or use ✎ Paste lyrics to add your own.");
  }
  if (L.status === "error") { S.renderKey = key; return showMessage("Couldn’t load lyrics", L.error); }
  if (L.instrumental) return showMessage("♪ Instrumental ♪");
  showMessage("");

  // header pill, so it stays visible while the lyrics scroll
  $("status").hidden = !(T.status === "pending" || T.status === "loading");

  // language badge
  const lang = $("lang");
  if (T.status === "ready" && T.language_name) {
    lang.textContent = T.is_target_language ? T.language_name : `${T.language_name} → ${T.target_language || "English"}`;
    lang.title = T.model ? `Translated by ${T.model}` : "";
    lang.hidden = false;
  } else lang.hidden = true;

  S.lines = L.lines;
  S.synced = L.synced;
  $("autoscroll-toggle").hidden = L.synced;
  const showTrans = T.status === "ready" && !T.is_target_language;

  const frag = document.createDocumentFragment();
  const notice = noticeText(L, T);
  if (notice) { const n = document.createElement("div"); n.className = "notice"; n.textContent = notice; frag.append(n); }
  if (T.status === "error" && T.debug) frag.append(debugPanel(T));

  S.lineEls = L.lines.map((line, i) => {
    const el = document.createElement("div");
    el.className = "line" + (line.text.trim() ? "" : " gap");
    el.dataset.i = i;
    const orig = document.createElement("div");
    orig.className = "orig";
    orig.textContent = line.text.trim() || (L.synced ? "♪ ♪ ♪" : "");
    const roman = document.createElement("div");
    roman.className = "roman";
    const trans = document.createElement("div");
    trans.className = "trans";
    if (showTrans) {
      const tr = (T.translations[i] || "").trim();
      if (tr && tr.toLowerCase() !== line.text.trim().toLowerCase()) trans.textContent = tr;
      if (T.romanized) roman.textContent = (T.romanized[i] || "").trim();
    }
    el.append(orig, roman, trans);
    frag.append(el);
    return el;
  });
  if (showTrans && T.model) {
    const c = document.createElement("div");
    c.className = "credit";
    c.textContent = `Translated by ${T.model}`;
    frag.append(c);
  }

  linesEl.className = L.synced ? "synced" : "unsynced";
  linesEl.replaceChildren(frag);
  S.active = -2; // force highlight + scroll
  tick();
}

function noticeText(L, T) {
  const parts = [];
  if (!L.synced) parts.push("These lyrics aren’t time-synced, so there’s no live highlighting.");
  if (T.status === "disabled" || T.status === "error") parts.push(`Translation unavailable: ${T.error}`);
  return parts.join(" ");
}

function debugPanel(T) {
  const panel = document.createElement("details");
  panel.className = "debug";
  const summary = document.createElement("summary");
  summary.textContent = "Translation debugging details";
  const text = document.createElement("pre");
  text.textContent = debugText(T);
  panel.append(summary, text);

  if (navigator.clipboard) { // missing on plain http
    const copy = document.createElement("button");
    copy.textContent = "Copy";
    copy.addEventListener("click", async () => {
      await navigator.clipboard.writeText(text.textContent);
      copy.textContent = "Copied";
    });
    panel.append(copy);
  }
  panel.addEventListener("toggle", () => {
    if (panel.open) panel.scrollIntoView({ block: "center", behavior: "smooth" });
    else if (S.synced) scrollToActive(true);
    tick();
  });
  return panel;
}

function debugText(T) {
  const d = T.debug;
  const head = [
    `Error: ${T.error}`,
    `Failed at: ${new Date(d.failed_at).toLocaleString()}`,
    `Backend: ${d.backend}`,
    `Model: ${d.model}`,
    `Target language: ${d.target}`,
    `Lines sent: ${d.lines}`,
  ].join("\n");
  const tries = d.attempts.map((a, i) => [
    `Attempt ${i + 1}: ${a.problem}`,
    `Took ${a.seconds}s${a.finish_reason ? `, finish reason: ${a.finish_reason}` : ""}`,
    a.response ? `Response:\n${a.response}` : "No response text",
  ].join("\n"));
  return [head, ...tries].join("\n\n");
}

// an open panel shouldn't scroll away while it's being read
const readingDebug = () => linesEl.querySelector(".debug[open]") !== null;

function setActive(i) {
  S.active = i;
  S.lineEls.forEach((el, k) => {
    el.classList.toggle("past", k < i);
    el.classList.toggle("active", k === i);
  });
  if (Date.now() >= S.userScrollUntil) scrollToActive(true);
}

function scrollToActive(smooth) {
  if (readingDebug()) return;
  const el = S.lineEls[S.active];
  let top = 0;
  if (el) {
    const er = el.getBoundingClientRect(), sr = scroller.getBoundingClientRect();
    top = scroller.scrollTop + (er.top - sr.top) + er.height / 2 - sr.height * 0.4;
  }
  scroller.scrollTo({ top, behavior: smooth ? "smooth" : "auto" });
  S.needsRecenter = false;
}

// No timestamps to follow, so spread the scroll evenly over the song: how far through
// it we are is how far down the lyrics we show. Approximate (intros and outros skew it),
// but keeps the sung part near the same spot as in the synced view.
function followProgress() {
  const first = S.lineEls[0], last = S.lineEls[S.lineEls.length - 1];
  const sr = scroller.getBoundingClientRect();
  const center = (el) => {
    const r = el.getBoundingClientRect();
    return scroller.scrollTop + (r.top - sr.top) + r.height / 2;
  };
  const songProgress = Math.min(1, position() / S.base.duration);
  const a = center(first), b = center(last);
  if (S.autoY === null && S.adoptScroll && b > a) {
    // The user scrolled by hand: where they landed is now the progress through the lyrics.
    // Keep it as an offset from the song's progress, so scrolling continues at the same pace from there.
    const landed = (scroller.scrollTop + sr.height * 0.4 - a) / (b - a);
    S.progressOffset = landed - songProgress;
  }
  S.adoptScroll = false;
  const progress = Math.max(0, Math.min(1, songProgress + S.progressOffset));
  const target = Math.max(0, a + (b - a) * progress - sr.height * 0.4);
  // Track the position ourselves instead of reading scrollTop back: browsers snap it to
  // whole pixels, which swallows small steps and makes slow scrolling lurch.
  S.autoY ??= scroller.scrollTop;
  const gap = target - S.autoY;
  // Ease toward the target so resuming after a manual scroll glides; jump if it's far off.
  S.autoY += Math.abs(gap) > sr.height * 2 ? gap : gap * 0.1;
  scroller.scrollTop = S.autoY;
  return Math.abs(gap) > 0.5; // still easing toward the target
}

// Runs only when something can change: at the next line's timestamp, on every poll, and
// every frame only while unsynced lyrics are scrolling. A paused song costs nothing,
// which matters on phones.
function tick() {
  clearTimeout(S.tickTimer);
  cancelAnimationFrame(S.tickFrame);
  updateProgress();

  let wait = null, everyFrame = false;
  if (S.synced && S.lines.length) {
    const p = position() + S.offset, i = findLine(p);
    if (i !== S.active) setActive(i);
    else if (S.needsRecenter && Date.now() >= S.userScrollUntil) scrollToActive(true);
    if (S.base.playing && i + 1 < S.lines.length) wait = S.lines[i + 1].t - p;
  } else if (S.lines.length && S.base.duration && autoScroll.checked && Date.now() >= S.userScrollUntil && !readingDebug()) {
    everyFrame = followProgress() || S.base.playing;
  } else {
    S.autoY = null; // not driving the scroll now (manual scroll, toggled off); re-sync on resume
  }

  if (everyFrame) S.tickFrame = requestAnimationFrame(tick);
  else if (wait !== null) S.tickTimer = setTimeout(tick, Math.min(wait, 1000));
}

// The browser animates the bar between samples, so it costs no work per frame
function updateProgress() {
  const sample = S.trackId && S.base.duration ? S.base : null;
  if (S.progressFor === sample) return; // already animating from this sample
  S.progressFor = sample;
  S.progressAnim?.cancel();
  const fill = $("progress-fill"), d = S.base.duration;
  if (!sample) { fill.style.transform = "scaleX(0)"; return; }

  const p = position();
  fill.style.transform = `scaleX(${p / d})`;
  if (S.base.playing && p < d) {
    S.progressAnim = fill.animate(
      [{ transform: `scaleX(${p / d})` }, { transform: "scaleX(1)" }],
      { duration: d - p, easing: "linear", fill: "forwards" },
    );
  }
}

// ------------------------------------------------------------ controls

function syncOffsetUI() {
  $("offset").value = S.offset;
  const s = (S.offset / 1000).toFixed(1);
  $("offset-label").textContent = `${S.offset > 0 ? "+" : ""}${s}s`;
  $("offset").title = "Positive = highlight earlier, negative = later";
}

function setOffset(v) {
  S.offset = Math.max(-3000, Math.min(3000, Math.round(v)));
  if (S.trackId) store.set(`offset:${S.trackId}`, S.offset);
  syncOffsetUI();
  tick();
}

$("offset").addEventListener("input", (e) => setOffset(+e.target.value));
$("offset-down").addEventListener("click", () => setOffset(S.offset - OFFSET_STEP_MS));
$("offset-up").addEventListener("click", () => setOffset(S.offset + OFFSET_STEP_MS));
$("offset-label").addEventListener("click", (e) => {
  e.preventDefault();  // a click in the label would otherwise focus the slider
  setOffset(0);
});

document.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT" && e.target.type === "range") return;
  if (e.target.tagName === "TEXTAREA" || pasteDialog.open) return; // typing lyrics, not shortcuts
  if (e.key === "[") setOffset(S.offset - OFFSET_STEP_MS);
  if (e.key === "]") setOffset(S.offset + OFFSET_STEP_MS);
  if (e.key === "t") $("show-trans").click();
});

for (const [id, cls] of [["show-trans", "hide-trans"], ["show-roman", "hide-roman"]]) {
  const box = $(id);
  box.checked = store.get(id, true);
  document.body.classList.toggle(cls, !box.checked);
  box.addEventListener("change", () => {
    store.set(id, box.checked);
    document.body.classList.toggle(cls, !box.checked);
  });
}

const autoScroll = $("auto-scroll"); // only shown for lyrics without timestamps
autoScroll.checked = store.get("auto-scroll", true);
autoScroll.addEventListener("change", () => { store.set("auto-scroll", autoScroll.checked); tick(); });

$("refresh").addEventListener("click", async () => {
  if (!S.trackId) return;
  const id = S.trackId;
  await fetch(`/api/lyrics/refresh?id=${encodeURIComponent(id)}`, { method: "POST" });
  clearLyrics();
  showMessage("Finding lyrics…");
  loadLyrics(id);
});

// Paste your own lyrics for the current song
const pasteDialog = $("paste-dialog"), pasteText = $("paste-text"), pasteError = $("paste-error");

$("paste").addEventListener("click", () => {
  if (!S.trackId) return;
  pasteText.value = "";
  pasteError.hidden = true;
  pasteDialog.showModal();
  pasteText.focus();
});
$("paste-cancel").addEventListener("click", () => pasteDialog.close());

$("paste-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = S.trackId, save = $("paste-save");
  if (!id) return;
  save.disabled = true;
  try {
    const r = await fetch(`/api/lyrics/custom?id=${encodeURIComponent(id)}`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: pasteText.value }),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  } catch (err) {
    pasteError.textContent = `Couldn’t save: ${err.message}`;
    pasteError.hidden = false;
    save.disabled = false;
    return;
  }
  save.disabled = false;
  pasteDialog.close();
  if (id !== S.trackId) return; // song changed while saving
  clearLyrics();
  showMessage("Loading lyrics…");
  loadLyrics(id);
});

// Click a line to jump there in the song
linesEl.addEventListener("click", async (e) => {
  const el = e.target.closest(".line");
  if (!el || !S.synced) return;
  const target = Math.max(0, S.lines[+el.dataset.i].t - S.offset);
  S.base = { ...S.base, pos: target, at: Date.now() };
  S.userScrollUntil = 0;
  tick();
  try {
    await fetch("/api/seek", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ position_ms: target }),
    });
  } catch {}
});

// Pause auto-scroll while the user scrolls by hand
for (const ev of ["wheel", "touchmove"]) {
  scroller.addEventListener(ev, () => {
    S.userScrollUntil = Date.now() + MANUAL_SCROLL_MS;
    S.needsRecenter = true;
    S.adoptScroll = true;
  }, { passive: true });
}
window.addEventListener("resize", () => { if (S.active >= 0) scrollToActive(false); });

pollNow();
