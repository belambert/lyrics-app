// Live lyrics view: polls the local server for playback position, interpolates
// between polls with the browser clock, and highlights the current line.
//
// Modules: state.js (shared state), timing.js (clock), poll.js (server), render.js
// (drawing and scrolling), controls.js (user input), wake.js (screen wake lock).

import "./controls.js";
import { pollNow } from "./poll.js";

pollNow();
