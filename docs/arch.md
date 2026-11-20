# Architecture

This document describes how the lyrics app is put together as of November 2026:
its components, the main types, the request and background workflows, and where
the design could improve. The diagrams are [Mermaid](https://mermaid.js.org), which
GitHub renders inline.

## Overview

The app is a single Python process (FastAPI on uvicorn) that serves a static,
build-free web page. The page polls the server for what Spotify is playing,
interpolates the playback position with its own clock, and highlights the current
lyric line. The server finds lyrics, translates them with one model call per song,
and caches the result as a JSON file per track.

It runs in two places:

- **Locally on a Mac**, reading the Spotify desktop app through AppleScript or,
  after a login, the Spotify Web API.
- **On Fly.io**, from the `Dockerfile`, always through the Web API, with the cache
  on a persistent volume and HTTP basic auth in front.

## Components

```mermaid
flowchart LR
    subgraph Browser
        UI["static/app.js<br/>index.html, style.css"]
    end

    subgraph Server["lyrics_app (one process)"]
        SRV["server.py<br/>FastAPI routes, jobs,<br/>in-memory state, prefetch loop"]
        PLY["player.py<br/>SpotifyPlayer / WebApiPlayer / MockPlayer"]
        SAPI["spotify_api.py<br/>PKCE login, now playing,<br/>seek, queue, shuffle"]
        LYR["lyrics.py<br/>lookup chain, LRC parser"]
        TR["translate.py<br/>prompt, backends, JSON parsing"]
        PR["prompts/*.txt"]
    end

    subgraph Disk["CACHE_DIR"]
        JSON["&lt;track id&gt;.json"]
        TOK["spotify_token.json"]
    end

    subgraph External
        APP["Spotify desktop app<br/>(osascript)"]
        WEB["Spotify Web API"]
        GH["GitHub raw<br/>belambert/lrc-lyrics"]
        LRC["LRCLIB"]
        OVH["lyrics.ovh"]
        OR["OpenRouter"]
        CC["claude -p<br/>(Claude Code CLI)"]
    end

    UI -- "GET /api/now (500 ms)<br/>GET /api/lyrics (1 s until done)<br/>POST refresh / custom / seek" --> SRV
    SRV --> PLY
    PLY --> APP
    PLY --> SAPI
    SRV -- "prefetch loop" --> SAPI
    SAPI --> WEB
    SAPI <--> TOK
    SRV --> LYR
    LYR --> GH
    LYR --> LRC
    LYR --> OVH
    SRV --> TR
    TR --> PR
    TR --> OR
    TR --> CC
    SRV <--> JSON
```

| Module           | Lines | Responsibility                                                                         |
|------------------|------:|----------------------------------------------------------------------------------------|
| `server.py`      |   515 | Config, FastAPI app and middleware, in-memory track state, background jobs, prefetch   |
| `lyrics.py`      |   274 | lrc-lyrics → LRCLIB → lyrics.ovh lookup chain, LRC and plain-text parsing, mock data   |
| `translate.py`   |   241 | Backend selection, prompt rendering, model calls, reply validation and retry           |
| `spotify_api.py` |   217 | PKCE login and token refresh, now playing, seek, next queued track, shuffle state      |
| `player.py`      |   167 | Three interchangeable players with `now_playing()` and `seek()`                        |
| `static/app.js`  |   557 | Polling, clock interpolation, line highlighting, scrolling, offsets, paste and refetch |

Configuration comes from environment variables, loaded from `.env` by `server.py`
before it imports the other modules, because each module reads its settings at
import time.

## Classes and Data

Most of the code is module-level functions; the classes are the players and one
exception. The players share an informal interface that `server._player()` picks
from on every call, so logging in to Spotify switches players without a restart.

```mermaid
classDiagram
    class Player {
        <<informal interface>>
        +now_playing() NowPlaying
        +seek(position_ms) None
    }
    class SpotifyPlayer {
        +now_playing()
        +seek(position_ms)
    }
    class WebApiPlayer {
        +REFRESH_S = 2
        -_last: NowPlaying
        -_next_at: float
        -_lock: asyncio.Lock
        +now_playing()
        +seek(position_ms)
    }
    class MockPlayer {
        +DURATION_MS = 60000
        -_start: float
        +now_playing()
        +seek(position_ms)
    }
    class RateLimited {
        +retry_after: float
    }
    class spotify_api {
        <<module>>
        +now_playing()
        +seek()
        +next_track()
        +shuffling()
        -_call()
        -_access_token()
    }

    Player <|.. SpotifyPlayer
    Player <|.. WebApiPlayer
    Player <|.. MockPlayer
    WebApiPlayer --> spotify_api : caches results for 2 s
    spotify_api ..> RateLimited : raises on HTTP 429
    Exception <|-- RateLimited
```

The data passed around is plain dicts. Their shapes:

```mermaid
classDiagram
    class Track {
        id: str  "spotify:track:…"
        name: str
        artist: str
        album: str
        duration_ms: int
        artwork_url: str | None
    }
    class NowPlaying {
        state: playing | paused | stopped | not_running | error
        is_ad: bool
        track: Track
        position_ms: int
        sampled_at: float  "ms, server clock"
        error: str
    }
    class Entry {
        track: Track
        lyrics: Lyrics
        translation: Translation
    }
    class Lyrics {
        status: loading | ready | not_found | error
        synced: bool
        instrumental: bool
        lines: list~Line~
        source: github | lyrics.ovh | manual
        source_id: int  "LRCLIB id"
        steps: list~str~
    }
    class Line {
        t: int | None  "ms"
        text: str
    }
    class Translation {
        status: pending | deferred | loading | ready | skipped | disabled | error
        language_code: str
        translations: list~str~
        romanized: list~str~ | None
        model: str
        debug: dict
    }
    NowPlaying --> Track
    Entry --> Track
    Entry --> Lyrics
    Entry --> Translation
    Lyrics --> "*" Line
```

`/api/now` adds `next_status` and `server_time` to `NowPlaying`; `/api/lyrics`
returns an `Entry` plus `done`. An `Entry` is also exactly what's written to
`cache/<track id>.json`, but only once its lyrics are `ready`.

### Server State

`server.py` keeps its state in module globals:

| Name               | Type                      | Holds                                                      |
|--------------------|---------------------------|------------------------------------------------------------|
| `entries`          | `dict[str, Entry]`        | Every track looked up this run, mirroring the JSON cache   |
| `seen_tracks`      | `dict[str, Track]`        | Track metadata from `/api/now` and the queue, for lookups  |
| `jobs`             | `dict[str, asyncio.Task]` | The running lookup or translation per track, at most one   |
| `deferred`         | `set[str]`                | Tracks prefetched while shuffling, not yet translated      |
| `prefetch_retries` | `dict[str, list[float]]`  | Last retry time and count for failed prefetches            |
| `current_id`       | `str \| None`             | The track last seen playing                                |
| `upcoming_id`      | `str \| None`             | The next queued track                                      |
| `last_viewed`      | `float`                   | When a page last polled; prefetch pauses after 60 s idle   |

Because this state lives in memory, the hosted app must run on exactly one machine
(`fly deploy --ha=false`).

## Workflows

### Playback Polling

The page asks `/api/now` every 500 ms. The server timestamps each sample, and the
page converts that to its own clock using `server_time`, so a phone whose clock
disagrees with the server still highlights on time. Between polls, `position()`
extrapolates from the last sample. Corrections under 250 ms are ignored to avoid
flicker. `tick()` schedules itself for the next line's timestamp rather than
running every frame, so a paused song costs nothing.

```mermaid
sequenceDiagram
    autonumber
    participant B as app.js
    participant S as server.py
    participant P as Player
    participant Sp as Spotify

    loop every 500 ms while the page is visible
        B->>S: GET /api/now
        S->>S: last_viewed = now
        S->>P: now_playing()
        alt AppleScript
            P->>Sp: osascript (desktop app)
        else Web API, cache older than 2 s
            P->>Sp: GET /me/player/currently-playing
        end
        P-->>S: NowPlaying + sampled_at
        opt a new track started
            S->>S: current_id = id, undefer, retry a failed prefetch
        end
        S-->>B: NowPlaying + next_status + server_time
        B->>B: rebase clock if off by over 250 ms
        opt track id changed
            B->>B: newTrack() → loadLyrics()
        end
        B->>B: tick(): highlight, schedule next tick at next line
    end
```

### Lyrics Lookup and Translation

The first `/api/lyrics` request for a track creates its `Entry` and starts a
background `_process` job. The page polls every second until `done`, showing the
lookup steps as they arrive.

```mermaid
sequenceDiagram
    autonumber
    participant B as app.js
    participant S as server.py
    participant C as cache/*.json
    participant L as lyrics.py
    participant T as translate.py

    B->>S: GET /api/lyrics?id=…
    S->>C: cached?
    alt cached
        C-->>S: Entry
        opt translation unfinished or empty
            S->>T: start _translate job
        end
    else not cached
        S->>S: Entry(lyrics=loading, translation=pending)
        S->>L: start _process job: fetch_lyrics(track, note)
    end
    S-->>B: Entry, done=false

    Note over L: lrc-lyrics on GitHub, then LRCLIB, then lyrics.ovh
    L-->>S: Lyrics or None
    S->>C: save (lyrics ready)
    alt deferred (shuffle prefetch)
        S->>S: translation = deferred
    else
        S->>T: translate_lines(texts) (up to 2 model calls)
        T-->>S: translations, romanized, model
        S->>C: save
    end

    loop every 1 s until done
        B->>S: GET /api/lyrics?id=…
        S-->>B: Entry (+ steps while loading)
    end
    B->>B: render()
```

The lookup chain in `lyrics.fetch_lyrics`:

```mermaid
flowchart TD
    A[fetch_lyrics] --> G{"Spotify id and<br/>LYRICS_REPO set?"}
    G -- yes --> GH["GET raw.githubusercontent.com/<br/>LYRICS_REPO/main/lyrics/&lt;id&gt;.lrc"]
    GH -- "200 with timed lines" --> R1[synced, source=github]
    GH -- "404 / error" --> X
    G -- no --> X["LRCLIB /get<br/>(exact: title, artist, album, duration)"]
    X -- hit --> R2[synced, plain or instrumental]
    X -- miss --> Y["LRCLIB /search by title and artist,<br/>then by keywords; best by duration"]
    Y -- hit --> R2
    Y -- miss --> O[lyrics.ovh]
    X -. "5xx after 6 tries" .-> O
    O -- hit --> R3[plain, source=lyrics.ovh]
    O -- miss --> E{LRCLIB errored?}
    E -- yes --> ERR[raise: status=error]
    E -- no --> NF[None: status=not_found]
```

Translation sends only non-blank lines, numbered, in one prompt. A reply is
rejected if it isn't JSON, has the wrong number of lines, or is all blank; one
retry follows, and every attempt is recorded for the debugging panel.

### Status Lifecycle

`Entry.lyrics.status`:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> loading
    loading --> ready
    loading --> not_found
    loading --> error
    error --> loading : retry on track start or prefetch
```

`Entry.translation.status`, which starts once the lyrics are `ready` (or is
`skipped` if they aren't):

```mermaid
stateDiagram-v2
    direction LR
    [*] --> pending
    pending --> deferred : prefetched while shuffling
    deferred --> pending : song starts or page asks
    pending --> loading
    pending --> skipped : instrumental, no text or lyrics failed
    pending --> disabled : no backend
    loading --> ready
    loading --> error
    error --> pending : retry
```

`↻ Refetch` deletes the entry and its cache file, so the next poll starts over.
`✎ Paste lyrics` replaces the entry with `source=manual`, cancels any running job
and translates the pasted text.

When the page asks for a song whose lyrics are plain (not pasted) or weren't found,
`get_lyrics` starts `_recheck_repo` in the background, at most once per
`REPO_RECHECK_S` (10 minutes) per song. If lrc-lyrics now has the file, the synced
lines replace the old ones and the song is translated again. `done` stays false
while any job for the song runs, so the page keeps polling and picks up the change.

### Prefetch Loop

With a Spotify login, a background loop prepares the next song while a page is
open.

```mermaid
sequenceDiagram
    autonumber
    participant PF as _prefetch_loop
    participant Sp as spotify_api
    participant S as server state

    loop every 10 s
        alt no page polled in 60 s
            PF->>PF: sleep
        else someone's watching
            PF->>Sp: next_track() (GET /queue)
            Sp-->>PF: Track or None
            PF->>S: upcoming_id, seen_tracks
            PF->>Sp: shuffling()
            alt shuffle on and not playing yet
                PF->>S: deferred.add (lyrics only)
            else
                PF->>S: undefer
            end
            PF->>S: _get_entry() starts lookup if new
            opt failed earlier, under 3 retries, 60 s since last
                PF->>S: _retry_failed()
            end
        end
    end
```

The page shows the result as the `next-ready` dot via `next_status`.

### Deployment

```mermaid
flowchart LR
    PR[pull request] --> CI["lint.yml: black, isort<br/>test.yml: pytest"]
    Push[push to main] --> D[deploy.yml]
    D --> CI2[lint + test] --> F["flyctl deploy --remote-only<br/>(if FLY_API_TOKEN set)"]
    F --> M["Fly machine<br/>shared-cpu-1x, 256 MB<br/>auto stop / start"]
    M --- V[("volume lyrics_cache<br/>mounted at /data")]
```

## Testing

There are 30 pytest tests. `tests/conftest.py` sets `LYRICS_MOCK=1` and a temporary
`CACHE_DIR` before anything imports `server.py`. Server tests use FastAPI's
`TestClient` against the mock player; lyrics tests swap `httpx.AsyncClient` for one
with an `httpx.MockTransport`. The front end has no tests.

## Suggested Improvements

Ordered roughly by value for effort.

### Correctness and Robustness

1. **Write the cache atomically.** `_save` writes JSON in place. A crash or a full
   volume mid-write leaves a truncated file, and `_get_entry` then raises on
   `json.loads` for that track on every poll until someone deletes it. Write to a
   temporary file and `os.replace` it, and treat an unreadable file as a cache
   miss.
2. **Serialize token refreshes.** Concurrent requests (the page poll and the
   prefetch loop) can both see an expiring token and refresh twice. An
   `asyncio.Lock` around `_access_token`'s refresh avoids this and the brief window
   where one refresh's failure logs the user out.
3. **Guard the POST endpoints against cross-site requests.** Browsers resend basic
   auth credentials automatically, so another site could POST to `/api/seek` or
   `/api/lyrics/custom` on the hosted app. Requiring a custom header (for example
   `X-Requested-With`) or checking `Origin` on POSTs closes this.
4. **Bound memory.** `entries`, `seen_tracks` and `jobs` grow for the life of the
   process. That's fine on a Mac, but the Fly VM has 256 MB. Evicting entries for
   tracks not viewed recently (they're on disk anyway) keeps it flat.

### Structure

5. **Move server state into a class.** The globals in `server.py` (`entries`,
   `jobs`, `deferred`, `current_id`, …) are mutated from routes, jobs and the
   prefetch loop. A `Library` class owning them, with methods like `entry()`,
   `refresh()` and `retry_failed()`, would make the rules explicit, let tests build
   a fresh instance instead of relying on module state, and leave `server.py` as
   routes only.
6. **Type the data.** Entries, tracks and statuses are untyped dicts and strings,
   and the valid status transitions live in scattered `if` checks. `TypedDict`s
   (which keep the JSON cache format unchanged) and `Literal` or `StrEnum`
   statuses would let mypy catch typos like a misspelt status. Adding a `Player`
   `Protocol` replaces the `MockPlayer | SpotifyPlayer | WebApiPlayer` union.
7. **Load settings once.** Every module reads `os.getenv` at import time, which is
   why `server.py` must call `load_dotenv` before its other imports and why
   `conftest.py` must set variables before importing. A small `Settings` object
   built in `main()` and passed down would remove the import-order dependency and
   the `noqa: E402` lines.
8. **Rename `_get_entry`.** It loads from disk and starts background jobs, which
   the name hides. `_ensure_entry` says what it does.
10. **Share HTTP clients.** Each Spotify, LRCLIB, GitHub and OpenRouter call opens
    a new `httpx.AsyncClient`, so every 2 s Web API poll pays for a fresh TLS
    connection. One client per service, created in `lifespan` and closed on
    shutdown, reuses connections.

### Front End

11. **Push instead of poll.** The page makes two requests a second for position and
    one a second per pending lookup. A server-sent events stream for status
    changes would cut requests and show results sooner; keeping the 500 ms
    position poll as-is is fine, since the Web API player only refreshes every 2 s
    anyway.
12. **Split `app.js`.** At 557 lines with one shared state object `S`, it's
    approaching the size where native ES modules (timing, polling, rendering,
    controls) would help, still with no build step. Pure pieces like `position()`
    and `findLine()` could then get tests.

### Tooling

13. **Align Python versions.** `.python-version` and the Docker image use 3.12 and
    `pyproject.toml` allows 3.10+. Moving to 3.13 everywhere matches the other
    repos and keeps local and hosted runs on the same interpreter.
14. **Run mypy in CI.** The code is mostly annotated already; a `mypy src` step in
    `lint.yml` keeps it that way and pairs well with item 7.
15. **Pin the deploy action.** `superfly/flyctl-actions/setup-flyctl@master` tracks
    a moving branch; pinning a release tag avoids surprise breakage on deploy.
