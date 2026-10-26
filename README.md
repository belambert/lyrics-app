# Lyrics

Shows live, time-synced lyrics for whatever's playing in the Spotify desktop app on your Mac, with an English translation under each line.

- **Now playing:** the Spotify desktop app, read through AppleScript. No Spotify API keys or login.
- **Lyrics:** [LRCLIB](https://lrclib.net), free with no key. If LRCLIB doesn't have a song (or is down), it falls back to plain, non-synced lyrics from [lyrics.ovh](https://lyrics.ovh).
- **Translation:** Claude, one call per song. Results are cached in `cache/`, so replays are free.

## Setup

```bash
cd ~/workspace/lyrics-app
cp .env.example .env
uv sync
```

Translations need access to Claude, in one of two ways:

- **Your Claude Code login (no API key):** if [Claude Code](https://code.claude.com) is installed and you're logged in (run `claude` once), leave `ANTHROPIC_API_KEY` out of `.env`. The app runs `claude -p` behind the scenes, so it counts against your Claude plan's usage.
- **An API key:** put `ANTHROPIC_API_KEY` in `.env`. This is faster per song and billed to your API account.

With the default `TRANSLATE_BACKEND=auto`, the app uses the API key if one is set and falls back to Claude Code otherwise. The terminal prints which one it picked when the app starts.

### Prefetching the next song (optional)

Spotify's AppleScript interface can't see your queue, so loading the next song's lyrics and translation in advance uses the Spotify Web API. It takes a one-time setup:

1. At the [Spotify developer dashboard](https://developer.spotify.com/dashboard), create an app. Add `http://127.0.0.1:5972/spotify/callback` as a redirect URI (change the port if you set `PORT`) and tick **Web API**.
2. Put the app's client ID in `.env` as `SPOTIFY_CLIENT_ID`. There's no client secret to manage.
3. Run `uv run lyrics`, then open `http://127.0.0.1:5972/spotify/login` once and approve. The login is saved in `cache/`.

Every 10 seconds the app checks the first track in your queue and starts fetching its lyrics and translation, so they're ready when the song starts. This only happens while the lyrics page is open, so songs you play without watching don't use up translations.

## Run

```bash
uv run lyrics                 # opens http://localhost:5972
# or: uv run python -m lyrics_app
```

The first time you run it, macOS will ask whether your terminal can control Spotify. Click **Allow**. If you missed the prompt, turn it on under System Settings → Privacy & Security → Automation.

To work on the UI without Spotify, use mock mode:

```bash
LYRICS_MOCK=1 uv run lyrics
```

## Using it

- **Click a line** to jump to that point in the song.
- **Timing slider**, or the `[` and `]` keys: fix lyrics that run early or late. Positive values move the highlight earlier. The setting is saved per song. Double-click the value to reset it.
- **`t`** toggles the translation. Romanization appears automatically for non-Latin scripts such as Japanese, Korean and Cyrillic.
- **↻ Refetch** clears the cached result for the song and looks it up again, for when the lyrics are wrong.
- **✎ Paste lyrics** replaces the lyrics for the current song with text you paste, for songs no database has or when the match is wrong. Plain text works, and so does LRC with `[01:23.45]` timestamps, which gives live highlighting. Pasted lyrics are translated and cached like any others. ↻ Refetch discards them and looks the song up online again.
- If you scroll by hand, auto-scroll pauses for 4 seconds.

## How it works

```
Spotify app --AppleScript--> server.py --LRCLIB--> synced lyrics (LRC)
                                 |------Claude----> translations (cached)
browser <--- polls /api/now every 500ms, counts time between polls,
             highlights the line whose timestamp has passed
```

All code lives in the `src/lyrics_app/` package:

| File | What it does |
|---|---|
| `player.py` | AppleScript calls for now playing and seek, plus the mock player |
| `lyrics.py` | LRCLIB lookup (exact match, then fuzzy search), lyrics.ovh fallback, and the LRC parser |
| `translate.py` | Translates the whole song in one Claude call, keeping lines 1:1 |
| `spotify_queue.py` | Optional Spotify Web API login that finds the next queued track for prefetching |
| `server.py` | FastAPI app, background jobs and the JSON cache; `main()` is the `lyrics` command |
| `static/` | The UI: plain HTML, CSS and JS, no build step |

`.env` and `cache/` stay at the project root.

## Settings (`.env`)

| Variable | Default | |
|---|---|---|
| `TRANSLATE_BACKEND` | `auto` | `auto`, `api` (API key) or `claude-cli` (your Claude Code login) |
| `ANTHROPIC_API_KEY` | none | Used by the `api` backend. Lyrics work without any translation backend. |
| `TRANSLATE_MODEL` | `claude-haiku-5-5` | Model for the `api` backend |
| `CLAUDE_CLI_MODEL` | `haiku` | Model alias or ID for the `claude-cli` backend |
| `CLAUDE_BIN` | `claude` | Path to Claude Code, if it isn't on your PATH |
| `TARGET_LANGUAGE` | `English` | Any language works |
| `SPOTIFY_CLIENT_ID` | none | Turns on prefetching of the next queued song (see above) |
| `PORT` | `5972` | "LYRC" on a phone keypad |
| `NO_BROWSER` | unset | Set to `1` to skip opening the browser on start |
| `CACHE_DIR` | `./cache` | Where saved lyrics and translations go |

Lyrics are copyrighted, so keep this for personal use.
