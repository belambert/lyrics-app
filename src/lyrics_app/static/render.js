// Drawing the lyrics, highlighting the current line, scrolling and the progress bar.

import { $, S, store } from "./state.js";
import { findLine, position } from "./timing.js";

export const scroller = $("scroller");
export const linesEl = $("lines");
export const autoScroll = $("auto-scroll"); // only shown for lyrics without timestamps
const lookup = $("lookup");

lookup.open = store.get("lookup-open", true);
lookup.addEventListener("toggle", () => store.set("lookup-open", lookup.open));

export function clearLyrics() {
  linesEl.replaceChildren();
  S.lines = []; S.lineEls = []; S.synced = false; S.active = -2; S.renderKey = null;
  S.progressOffset = 0; S.adoptScroll = false;
  scroller.scrollTop = 0;
  lookup.hidden = true; S.lookupKey = null;
}

export function showMessage(title, detail) {
  const m = $("message");
  m.replaceChildren();
  if (!title) return;
  m.append(title);
  if (detail) { const s = document.createElement("small"); s.textContent = detail; m.append(s); }
}

export function syncOffsetUI() {
  $("offset").value = S.offset;
  const s = (S.offset / 1000).toFixed(1);
  $("offset-label").textContent = `${S.offset > 0 ? "+" : ""}${s}s`;
  $("offset").title = "Positive = highlight earlier, negative = later";
}

export function render(entry) {
  renderLyrics(entry);
  renderLookup(entry.lyrics);
}

function renderLyrics(entry) {
  const L = entry.lyrics, T = entry.translation;
  const key = `${L.status}|${T.status}`;
  if (key === S.renderKey) return;
  S.renderKey = key;
  $("status").hidden = true;
  $("autoscroll-toggle").hidden = true;

  if (L.status === "loading") return showMessage("Finding lyrics…");
  if (L.status === "not_found") {
    clearLyrics(); S.renderKey = key;
    return showMessage("No lyrics found for this song", "Try ↻ Refetch later.");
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
  if (S.debug && T.status === "error" && T.debug) frag.append(debugPanel(T));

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

// What the lookup tried, with which terms, and how each went; stays up while the song plays
function renderLookup(L) {
  if (!S.debug) return; // stays hidden, as index.html starts it
  const steps = L.steps || []; // none for songs cached before steps were kept
  const key = L.status + JSON.stringify(steps);
  if (key === S.lookupKey) return;
  S.lookupKey = key;
  lookup.hidden = !steps.length;

  const found = steps.find((s) => s.outcome === "found");
  lookup.querySelector("summary").textContent = {
    loading: "Finding lyrics…",
    ready: found ? `Lyrics from ${found.source}: ${found.method}` : "Lyrics found",
    not_found: `No lyrics found after ${steps.length} tries`,
    error: "Lyrics lookup failed",
  }[L.status];

  lookup.querySelector("ol").replaceChildren(...steps.map((s) => {
    const li = document.createElement("li");
    li.className = s.outcome;
    li.append(
      s.outcome === "trying" ? el("span", "spinner") : el("span", "mark", { found: "✓", missed: "✗", failed: "!" }[s.outcome]),
      el("span", "t", `${s.t.toFixed(1)}s`),
      el("span", "how", `${s.source} · ${s.method}${s.detail ? ` — ${s.detail}` : ""}`),
      el("span", "query", s.query),
    );
    if (s.results?.length) li.append(resultsList(s.results));
    return li;
  }));
}

// A query's LRCLIB results, ranked the way the server picks: match, then timings, then length
function resultsList(results) {
  const rank = (r) => [!r.match, !(r.synced || r.instrumental), Math.abs(r.diff)];
  const byRank = (a, b) => rank(a).reduce((d, v, i) => d || v - rank(b)[i], 0);
  const count = (f) => results.filter(f).length;
  const closest = Math.min(...results.map((r) => Math.abs(r.diff)));

  const box = el("details", "results");
  box.append(el("summary", "", [
    `${results.length} result${results.length === 1 ? "" : "s"}`,
    `${count((r) => r.synced)} synced`,
    `${count((r) => r.match)} match`,
    `closest Δ ${closest.toFixed(3)}s`,
  ].join(" · ")));

  const table = el("table");
  table.append(...[...results].sort(byRank).map((r) => {
    const tr = el("tr", r.chosen ? "chosen" : "");
    tr.append(
      el("td", "pick", r.chosen ? "▶" : ""),
      el("td", "song", `${r.title} — ${r.artist}`),
      el("td", "kind", r.instrumental ? "instrumental" : r.synced ? "synced" : r.plain ? "plain" : "none"),
      el("td", r.match ? "match yes" : "match", r.match ? "match" : "no match"),
      el("td", "diff", signed(r.diff)),
    );
    tr.title = `LRCLIB #${r.id}${r.album ? ` · ${r.album}` : ""}`;
    return tr;
  }));
  box.append(table);
  return box;
}

function el(tag, cls = "", text = "") {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.textContent = text;
  return e;
}

const signed = (s) => `${s > 0 ? "+" : s < 0 ? "−" : "±"}${Math.abs(s).toFixed(3)}s`;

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

export function scrollToActive(smooth) {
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
export function tick() {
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
