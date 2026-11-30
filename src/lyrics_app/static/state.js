// Shared state and settings; touches no DOM on import, so node can load it in tests.

export const $ = (id) => document.getElementById(id);

export const POLL_MS = 500;          // how often we ask Spotify where it is
export const JITTER_MS = 250;        // ignore corrections smaller than this (avoids flicker)
export const MANUAL_SCROLL_MS = 4000; // pause auto-scroll after the user scrolls
export const OFFSET_STEP_MS = 100;   // one tap of − / +, or one press of [ / ]

export const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

export const S = {
  debug: false,     // DEBUG=1 on the server: show the lookup panel and translation debugging
  canFlag: false,   // the server can email ⚑ Flag reports
  trackId: null,
  base: { pos: 0, at: 0, playing: false, duration: 0 }, // last trusted sample
  lines: [],        // [{t, text}]
  lineEls: [],
  synced: false,
  active: -2,
  offset: 0,
  renderKey: null,
  lookupKey: null,  // what the lookup panel last drew
  lyricsStream: null, // EventSource for the current track's lyrics status
  lyricsTimer: null,  // fallback fetch after the stream fails
  userScrollUntil: 0,
  needsRecenter: false,
  autoY: null,      // exact scroll position while auto-scrolling unsynced lyrics
  adoptScroll: false,  // the user scrolled; take their position as the new progress when we resume
  progressOffset: 0,   // how far (fraction of the lyrics) the user has moved us from the song's progress
  tickTimer: null, tickFrame: null,
  progressFor: null, progressAnim: null,  // the sample the progress bar is animating from
};
