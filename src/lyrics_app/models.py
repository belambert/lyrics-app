"""The shapes of the app's data: what the API returns and what's saved to cache/*.json.

These are TypedDicts, so at runtime they're plain dicts that go straight to and from JSON.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

LyricsStatus = Literal["loading", "ready", "not_found", "error"]
TranslationStatus = Literal["pending", "loading", "ready", "skipped", "disabled", "error"]
PlaybackState = Literal["playing", "paused", "stopped", "error"]


class Track(TypedDict):
    id: str  # "spotify:track:…", or "mock:track:…" in mock mode
    name: str
    artist: str
    album: str
    duration_ms: int
    artwork_url: str | None
    linked_id: NotRequired[str]  # the release that was asked for, when Spotify played another


class NowPlaying(TypedDict):
    state: PlaybackState
    is_ad: NotRequired[bool]
    track: NotRequired[Track | None]
    position_ms: NotRequired[int]
    sampled_at: NotRequired[float]  # ms, server clock
    error: NotRequired[str]


class Line(TypedDict):
    t: int | None  # ms; None for plain (unsynced) lyrics
    text: str


class Step(TypedDict):
    """One attempt in a lyrics lookup, as the page lists it."""

    t: float  # seconds into the lookup
    source: str  # "GitHub" or "LRCLIB"
    method: str
    query: str  # the search terms or id sent
    outcome: Literal["trying", "found", "missed", "failed"]
    detail: NotRequired[str]
    results: NotRequired[list[Candidate]]  # LRCLIB queries only, once they've answered


class Candidate(TypedDict):
    """One LRCLIB result, as the lookup panel lists it."""

    id: int | None
    title: str
    artist: str
    album: str
    diff: float  # seconds longer (+) or shorter (-) than the Spotify track
    synced: bool
    plain: bool
    instrumental: bool
    match: bool  # title and artist match the Spotify track
    chosen: bool


class LyricsResult(TypedDict):
    """A successful lookup, as `lyrics.py` returns it; the pipeline adds the status."""

    synced: bool
    instrumental: bool
    lines: list[Line]
    source: NotRequired[Literal["github"]]  # unset for LRCLIB
    source_id: NotRequired[int | None]  # LRCLIB id


class Lyrics(TypedDict):
    """A track's lyrics stage: a LyricsResult plus a status; only "ready" has its fields."""

    status: LyricsStatus
    synced: NotRequired[bool]
    instrumental: NotRequired[bool]
    lines: NotRequired[list[Line]]
    source: NotRequired[Literal["github"]]
    source_id: NotRequired[int | None]
    steps: NotRequired[list[Step]]  # how the lookup went; kept after it ends
    error: NotRequired[str]


class TranslationResult(TypedDict):
    """A finished translation, as `translate.py` returns it; lists align with the lines."""

    language_code: str | None
    language_name: str | None
    is_target_language: bool
    target_language: NotRequired[str]
    translations: list[str]
    romanized: list[str] | None
    model: str


class Translation(TypedDict):
    """A TranslationResult plus a status; only "ready" has the result fields."""

    status: TranslationStatus
    language_code: NotRequired[str | None]
    language_name: NotRequired[str | None]
    is_target_language: NotRequired[bool]
    target_language: NotRequired[str]
    translations: NotRequired[list[str]]
    romanized: NotRequired[list[str] | None]
    model: NotRequired[str]
    error: NotRequired[str]
    debug: NotRequired[dict[str, object]]  # what the debugging panel shows after an error


class TrackLyrics(TypedDict):
    """Everything known about one track; also exactly what's saved to its cache file."""

    track: Track
    lyrics: Lyrics
    translation: Translation


class TrackLyricsView(TrackLyrics):
    """A TrackLyrics as /api/lyrics returns it."""

    done: bool  # nothing left to wait for, so the page can stop watching
