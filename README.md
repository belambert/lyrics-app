# Lyrics

Shows live, time-synced lyrics for whatever's playing on Spotify, with an English translation under each line.

- **Now playing:** the Spotify desktop app on your Mac, read through AppleScript with no login. If you log in to the Spotify Web API (optional, see below), it follows any of your devices instead.
- **Lyrics:** first [lrc-lyrics](https://github.com/belambert/lrc-lyrics), a repo of timings made for songs that LRCLIB doesn't have synced yet, then [LRCLIB](https://lrclib.net), free with no key. If LRCLIB doesn't have a song (or is down), it falls back to plain, non-synced lyrics from [lyrics.ovh](https://lyrics.ovh). A song with only plain lyrics, or none, checks lrc-lyrics again when you open it (at most every 10 minutes), so a newly added file shows up without ↻ Refetch.
- **Translation:** one model call per song, through OpenRouter (an open-weight model by default) or your Claude Code login. Results are cached in `cache/`, so replays are free.

## Setup

```bash
cd ~/workspace/lyrics-app
cp .env.example .env
uv sync
```

Translations need access to a model, in one of two ways:

- **OpenRouter:** put `OPENROUTER_API_KEY` in `.env`. It defaults to the open-weight `z-ai/glm-5.3`; set `OPENROUTER_MODEL` to any model ID on [OpenRouter](https://openrouter.ai/models).
- **Your Claude Code login (no API key):** if [Claude Code](https://code.claude.com) is installed and you're logged in (run `claude` once), leave `OPENROUTER_API_KEY` out of `.env`. The app runs `claude -p` behind the scenes, so it counts against your Claude plan's usage.

With the default `TRANSLATE_BACKEND=auto`, the app uses the first of these that's set up, in that order. The terminal prints which one it picked when the app starts.

### Spotify login (optional)

Logging in to the Spotify Web API does two things the AppleScript connection can't:

- **Any device:** lyrics follow whatever's playing on your account, whether it's on your phone, a speaker or the desktop app.
- **Prefetching:** the next song in your queue gets its lyrics and translation loaded early.

It takes a one-time setup:

1. At the [Spotify developer dashboard](https://developer.spotify.com/dashboard), create an app. Add `http://127.0.0.1:5972/spotify/callback` as a redirect URI (change the port if you set `PORT`) and tick **Web API**.
2. Put the app's client ID in `.env` as `SPOTIFY_CLIENT_ID`. There's no client secret to manage.
3. Run `uv run lyrics`, then open `http://127.0.0.1:5972/spotify/login` once and approve. The login is saved in `cache/`.

Every 10 seconds the app checks the first track in your queue and starts fetching its lyrics and translation, so they're ready when the song starts. This only happens while the lyrics page is open, so songs you play without watching don't use up translations. With shuffle on, Spotify's queue often doesn't match what actually plays next, so the app fetches only the lyrics early and translates the song once it starts.

Once you're logged in, the app reads what's playing from the Web API instead of AppleScript. It asks Spotify every 2 seconds, so a song change can take up to 2 seconds to show up. Set `PLAYER=applescript` to keep using the desktop app. Clicking a line to seek through the Web API needs Spotify Premium. If you logged in before seeking was supported, open `/spotify/login` again to grant it.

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

### On your phone

To open the page from your phone on the same Wi-Fi, let the server accept connections from your network:

    HOST=0.0.0.0 uv run lyrics

Or put `HOST=0.0.0.0` in `.env`. The terminal prints the address to open on your phone, like `http://10.0.0.206:5972`. If macOS asks whether Python can accept incoming connections, click **Allow**. With the Spotify login set up, the lyrics follow music playing on the phone itself.

Anyone on your Wi-Fi can open the page too. There's no password, so only do this on networks you trust. The Spotify login has to happen on the Mac, at `http://127.0.0.1:5972/spotify/login`, because that's the only address Spotify accepts.

## Hosting on Fly.io

The repo includes a `Dockerfile` and `fly.toml` for running the app on [Fly.io](https://fly.io), so it works from anywhere without your Mac. Hosted, it reads playback from the Spotify Web API and translates with your OpenRouter key, since the Claude Code login only exists on your Mac. The app stops when nobody's watching and starts again on the next visit.

One-time setup:

    brew install flyctl
    fly auth login
    fly apps create lyrics-belambert
    fly volumes create lyrics_cache --size 1 -a lyrics-belambert
    fly secrets set -a lyrics-belambert PASSWORD=... OPENROUTER_API_KEY=... SPOTIFY_CLIENT_ID=...
    fly deploy --ha=false

App names are global, so if `lyrics-belambert` is taken, pick another and change `app` and `PUBLIC_URL` in `fly.toml` to match. `fly volumes create` asks which region to use; pick the one nearest you. `--ha=false` keeps it to one machine, which the app needs because it keeps its state in memory.

Then, in the Spotify dashboard, add `https://lyrics-belambert.fly.dev/spotify/callback` as a redirect URI next to the local one. Open `https://lyrics-belambert.fly.dev/spotify/login` once and approve. The browser asks for the password first; any username works.

Saved lyrics, translations and the Spotify login live on the volume, so they survive restarts and deploys. Use `fly logs` to see what the app is doing.

### Deploying from GitHub

Every push to `main` runs lint and tests, then deploys to Fly if they pass. To turn it on, create a deploy token and add it to the repo as an Actions secret named `FLY_API_TOKEN` (Settings → Secrets and variables → Actions):

    fly tokens create deploy -a lyrics-belambert

Until the secret exists, the deploy step is skipped. App secrets like `PASSWORD` stay on Fly; GitHub only holds the deploy token.

## Using it

- **Click a line** to jump to that point in the song.
- **Timing slider**, the − and + buttons, or the `[` and `]` keys: fix lyrics that run early or late. Positive values move the highlight earlier. The setting is saved per song. Click or tap the value to reset it.
- **`t`** toggles the translation. Romanization appears automatically for non-Latin scripts such as Japanese, Korean and Cyrillic. The model that made the translation is named under the lyrics and in the language badge's tooltip.
- **↻ Refetch** clears the cached result for the song and looks it up again, for when the lyrics are wrong.
- **✎ Paste lyrics** replaces the lyrics for the current song with text you paste, for songs no database has or when the match is wrong. Plain text works, and so does LRC with `[01:23.45]` timestamps, which gives live highlighting. Pasted lyrics are translated and cached like any others. ↻ Refetch discards them and looks the song up online again.
- While a song is being looked up, the latest steps appear under **Finding lyrics…** with the time each one started, including any waits while LRCLIB is busy.
- If a translation fails, **Translation debugging details** appears above the lyrics. It shows the backend and model, plus each attempt's duration, finish reason, problem and raw reply. Auto-scroll pauses while it's open.
- If you scroll by hand, auto-scroll pauses for 4 seconds.
- On a phone, the screen stays on while a song is playing. This needs HTTPS (or `localhost`), so it works on the hosted app but not over plain `http://` on your Wi-Fi.

## Development

    uv run pytest
    uv run black src tests && uv run isort src tests

Tests run in mock mode, so they don't need Spotify, a translation backend or a `.env`. GitHub Actions runs the same lint and tests on pull requests and pushes to `main`.

## How it works

```
Spotify app --AppleScript--+
                           +--> server.py --lrc-lyrics, LRCLIB--> synced lyrics (LRC)
Spotify Web API -----------+        |------LLM-------> translations (cached)
browser <--- polls /api/now every 500ms, counts time between polls,
             highlights the line whose timestamp has passed
```

All code lives in the `src/lyrics_app/` package:

| File | What it does |
|---|---|
| `player.py` | Now playing and seek, through AppleScript or the Web API, plus the mock player |
| `lyrics.py` | lrc-lyrics lookup by Spotify ID, LRCLIB lookup (exact match, then fuzzy search), lyrics.ovh fallback, and the LRC parser |
| `translate.py` | Translates the whole song in one model call, keeping lines 1:1 |
| `prompts/` | The translation prompts, as text files with `$placeholders` |
| `spotify_api.py` | Optional Spotify Web API login, now playing on any device, seek, and the next queued track |
| `server.py` | FastAPI app, background jobs and the JSON cache; `main()` is the `lyrics` command |
| `static/` | The UI: plain HTML, CSS and JS, no build step |

`.env` and `cache/` stay at the project root. [docs/arch.md](docs/arch.md) covers the architecture in more depth, with diagrams and suggested improvements.

## Settings (`.env`)

| Variable | Default | |
|---|---|---|
| `TRANSLATE_BACKEND` | `auto` | `auto`, `openrouter` or `claude-cli` (your Claude Code login) |
| `OPENROUTER_API_KEY` | none | Used by the `openrouter` backend. Lyrics work without any translation backend. |
| `OPENROUTER_MODEL` | `z-ai/glm-5.3` | Model for the `openrouter` backend |
| `CLAUDE_CLI_MODEL` | `haiku` | Model alias or ID for the `claude-cli` backend |
| `CLAUDE_BIN` | `claude` | Path to Claude Code, if it isn't on your PATH |
| `TARGET_LANGUAGE` | `English` | Any language works |
| `SPOTIFY_CLIENT_ID` | none | Turns on the Spotify login: any device, plus prefetching (see above) |
| `PLAYER` | `auto` | `auto` (Web API when logged in, else AppleScript), `applescript` or `web-api` |
| `HOST` | `127.0.0.1` | Set to `0.0.0.0` to open the page from other devices on your network (see "On your phone") |
| `PORT` | `5972` | "LYRC" on a phone keypad |
| `PASSWORD` | none | Asks for this password before showing the page (any username works) |
| `PUBLIC_URL` | none | The app's public address when hosted, e.g. `https://lyrics.fly.dev`; requires `PASSWORD` |
| `NO_BROWSER` | unset | Set to `1` to skip opening the browser on start |
| `CACHE_DIR` | `./cache` | Where saved lyrics and translations go |
| `LYRICS_REPO` | `belambert/lrc-lyrics` | GitHub repo checked first for `lyrics/<spotify track id>.lrc`; set it empty to skip |

## To do

Lyrics:

- [ ] Make time-synced lyrics for songs that only have plain lyrics or none: transcribe the audio with ASR, align the words to get line timings, then upload the result to LRCLIB (results go to lrc-lyrics until then)

On the phone:

- [ ] Web app manifest so it can be added to the home screen (check that iPhones remember the password there)
- [ ] Tailscale as a private alternative to opening the server to the whole Wi-Fi

Lyrics are copyrighted, so keep this for personal use.
