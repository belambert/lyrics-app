"""Flagging a song: a pre-filled email with what's needed to see why its lyrics are off."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from .models import Candidate, Lyrics, Step, TrackLyrics, Translation

TOP_RESULTS = 3  # per lookup step; mail apps cut off long mailto links


@dataclass(frozen=True)
class PageState:
    """What the page was showing when the song was flagged."""

    position_ms: int
    offset_ms: int
    line: int  # index of the highlighted line; -1 for none
    translation: bool
    romanization: bool
    user_agent: str


def mailto(to: str, tl: TrackLyrics, page: PageState, sent_from: str) -> str:
    t = tl["track"]
    subject = f"Lyrics flag: {t['name']} — {t['artist']}"
    return f"mailto:{quote(to, safe='@')}?subject={quote(subject)}&body={quote(report(tl, page, sent_from))}"


def report(tl: TrackLyrics, page: PageState, sent_from: str) -> str:
    """The email body: room for a note, then the debugging details as plain text."""
    t, lyr, tr = tl["track"], tl["lyrics"], tl["translation"]
    lines = lyr.get("lines", [])
    out = [
        "What's wrong:",
        "",
        "",
        "--- debugging info ---",
        f"Track: {t['name']} — {t['artist']} ({t['album']}), {_clock(t['duration_ms'])}",
        f"Spotify: {t['id']}",
        f"Lyrics: {_lyrics(lyr)}",
    ]
    if source_id := lyr.get("source_id"):
        out.append(f"LRCLIB: https://lrclib.net/tracks/{source_id}")
    out.append(
        f"Playing at: {_clock(page.position_ms)}, timing offset {_signed(page.offset_ms / 1000)}"
    )
    if 0 <= page.line < len(lines):
        line = lines[page.line]
        stamp = f" at {_clock(line['t'])}" if line["t"] is not None else ""
        out.append(f"Highlighted: line {page.line + 1} of {len(lines)}{stamp}: {line['text']}")
    out += [
        f"Translation: {_translation(tr)}",
        f"Shown: translation {_on(page.translation)}, romanization {_on(page.romanization)}",
        f"Browser: {page.user_agent}",
        f"Server: {sent_from}",
    ]
    if steps := lyr.get("steps"):
        out += ["", "Lookup:", *(l for s in steps for l in _step(s))]
    return "\n".join(out)


def _step(s: Step) -> list[str]:
    mark = {"found": "✓", "missed": "✗", "failed": "!"}.get(s["outcome"], "…")
    head = f"{mark} {s['source']} · {s['method']}" + (
        f" — {s['detail']}" if s.get("detail") else ""
    )
    lines = [head, f"    {s['query']}"]
    if rs := s.get("results"):
        synced, match = sum(r["synced"] for r in rs), sum(r["match"] for r in rs)
        plural = "" if len(rs) == 1 else "s"
        lines.append(f"    {len(rs)} result{plural}, {synced} synced, {match} match")
        lines += [f"    {_candidate(r)}" for r in sorted(rs, key=_rank)[:TOP_RESULTS]]
    return lines


def _candidate(r: Candidate) -> str:
    kind = "instrumental" if r["instrumental"] else "synced" if r["synced"] else "plain"
    match = "match" if r["match"] else "no match"
    pick = "  ← picked" if r["chosen"] else ""
    return (
        f"#{r['id']} {r['title']} — {r['artist']} · {kind} · {match} · {_signed(r['diff'])}{pick}"
    )


def _rank(r: Candidate) -> tuple:
    return (not r["match"], not (r["synced"] or r["instrumental"]), abs(r["diff"]))


def _lyrics(lyr: Lyrics) -> str:
    if lyr["status"] != "ready":
        return lyr["status"] + (f" ({lyr['error']})" if lyr.get("error") else "")
    if lyr.get("instrumental"):
        return "instrumental"
    return f"{'synced' if lyr.get('synced') else 'plain'}, {len(lyr.get('lines', []))} lines"


def _translation(tr: Translation) -> str:
    if tr["status"] == "ready":
        lang = tr.get("language_name") or tr.get("language_code") or "unknown language"
        target = f" → {t}" if (t := tr.get("target_language")) else ""
        return f"ready, {lang}{target}, by {tr.get('model', '?')}"
    return tr["status"] + (f" ({tr['error']})" if tr.get("error") else "")


def _clock(ms: int) -> str:
    return f"{ms // 60000}:{ms % 60000 / 1000:06.3f}"


def _signed(s: float) -> str:
    return f"{'+' if s > 0 else '−' if s < 0 else '±'}{abs(s):.3f}s"


def _on(shown: bool) -> str:
    return "on" if shown else "off"
