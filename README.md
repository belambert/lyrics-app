# Lyrics

Shows live, time-synced lyrics for whatever's playing on Spotify, with an English translation under each line.

- **Now playing:** the Spotify Web API, so it follows whatever's playing on any of your devices: phone, speaker or desktop app. It needs a one-time login (see below).
- **Lyrics:** first [lrc-lyrics](https://github.com/belambert/lrc-lyrics), our own timings, in `lyrics/isrc/<ISRC>.lrc` or `lyrics/spotify/<track ID>.lrc`. An ISRC identifies the recording, so it matches on every release; track IDs differ between releases. The repo is checked again each time a song starts, so a new or edited file replaces saved lyrics. Otherwise [LRCLIB](https://lrclib.net), free with no key. LRCLIB gets three queries at once (an exact match and two searches), and the app picks from all their results: one matching the song's title and artist, with timings, and closest in length.
- **Translation:** one model call per song, through OpenRouter (an open-weight model by default). Results are cached in `cache/`, so replays are free.

## Setup

```bash
cd ~/workspace/lyrics-app
cp .env.example .env
uv sync
```

Translations go through [OpenRouter](https://openrouter.ai): put `OPENROUTER_API_KEY` in `.env`. It defaults to the open-weight `z-ai/glm-5.3`; set `OPENROUTER_MODEL` to any model ID on [OpenRouter](https://openrouter.ai/models). Without a key, lyrics still work, just untranslated. The terminal says whether translation is on when the app starts.

### Spotify login

The app reads what's playing from the Spotify Web API, which takes a one-time setup:

1. At the [Spotify developer dashboard](https://developer.spotify.com/dashboard), create an app. Add `http://127.0.0.1:5972/spotify/callback` as a redirect URI (change the port if you set `PORT`) and tick **Web API**.
2. Put the app's client ID in `.env` as `SPOTIFY_CLIENT_ID`. There's no client secret to manage.
3. Run `uv run lyrics`, then open `http://127.0.0.1:5972/spotify/login` once and approve. The login is saved in `cache/`.

The app asks Spotify what's playing every 2 seconds, so a song change can take up to 2 seconds to show up. Clicking a line to seek through the Web API needs Spotify Premium. If you logged in before seeking was supported, open `/spotify/login` again to grant it.

## Run

```bash
uv run lyrics                 # opens http://localhost:5972
# or: uv run python -m lyrics_app
```

To work on the UI without Spotify, use mock mode:

```bash
LYRICS_MOCK=1 uv run lyrics
```

### On your phone

To open the page from your phone on the same Wi-Fi, let the server accept connections from your network:

    HOST=0.0.0.0 uv run lyrics

Or put `HOST=0.0.0.0` in `.env`. The terminal prints the address to open on your phone, like `http://10.0.0.206:5972`. If macOS asks whether Python can accept incoming connections, click **Allow**. The lyrics follow music playing on the phone itself.

Anyone on your Wi-Fi can open the page too. There's no password, so only do this on networks you trust. The Spotify login has to happen on the Mac, at `http://127.0.0.1:5972/spotify/login`, because that's the only address Spotify accepts.

## Hosting on Fly.io

The repo includes a `Dockerfile` and `fly.toml` for running the app on [Fly.io](https://fly.io), so it works from anywhere without your Mac. The app stops when nobody's watching and starts again on the next visit.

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

Publishing a GitHub release runs lint and tests on the release's tag, then deploys to Fly if they pass. Pushes to `main` only run lint and tests. The deploy needs a deploy token, added to the repo as an Actions secret named `FLY_API_TOKEN` (Settings → Secrets and variables → Actions):

    fly tokens create deploy -a lyrics-belambert

App secrets like `PASSWORD` stay on Fly; GitHub only holds the deploy token. To deploy, create a release from the Releases page, or from the command line:

    gh release create v0.1.0 --generate-notes

## Using it

- **Click a line** to jump to that point in the song.
- **Timing slider**, the − and + buttons, or the `[` and `]` keys: fix lyrics that run early or late. Positive values move the highlight earlier. The setting is saved per song. Click or tap the value to reset it.
- **`t`** toggles the translation. Romanization appears automatically for non-Latin scripts such as Japanese, Korean and Cyrillic. The model that made the translation is named under the lyrics and in the language badge's tooltip.
- **↻** (refetch) clears the cached result for the song and looks it up again, for when the lyrics are wrong.
- **⚑** (flag) reports the lyrics as wrong. The server emails `FLAG_EMAIL` the song's debugging details through [Resend](https://resend.com): the track, the LRCLIB match, where playback was and which line was highlighted, the timing offset, the translation status, and each lookup query with all its results. The button just shows ✓ if it was sent, or ✗ with the reason in its tooltip. It only appears when `FLAG_EMAIL` and `RESEND_API_KEY` are set.
- With `DEBUG=1`, a panel under the song title lists each lookup the app tried (the lrc-lyrics file on GitHub, then LRCLIB's exact match and two searches), with the file path or search terms it sent and whether it found lyrics. Each LRCLIB query shows how many results it returned, how many are synced, how many match the song's title and artist, and the closest length difference; expand it to see every result, with the one used marked ▶. It fills in as the lookup runs and stays up while the song plays. Click its heading to collapse it.
- With `DEBUG=1`, if a translation fails, **Translation debugging details** appears above the lyrics. It shows the backend and model, plus each attempt's duration, finish reason, problem and raw reply. Auto-scroll pauses while it's open.
- If you scroll by hand, auto-scroll pauses for 4 seconds.
- On a phone, the screen stays on while a song is playing. This needs HTTPS (or `localhost`), so it works on the hosted app but not over plain `http://` on your Wi-Fi.

## Development

    uv run pytest
    uv run black src tests && uv run isort src tests
    uv run mypy src

Tests run in mock mode, so they don't need Spotify, a translation backend or a `.env`. The page is plain ES modules in `src/lyrics_app/static/` with no build step; pytest also runs their `node:test` tests in `tests/js/` when `node` is installed. GitHub Actions runs the same lint and tests on pull requests and pushes to `main`. [docs/arch.md](docs/arch.md) covers the architecture, with diagrams.

## Settings (`.env`)

| Variable | Default | |
|---|---|---|
| `OPENROUTER_API_KEY` | none | Turns on translation. Lyrics work without it. |
| `OPENROUTER_MODEL` | `z-ai/glm-5.3` | Any model ID on OpenRouter |
| `TARGET_LANGUAGE` | `English` | Any language works |
| `SPOTIFY_CLIENT_ID` | none | Required outside mock mode, for the Spotify login (see above) |
| `HOST` | `127.0.0.1` | Set to `0.0.0.0` to open the page from other devices on your network (see "On your phone") |
| `PORT` | `5972` | "LYRC" on a phone keypad |
| `PASSWORD` | none | Asks for this password before showing the page (any username works) |
| `PUBLIC_URL` | none | The app's public address when hosted, e.g. `https://lyrics.fly.dev`; requires `PASSWORD` |
| `NO_BROWSER` | unset | Set to `1` to skip opening the browser on start |
| `DEBUG` | unset | Set to `1` to show the lookup panel and translation debugging details on the page |
| `CACHE_DIR` | `./cache` | Where saved lyrics and translations go |
| `FLAG_EMAIL` | none | Where ⚑ Flag reports go; with `RESEND_API_KEY`, shows the button |
| `RESEND_API_KEY` | none | A [Resend](https://resend.com) API key, for sending ⚑ Flag reports |
| `FLAG_FROM` | `Lyrics <onboarding@resend.dev>` | The reports' sender. Resend's default test sender only delivers to your own Resend account's address; to send elsewhere, use an address on a domain you've verified in Resend |

Lyrics are copyrighted, so keep this for personal use.
