// User input: timing offset, toggles, refetch, flag, seeking by click and manual scroll.

import { $, MANUAL_SCROLL_MS, OFFSET_STEP_MS, S, store } from "./state.js";
import { autoScroll, clearLyrics, linesEl, scrollToActive, scroller, showMessage, syncOffsetUI, tick } from "./render.js";
import { loadLyrics } from "./poll.js";
import { position } from "./timing.js";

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

// The server emails whoever runs it what's needed to debug this song; the button just confirms
const flagBtn = $("flag");
const flagIdle = { html: flagBtn.innerHTML, title: flagBtn.title };
flagBtn.addEventListener("click", async () => {
  if (!S.trackId || flagBtn.disabled) return;
  flagBtn.disabled = true;
  let error = "";
  try {
    const r = await fetch("/api/flag", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: S.trackId, position_ms: Math.round(position()), offset_ms: S.offset, line: S.active,
        translation: $("show-trans").checked, romanization: $("show-roman").checked,
      }),
    });
    if (!r.ok) error = (await r.json()).detail;
  } catch (e) { error = String(e); }

  flagBtn.innerHTML = error ? '✗<span class="lbl"> Not sent</span>' : '✓<span class="lbl"> Flagged</span>';
  flagBtn.title = error ? `Couldn’t flag this song: ${error}` : "Sent";
  setTimeout(() => { flagBtn.innerHTML = flagIdle.html; flagBtn.title = flagIdle.title; flagBtn.disabled = false; }, 3000);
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
