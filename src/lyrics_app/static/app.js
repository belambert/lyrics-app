// Live lyrics view: polls the local server for playback position, interpolates
// between polls with the browser clock, and highlights the current line. Lyrics
// and translation status arrive as server-sent events.
//
// Modules: state.js (shared state), timing.js (clock), poll.js (server), render.js
// (drawing and scrolling), controls.js (user input), wake.js (screen wake lock).

import "./controls.js";
import { pollNow } from "./poll.js";
import { S } from "./state.js";

// before the first poll, so the first render already knows what to show
try { ({ debug: S.debug, can_flag: S.canFlag } = await (await fetch("/api/config")).json()); } catch {}
pollNow();
