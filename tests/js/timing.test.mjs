// Run with: node --test tests/js (tests/test_frontend.py does this under pytest)

import assert from "node:assert/strict";
import { test } from "node:test";

import { findLine, position } from "../../src/lyrics_app/static/timing.js";

test("position extrapolates while playing", () => {
  assert.equal(position({ pos: 1000, at: 5000, playing: true, duration: 60000 }, 5500), 1500);
});

test("position holds while paused", () => {
  assert.equal(position({ pos: 1000, at: 5000, playing: false, duration: 60000 }, 9000), 1000);
});

test("position stays within the song", () => {
  assert.equal(position({ pos: 59000, at: 0, playing: true, duration: 60000 }, 5000), 60000);
  assert.equal(position({ pos: -50, at: 0, playing: false, duration: 60000 }, 0), 0);
  assert.equal(position({ pos: 59000, at: 0, playing: true, duration: 0 }, 5000), 64000); // unknown length
});

test("findLine finds the last line started", () => {
  const lines = [{ t: 0 }, { t: 1000 }, { t: 2000 }, { t: 3000 }];
  assert.equal(findLine(-1, lines), -1);
  assert.equal(findLine(0, lines), 0);
  assert.equal(findLine(1999, lines), 1);
  assert.equal(findLine(2000, lines), 2);
  assert.equal(findLine(99999, lines), 3);
  assert.equal(findLine(500, []), -1);
});
