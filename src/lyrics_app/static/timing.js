// Playback clock: extrapolate from the last sample, and find the line it's on.

import { S } from "./state.js";

export function position(b = S.base, now = Date.now()) {
  const p = b.playing ? b.pos + (now - b.at) : b.pos;
  return Math.max(0, b.duration ? Math.min(p, b.duration) : p);
}

// index of the last line whose timestamp has passed (-1 = before first line)
export function findLine(p, lines = S.lines) {
  let lo = 0, hi = lines.length - 1, ans = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (lines[mid].t <= p) { ans = mid; lo = mid + 1; } else hi = mid - 1;
  }
  return ans;
}
