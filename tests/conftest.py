import os
import tempfile

# server.py reads these at import time; set them first so a local .env can't leak in
os.environ.update(
    LYRICS_MOCK="1",
    CACHE_DIR=tempfile.mkdtemp(),
    PASSWORD="",
    PUBLIC_URL="",
    PLAYER="auto",
)
