import tempfile
from pathlib import Path

from lyrics_app import server
from lyrics_app.config import Settings

server.configure(Settings(mock=True, cache_dir=Path(tempfile.mkdtemp())))
