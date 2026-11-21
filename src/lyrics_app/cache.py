"""Each track's lyrics and translation, kept in memory and mirrored to JSON files."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import OrderedDict
from collections.abc import Callable, KeysView
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .models import TrackLyrics

# the routes' responses are checked against these types, so a file saved by an older
# version (e.g. a source that no longer exists) must not get back into memory
_schema = TypeAdapter(TrackLyrics)


class LyricsCache:
    """Entries by track ID; the only code that touches disk."""

    def __init__(self, dir: Path) -> None:
        self.dir = dir
        self._entries: OrderedDict[str, TrackLyrics] = OrderedDict()  # least recently used first

    def get(self, track_id: str) -> TrackLyrics | None:
        """The entry in memory, if any; marks it recently used."""
        if (tl := self._entries.get(track_id)) is not None:
            self._entries.move_to_end(track_id)
        return tl

    def __getitem__(self, track_id: str) -> TrackLyrics:
        return self._entries[track_id]

    def load(self, track_id: str) -> TrackLyrics | None:
        """Read a saved entry from disk into memory; None if there isn't one or it's unusable."""
        path = self._path(track_id)
        if not path.exists():
            return None
        try:
            tl = _schema.validate_json(path.read_bytes())
        except ValidationError:
            # corrupt (a partial write) or from an older format; the track is looked up again
            path.unlink(missing_ok=True)
            return None
        self._entries[track_id] = tl
        return tl

    def put(self, track_id: str, tl: TrackLyrics) -> None:
        self._entries[track_id] = tl
        self._entries.move_to_end(track_id)

    def ids(self) -> KeysView[str]:
        return self._entries.keys()

    def trim(self, size: int, keep: Callable[[str], bool]) -> None:
        """Drop the least recently used entries beyond size, except those keep() holds on to."""
        # saved entries reload from disk; unsaved ones are looked up again
        extra = len(self._entries) - size
        for tid in [t for t in self._entries if not keep(t)][: max(extra, 0)]:
            del self._entries[tid]

    def save(self, track_id: str) -> None:
        """Write the entry to disk, once its lyrics are ready."""
        tl = self._entries[track_id]
        # "not found" and errors aren't saved, so they get retried next launch
        if tl["lyrics"]["status"] == "ready":
            _write_atomic(self._path(track_id), json.dumps(tl, ensure_ascii=False, indent=1))

    def forget(self, track_id: str) -> None:
        self._entries.pop(track_id, None)
        self._path(track_id).unlink(missing_ok=True)

    def _path(self, track_id: str) -> Path:
        return self.dir / (re.sub(r"[^A-Za-z0-9_.-]", "_", track_id) + ".json")


def _write_atomic(path: Path, text: str) -> None:
    """Write via a temp file in the same folder, so a crash never leaves a partial file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
