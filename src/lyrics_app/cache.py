"""Each track's lyrics and translation, kept in memory and mirrored to JSON files."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import TrackLyrics


class LyricsCache:
    """Entries by track ID; the only code that touches disk."""

    def __init__(self, dir: Path) -> None:
        self.dir = dir
        self._entries: dict[str, TrackLyrics] = {}

    def get(self, track_id: str) -> TrackLyrics | None:
        """The entry in memory, if any."""
        return self._entries.get(track_id)

    def __getitem__(self, track_id: str) -> TrackLyrics:
        return self._entries[track_id]

    def load(self, track_id: str) -> TrackLyrics | None:
        """Read a saved entry from disk into memory; None if there isn't one."""
        path = self._path(track_id)
        if not path.exists():
            return None
        self._entries[track_id] = tl = json.loads(path.read_text())
        return tl

    def put(self, track_id: str, tl: TrackLyrics) -> None:
        self._entries[track_id] = tl

    def save(self, track_id: str) -> None:
        """Write the entry to disk, once its lyrics are ready."""
        tl = self._entries[track_id]
        # "not found" and errors aren't saved, so they get retried next launch
        if tl["lyrics"]["status"] == "ready":
            self._path(track_id).write_text(json.dumps(tl, ensure_ascii=False, indent=1))

    def forget(self, track_id: str) -> None:
        self._entries.pop(track_id, None)
        self._path(track_id).unlink(missing_ok=True)

    def _path(self, track_id: str) -> Path:
        return self.dir / (re.sub(r"[^A-Za-z0-9_.-]", "_", track_id) + ".json")
