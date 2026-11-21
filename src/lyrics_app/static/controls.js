// User input: timing offset, toggles, refetch, paste, seeking by click and manual scroll.

import { $, MANUAL_SCROLL_MS, OFFSET_STEP_MS, S, store } from "./state.js";
import { autoScroll, clearLyrics, linesEl, scrollToActive, scroller, showMessage, syncOffsetUI, tick } from "./render.js";
import { loadLyrics } from "./poll.js";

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

// Paste your own lyrics for the current song
const pasteDialog = $("paste-dialog"), pasteText = $("paste-text"), pasteError = $("paste-error");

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
