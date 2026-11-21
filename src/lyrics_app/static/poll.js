// Talking to the server: the playback poll, track changes and the lyrics lookup.

import { $, JITTER_MS, POLL_MS, S, store } from "./state.js";
import { position } from "./timing.js";
import { clearLyrics, linesEl, render, showMessage, syncOffsetUI, tick } from "./render.js";
import { keepAwake } from "./wake.js";

const poll = { timer: null, busy: false };

export async function pollNow() {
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
  stopLyrics();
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

// The server pushes the entry each time it changes and ends the stream once it's done
export function loadLyrics(id) {
  stopLyrics();
  const es = S.lyricsStream = new EventSource(`/api/lyrics/events?id=${encodeURIComponent(id)}`);
  es.onmessage = (e) => {
    if (id !== S.trackId) return stopLyrics(); // song changed
    const entry = JSON.parse(e.data);
    if (entry.done) es.close(); // before the server hangs up, which would make it reconnect
    render(entry);
  };
  // dropped or refused (404, timed out, a proxy that buffers streams): fetch once,
  // so the page still updates every second even if streams never work, then try again
  es.onerror = () => {
    es.close();
    S.lyricsTimer = setTimeout(() => fetchLyrics(id), 1000);
  };
}

function stopLyrics() {
  clearTimeout(S.lyricsTimer);
  S.lyricsStream?.close();
  S.lyricsStream = null;
}

async function fetchLyrics(id) {
  let entry = null;
  try {
    const r = await fetch(`/api/lyrics?id=${encodeURIComponent(id)}`);
    if (r.ok) entry = await r.json();
  } catch {}
  if (id !== S.trackId) return; // song changed while we were waiting
  if (entry) render(entry);
  if (!entry?.done) loadLyrics(id);
}
