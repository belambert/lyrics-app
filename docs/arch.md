# Architecture

This document describes how the lyrics app is put together as of November 2026:
its components, the main types, the request and background workflows, and where
the design could improve. The diagrams are [Mermaid](https://mermaid.js.org), which
GitHub renders inline.

## Overview

The app is a single Python process (FastAPI on uvicorn) that serves a static,
build-free web page. The page polls the server for what Spotify is playing,
gets each song's lyrics status pushed as server-sent events, interpolates the playback position with its own clock, and highlights the current
lyric line. The server finds lyrics, translates them with one model call per song,
and caches the result as a JSON file per track.

It runs in two places:

- **Locally**, on your own computer.
- **On Fly.io**, from the `Dockerfile`, with the cache on a persistent volume and
  HTTP basic auth in front. Since browsers resend those credentials on their own,
  the server refuses cross-site POSTs (by `Sec-Fetch-Site`, else `Origin`).

Either way it reads playback from the Spotify Web API, after a one-time login.

## Components

```mermaid
flowchart LR
    subgraph Browser
        UI["static/app.js + ES modules<br/>index.html, style.css"]
    end

    subgraph Server["lyrics_app (one process)"]
        SRV["server.py<br/>FastAPI routes, middleware"]
        PIP["pipeline.py<br/>Pipeline: stages as jobs,<br/>retries"]
        CAC["cache.py<br/>LyricsCache"]
        PLY["player.py / mock.py<br/>WebApiPlayer / MockPlayer"]
        SAPI["spotify_api.py<br/>PKCE login, now playing,<br/>seek"]
        LYR["lyrics.py<br/>lookup chain, LRC parser"]
        TR["translate.py<br/>prompt, OpenRouter call, JSON parsing"]
        PR["prompts/*.txt"]
    end

    subgraph Disk["CACHE_DIR"]
        JSON["&lt;track id&gt;.json"]
        TOK["spotify_token.json"]
    end

    subgraph External
        WEB["Spotify Web API"]
        GH["GitHub raw<br/>belambert/lrc-lyrics"]
        LRC["LRCLIB"]
        OR["OpenRouter"]
    end

    UI -- "GET /api/now (500 ms)<br/>GET /api/lyrics/events (SSE until done)<br/>POST refresh / seek" --> SRV
    SRV --> PLY
    SRV --> PIP
    PLY --> SAPI
    SAPI --> WEB
    SAPI <--> TOK
    PIP --> LYR
    LYR --> GH
    LYR --> LRC
    PIP --> TR
    TR --> PR
    TR --> OR
    PIP --> CAC
    CAC <--> JSON
```

| Module           | Responsibility                                                                         |
|------------------|----------------------------------------------------------------------------------------|
| `config.py`      | `Settings`: every option, read once from the environment and `.env`                    |
| `server.py`      | FastAPI app, middleware and routes; builds the player and pipeline at startup          |
| `pipeline.py`    | `Pipeline`: runs lookup then translation per track as jobs, and retries                |
| `cache.py`       | `LyricsCache`: entries in memory, mirrored to `cache/*.json`                           |
| `models.py`      | `TypedDict`s for tracks, entries and the API responses; `Literal` statuses             |
| `lyrics.py`      | lrc-lyrics files, LRCLIB queries and ranking, LRC and plain-text parsing               |
| `mock.py`        | Mock mode (`LYRICS_MOCK=1`): `MockPlayer` plus placeholder lyrics and translation      |
| `translate.py`   | Prompt rendering, OpenRouter calls, reply validation and retry                         |
| `spotify_api.py` | PKCE login and token refresh, now playing, seek                                        |
| `player.py`      | The `Player` protocol (`now_playing()`, `seek()`) and `WebApiPlayer`                   |
| `flag.py`        | The ⚑ Flag report: a song's debugging details, emailed to `FLAG_EMAIL` via Resend      |
| `static/*.js`    | The page, as native ES modules (see below)                                             |

The page loads `static/app.js` with `<script type="module">`; it imports the rest,
with no build step:

| Module             | Responsibility                                                       |
|--------------------|----------------------------------------------------------------------|
| `app.js`           | Entry point: wires up the controls and starts polling                |
| `state.js`         | The shared state object `S`, constants and `localStorage` helpers    |
| `timing.js`        | `position()` clock interpolation and `findLine()`; no DOM, so tested |
| `poll.js`          | `/api/now` polling, track changes, the lyrics event stream           |
| `render.js`        | `render()`, highlighting, scrolling, `tick()`, the progress bar      |
| `controls.js`      | Offset, toggles, keyboard shortcuts, refetch, flag, click to seek    |
| `wake.js`          | Screen wake lock while playing                                       |

`main()` builds a `Settings` from the environment (falling back to `.env`) and
hands it to `server.configure()`, which sets up the cache folder, the Spotify login
and the player. Other modules never read the environment: `translate.py` takes the
`Settings`, `lyrics.py` takes the repo name, and `spotify_api.configure()` takes the
client ID.

As the app starts, `lifespan()` opens one `httpx.AsyncClient` for every outside
service and builds the pipeline with it; the client is closed on shutdown. httpx
keeps a connection pool per host, so the 2 s Spotify polls, GitHub, LRCLIB and
OpenRouter each reuse their connections. Each request sets its own timeout, from
10 s for Spotify to 180 s for a translation. `lyrics.py` and `translate.py` take it
as a `client` argument, and `spotify_api.use_http_client()` gives it to the Spotify
calls.

## Classes and Data

Most of the code is module-level functions; the classes are the players, the
pipeline and its cache (see [Server State](#server-state)), and one exception. The
players implement the `Player` protocol; `server.py` uses `MockPlayer` in mock mode
and `WebApiPlayer` otherwise.

```mermaid
classDiagram
    class Player {
        <<Protocol>>
        +now_playing() NowPlaying
        +seek(position_ms) None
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
        -_call()
        -_access_token()
    }

    Player <|.. WebApiPlayer
    Player <|.. MockPlayer
    WebApiPlayer --> spotify_api : caches results for 2 s
    spotify_api ..> RateLimited : raises on HTTP 429
    Exception <|-- RateLimited
```

The data passed around is plain dicts, described by the `TypedDict`s in
`models.py`, so it goes to and from JSON as-is while mypy checks keys and values.
Each status is a `Literal`, and mypy's `strict_equality` flags a comparison against
a status that can't occur, such as a typo. Their shapes:

```mermaid
classDiagram
    class Track {
        id: str  "spotify:track:…"
        name: str
        artist: str
        album: str
        duration_ms: int
        artwork_url: str | None
        isrc: str  "identifies the recording"
        linked_id: str  "release asked for, if another played"
    }
    class NowPlaying {
        state: playing | paused | stopped | error
        is_ad: bool
        track: Track
        position_ms: int
        sampled_at: float  "ms, server clock"
        error: str
    }
    class TrackLyrics {
        track: Track
        lyrics: Lyrics
        translation: Translation
    }
    class Lyrics {
        status: loading | ready | not_found | error
        synced: bool
        instrumental: bool
        lines: list~Line~
        source_id: int  "LRCLIB id"
        steps: list~Step~
    }
    class Step {
        t: float  "seconds into the lookup"
        source: str
        method: str
        query: str  "search terms or path"
        outcome: trying | found | missed | failed
        detail: str
        results: list~Candidate~  "LRCLIB only"
    }
    class Candidate {
        id: int
        title: str
        artist: str
        diff: float  "seconds vs Spotify"
        synced: bool
        match: bool
        chosen: bool
    }
    class Line {
        t: int | None  "ms"
        text: str
    }
    class Translation {
        status: pending | loading | ready | skipped | disabled | error
        language_code: str
        translations: list~str~
        romanized: list~str~ | None
        model: str
        debug: dict
    }
    NowPlaying --> Track
    TrackLyrics --> Track
    TrackLyrics --> Lyrics
    TrackLyrics --> Translation
    Lyrics --> "*" Line
    Lyrics --> "*" Step
    Step --> "*" Candidate
```

`/api/now` adds `server_time` to `NowPlaying`; `/api/lyrics`
returns a `TrackLyricsView`, as does each `/api/lyrics/events` event: a
`TrackLyrics` plus `done`. A `TrackLyrics` is also exactly what's written to
`cache/<track id>.json`, but only once its lyrics are `ready`. Files are written to
a temporary file and renamed into place, and one that can't be parsed counts as a
cache miss and is deleted.

### Server State

`lifespan()` builds one `Pipeline` with its `LyricsCache`, and the routes
talk only to it and the player. The pipeline decides when each stage runs; the
work itself stays in `lyrics.py` and `translate.py`, and only the cache touches
disk.

```mermaid
classDiagram
    class Pipeline {
        +cache: LyricsCache
        +view(track_id) TrackLyrics
        +playing(info)
        +track(track_id) Track
        +refetch(track_id)
        +ensure(track_id) TrackLyrics
        +retry_failed(track_id) bool
        -_lookup(track_id)
        -_check_custom(track_id)
        -_translate(track_id)
    }
    class LyricsCache {
        +get(track_id) TrackLyrics
        +load(track_id) TrackLyrics
        +put(track_id, entry)
        +save(track_id)
        +forget(track_id)
        +trim(size, keep)
    }
    class lyrics {
        <<module>>
        +fetch_custom()
        +fetch_lyrics()
    }
    class translate {
        <<module>>
        +translate_lines()
    }
    Pipeline --> LyricsCache : reads and writes entries
    Pipeline ..> lyrics : lookup stage
    Pipeline ..> translate : translation stage
```

The pipeline's state:

| Name         | Type                         | Holds                                                         |
|--------------|------------------------------|---------------------------------------------------------------|
| `cache`      | `LyricsCache`                | Recently used tracks' entries, mirroring the JSON cache       |
| `seen`       | `OrderedDict[str, Track]`    | Recent track metadata from `/api/now`, for lookups            |
| `_tasks`     | `dict[str, asyncio.Task]`    | The running stage per track, at most one; dropped when done   |
| `current_id` | `str \| None`                | The track last seen playing                                   |

Memory stays bounded for the 256 MB Fly VM: the cache and `seen` each keep the
`MAX_TRACKS` (300) most recently used tracks. An evicted entry whose lyrics
are ready reloads from disk on its next view; an unsaved one (`not_found`, `error`)
is looked up again. Entries with a running job are never evicted, since the job
writes into them.

Because this state lives in memory, the hosted app must run on exactly one machine
(`fly deploy --ha=false`).

## Workflows

### Playback Polling

The page asks `/api/now` every 500 ms. The server timestamps each sample, and the
page converts that to its own clock using `server_time`, so a phone whose clock
disagrees with the server still highlights on time. Between polls, `position()`
(`timing.js`) extrapolates from the last sample. Corrections under 250 ms are ignored to avoid
flicker. `tick()` schedules itself for the next line's timestamp rather than
running every frame, so a paused song costs nothing.

```mermaid
sequenceDiagram
    autonumber
    participant B as poll.js
    participant S as server.py
    participant P as Player
    participant Sp as Spotify

    loop every 500 ms while the page is visible
        B->>S: GET /api/now
        S->>P: now_playing()
        opt cache older than 2 s
            P->>Sp: GET /me/player/currently-playing
        end
        P-->>S: NowPlaying + sampled_at
        S->>S: pipeline.playing()
        opt a new track started
            S->>S: current_id = id, retry a failed stage
        end
        S-->>B: NowPlaying + server_time
        B->>B: rebase clock if off by over 250 ms
        opt track id changed
            B->>B: newTrack() → loadLyrics()
        end
        B->>B: render.tick(): highlight, schedule next tick at next line
    end
```

### Lyrics Lookup and Translation

When a track starts, the page opens an `EventSource` on `/api/lyrics/events`. The
request reaches `Pipeline.view()`, which creates the track's `TrackLyrics` and
starts the lookup stage (`_lookup`) as a background job. The stream sends the entry
at once, then checks it in memory every 250 ms and sends it again whenever it
changes, so the lookup steps and each status show up as they happen. Once `done`,
the page closes the stream and the server ends it.

A stream also ends after 10 minutes, when the client goes away, or when the server
shuts down (so shutdown doesn't wait on it). If the stream fails or ends early, the
page fetches `/api/lyrics` once a second later and then opens a new stream, so it
keeps updating about once a second even where streams never work. With `PASSWORD`
set, the browser sends its cached basic auth credentials on the stream like on any
same-origin request.

```mermaid
sequenceDiagram
    autonumber
    participant B as poll.js
    participant S as Pipeline
    participant C as LyricsCache
    participant L as lyrics.py
    participant T as translate.py

    B->>S: GET /api/lyrics/events?id=…
    S->>C: cached?
    alt cached
        C-->>S: TrackLyrics
        opt translation unfinished or empty
            S->>T: start _translate job
        end
    else not cached
        S->>S: TrackLyrics(lyrics=loading, translation=pending)
        S->>L: start _lookup job: fetch_custom, then fetch_lyrics
    end
    S-->>B: event: TrackLyrics, done=false

    Note over L: lrc-lyrics on GitHub, then LRCLIB: exact match and two searches at once
    L-->>S: Lyrics or None
    S->>C: save (lyrics ready)
    S->>T: translate_lines(texts) (up to 2 model calls)
    T-->>S: translations, romanized, model
    S->>C: save

    loop every 250 ms until done, in memory
        S->>S: view() changed?
        opt changed
            S-->>B: event: TrackLyrics (+ lookup steps)
            B->>B: render.render()
        end
    end
    B->>B: close the stream
```

The lookup chain, `lyrics.fetch_custom` and then `lyrics.fetch_lyrics`:

```mermaid
flowchart TD
    G["GET from lrc-lyrics on GitHub, in turn:<br/>lyrics/isrc/&lt;isrc&gt;.lrc<br/>lyrics/spotify/&lt;linked id&gt;.lrc<br/>lyrics/spotify/&lt;track id&gt;.lrc"]
    G -- "has timed lines" --> R1[synced]
    G -- "no file or an error" --> X["LRCLIB, all at once: /get (exact: title, artist,<br/>album, duration), /search by title and artist,<br/>/search by keywords"]
    X --> P["pool the results; drop any over 15 s off;<br/>rank: title and artist match, then timings,<br/>then closest length"]
    P -- best --> R2[synced, plain or instrumental]
    P -- none --> NF[None: status=not_found]
    X -. "nothing found and a query hit<br/>5xx after 6 tries" .-> ERR[raise: status=error]
```

A result matches when its cleaned title (no `feat.`, ` - Live`, `(Remastered)`)
equals the Spotify title, and the Spotify artist is its whole artist name or one of
the names in it (`A, B & C feat. D`). Each query's step keeps all its results as
`Candidate`s, which the lookup panel lists under a count line.

Translation sends only non-blank lines, numbered, in one prompt. A reply is
rejected if it isn't JSON, has the wrong number of lines, or is all blank; one
retry follows, and every attempt is recorded for the debugging panel.

The lookup steps and translation attempts are always kept in the entry, but the page
only shows the lookup panel and the translation debugging panel when the server runs
with `DEBUG=1`; it reads that once from `/api/config` as it loads.

### Status Lifecycle

`TrackLyrics.lyrics.status`:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> loading
    loading --> ready
    loading --> not_found
    loading --> error
    error --> loading : retry when the track starts again
```

`TrackLyrics.translation.status`, which starts once the lyrics are `ready` (or is
`skipped` if they aren't):

```mermaid
stateDiagram-v2
    direction LR
    [*] --> pending
    pending --> loading
    pending --> skipped : instrumental, no text or lyrics failed
    pending --> disabled : no OpenRouter key
    loading --> ready
    loading --> error
    error --> pending : retry
```

`↻ Refetch` cancels any running job and deletes the entry and its cache file, so
the page's new stream starts over.

When a song starts and its lyrics are already saved, `Pipeline.playing()` starts
`_check_custom` in the background, unless another job for the song is running. If
lrc-lyrics has a file whose lines differ from the saved ones, it replaces them and the
song is translated again. `done` stays false during the check, so the page's stream
picks up the change.

### Deployment

```mermaid
flowchart LR
    PR[pull request or push to main] --> CI["lint.yml: black, isort, mypy<br/>test.yml: pytest"]
    Rel[published release] --> D[deploy.yml]
    D --> CI2[lint + test] --> F[flyctl deploy --remote-only]
    F --> M["Fly machine<br/>shared-cpu-1x, 256 MB<br/>auto stop / start"]
    M --- V[("volume lyrics_cache<br/>mounted at /data")]
```

## Testing

`tests/conftest.py` configures the server with mock-mode `Settings` and a
temporary cache folder, so a local `.env` never affects tests; a test changes a
setting by swapping in a modified copy. Pipeline tests build a fresh `Pipeline`
and cache folder each; server tests use FastAPI's `TestClient` against the mock
player; lyrics and translation tests pass in an `httpx.AsyncClient` with an
`httpx.MockTransport`, so they never reach the network. The front end's pure
modules have `node:test` tests in `tests/js/`, which `tests/test_frontend.py` runs
under pytest with the `node` already on GitHub's runners (no packages); it's skipped
where `node` isn't installed.
