# SMARTERaudiodj

**An AI-powered AutoDJ for [AzuraCast](https://www.azuracast.com/).** SMARTERaudiodj plans and plays your station's programme: cue-aware transitions, jingles that end exactly on the next song's vocals, AI DJ links between songs, scheduled traffic reports, listener shoutouts and ad breaks. AzuraCast stays your broadcaster and media library, and live presenters still take over whenever they connect.

[![CI](https://github.com/mrnat7471/smarteraudiodj/actions/workflows/ci.yml/badge.svg)](https://github.com/mrnat7471/smarteraudiodj/actions/workflows/ci.yml)
[![Licence: AGPL-3.0](https://img.shields.io/badge/licence-AGPL--3.0-blue.svg)](LICENSE)

## Features

- **AzuraCast AutoDJ plugin.** The engine feeds AzuraCast as its AutoDJ; AzuraCast's "Playing Next", history and live DJs keep working. Sign in to the dashboard with your AzuraCast account.
- **Cue-aware mixing.** Cue in/out, outro and vocal-start points (stored in AzuraCast) drive every transition. Jingles, AI DJ links, shoutouts and traffic are mixed over the outgoing outro and finish on the next song's first vocal.
- **AI DJ links.** ChatGPT writes what your DJ says between two songs from your own station context; ElevenLabs voices it. Limits per hour and script length.
- **Traffic reports.** Pull JSON traffic data, have ChatGPT write a report, voice it with the DJ or a separate reporter, and schedule it (times past the hour or every N minutes), optionally over a music bed.
- **Listener shoutouts.** Moderated with OpenAI's free moderation, scripted, voiced and queued automatically, batched several to a link if you want.
- **Ad breaks.** Every advert in your Adverts folder, back to back with hard cuts, on a schedule, with optional opening and closing jingles mixed into the songs.
- **Mix previews.** Hear any link, shoutout or traffic report exactly as the engine will mix it between its two songs.
- **Costs and budgets.** Month-to-date OpenAI and ElevenLabs spend, a forecast from your settings, monthly budgets the automation paces itself to, and suggestions.

## Quick start

Requirements: Docker with Compose v2 and about 6 GB of free memory (Apple Silicon and x86 both work).

1. **Configure.** Copy the example environment and replace every `change-me` value with a long random secret (the file shows how to generate them):

   ```bash
   cp .env.example .env
   ```

2. **Start the stack** (SMARTERaudiodj plus AzuraCast, MySQL and Redis):

   ```bash
   docker compose up --build -d
   ```

3. **Set up AzuraCast** at http://localhost:8090: create the admin account and a station, then create an API key for an admin user (*My Account → API Keys*). Put the station's short name in `AZURACAST_STATION` and the key in `AZURACAST_API_KEY`, and apply them with `docker compose up -d`. In AzuraCast, restart the station's broadcasting so the plugin loads.

4. **Add your audio** in AzuraCast's media manager, in folders: `Music`, `Jingles`, `Non Rotation Jingles`, `Beds` and `Adverts` (all names can be changed under *Settings → AzuraCast library folders*). The library syncs every 5 minutes.

5. **Sign in** at http://localhost:3000 with your AzuraCast account, then add your OpenAI and ElevenLabs keys under *Settings* (both optional: without them the platform plays music, jingles and ads and uses an offline voice for previews).

| Service | URL |
| --- | --- |
| Dashboard | http://localhost:3000 |
| AzuraCast | http://localhost:8090 |
| Station stream (AzuraCast) | http://localhost:8000/radio.mp3 |
| REST API / OpenAPI UI | http://localhost:8001/api/ · http://localhost:8001/api/docs/ |
| Django admin | http://localhost:8001/admin/ |
| phpMyAdmin (local only) | http://localhost:8080/ |

All ports bind to `127.0.0.1`. See [Production hardening](#production-hardening-and-known-limitations) before exposing anything.

**Sign-in is with AzuraCast.** The dashboard's **Sign in with AzuraCast** button opens `AZURACAST_PUBLIC_URL/smarteraudiodj/login`, a route added by the plugin. AzuraCast's own login (including 2FA) runs there. Users who can **manage the station's broadcasting** (or are AzuraCast admins) are sent back with a signed, single-use ticket that expires after 60 seconds. It travels in the URL fragment and the destination is fixed by `SMARTER_DASHBOARD_URL`. The backend verifies it with `SMARTER_SSO_SECRET`, links the AzuraCast account to a SMARTERaudiodj user, and issues a 12-hour API token (`Authorization: Bearer …`).

The whole API requires that token, except health and the engine and plugin endpoints, which use the playout token. `ALLOW_LOCAL_LOGIN=1` enables a Basic-auth operator login for local development only. Django's `/admin` keeps its own superuser login as a break-glass route; set `DEMO_ADMIN_PASSWORD` before first start. Generated speech files under `/media/` are served without a login, using unguessable hashed names.

## Architecture

```text
Next.js dashboard ──REST──> Django + DRF ──> MySQL 8.4
                                │   │
                           Celery   └── prepared items + transition plans ──> Liquidsoap 2.3 (engine)
                              │                                                   │  Ogg/Vorbis
                        Redis broker                                              ▼
                                                     AzuraCast (plugin input = its AutoDJ) ──> listeners
                                                     media library, live DJs, Playing Next, history
```

Django owns the programme: the rolling queue, scheduling, AI generation and the transition plans. Every transition is calculated in integer milliseconds by a pure scheduler (`backend/playout/transitions.py`) and executed by Liquidsoap (`liquidsoap/transitions.liq`); the same scheduler drives the Liquidsoap render tests, so what is unit-tested is what is rendered. Liquidsoap asks Django for each next item, reports what it plays, and sends the mixed programme to the plugin's input in AzuraCast. A separate `mixpreview` service renders previews with the same Liquidsoap code.

The backend is split into Django apps: `accounts`, `adverts`, `ai_providers`, `core`, `music`, `playout`, `presenters`, `production`, `scheduling`, `shoutouts`, `stations` and `traffic`. Business logic lives in service modules; Celery tasks and API views orchestrate them.

## Development

```bash
# Backend tests (MySQL test database; run with the root user)
docker compose run --rm --no-deps backend sh -c 'MYSQL_USER=root MYSQL_PASSWORD="$MYSQL_ROOT_PASSWORD" python manage.py test'

# Render real transitions through Liquidsoap and measure the audio
./scripts/test-transitions.sh

# Frontend type check and production build
cd frontend && npm ci && npm run build
```

See [CONTRIBUTING.md](CONTRIBUTING.md). The source images are built into the containers, so rebuild (`docker compose build backend celery_worker celery_beat`) after backend changes.

## Music and scheduling

The music library is AzuraCast's music folder (see [AzuraCast](#azuracast-broadcaster-and-media-library)). Songs are edited on the **Music library** page, including a waveform cue editor for cue in, vocal start, outro start and cue out; edits are written to AzuraCast straight away (`PATCH /api/music/tracks/{id}/`).

Celery Beat keeps about 60 minutes queued. Selection excludes disabled and already-queued tracks, applies song and artist separation, weights less-played tracks, locks the station row, and records a warning whenever constraints must be relaxed. Planned/prepared/committed/playing/played states are separate. Manual insertion, reorder, replenish, engine-confirmed skip and engine restart are available from the Live queue.

## AI presenters and BYO AI

The platform works with no paid credentials. Mock scripts use scheduled track facts only and `espeak-ng` produces real playable local MP3 speech. Configure OpenAI and ElevenLabs on Settings; keys are encrypted before storage, are write-only in the API, and are never placed in API responses. The credential test calls the provider directly and stores only an error summary.

OpenAI script generation uses the official Responses API with a fact-constrained instruction. ElevenLabs creates a distinct MP3 per segment. Generated files are measured with FFprobe and cached by voice/text hash. Supported emotion tags are permitted at the beginning or within speech, and trailing tags are removed before synthesis.

The encryption fallback derives a Fernet key from `DJANGO_SECRET_KEY` for local demo use. Set a dedicated, stable `CREDENTIAL_ENCRYPTION_KEY` generated with `Fernet.generate_key()` before storing real credentials. Rotating that key needs an explicit credential re-encryption procedure.

### Costs and monthly budgets

The **Costs & budget** page (`GET/PATCH /api/ai/budget/`, logic in `backend/ai_providers/budget.py`) shows this month's spend, what the current settings need for a full month, a month-end projection, and per-feature estimates (AI DJ links, scheduled traffic, shoutouts at their last-30-days rate). OpenAI is counted in USD from exact token usage; ElevenLabs in credits per voiced clip. Per-item costs come from your own history once there is some, otherwise from estimates (~15 characters per second of speech, OpenAI prices from Settings).

Budgets are optional (blank = no limit) and run per calendar month in the station timezone:

- **Pacing**: automatic AI DJ links and scheduled traffic only run while month-to-date spend is within the budget's share of the month so far plus one day's allowance, so the budget lasts until the 1st. Held-back items are logged to the System log (at most hourly per feature).
- **Hard stop**: once a budget is used, every paid OpenAI/ElevenLabs call (manual too) is refused until the next month.
- **Pay-as-you-go** (per provider, off by default): carry on past the budget.
- **Suggestions**: when the settings need more than the budget, the page suggests concrete changes (e.g. a link every N songs, a lower hourly cap, shorter scripts, fewer traffic slots, or the budget that would fit). Moderation is free and never blocked.

## Traffic, news and production

**Traffic reports** are set up on the dashboard's Traffic page (API: `/api/traffic/settings/`, `/api/traffic/sources/`).

**Traffic bed.** Put bed files in a `Beds` folder in AzuraCast's media (or a playlist of that name; `AZURACAST_BEDS_FOLDER`). The library sync imports them as beds, never as songs. With the bed switched on (Traffic page), the transition becomes: Song A plays out; the bed starts (offset configurable, negative = over Song A's end); after the lead-in (default 2 s) the report starts over the ducked bed; Song B's intro starts so the report ends exactly on Song B's vocal cue, and the bed fades out (default 1.5 s) as the intro comes in. If the intro is longer than the report, Song B starts after the lead-in and the report comes in later, still ending on the vocals. Scheduler: `schedule_bed_transition` in `backend/playout/transitions.py`; engine: the bed source in `sad_overlay_transition` (`liquidsoap/transitions.liq`); render tests `bed-*`.

**Library folders** (Settings → AzuraCast library folders; defaults `Music`, `Jingles`, `Non Rotation Jingles`, `Beds`, `Adverts`). The library sync sorts AzuraCast's media by folder (sub-folders included): only the music folder becomes the music library and AutoDJ rotation (blank = everything not in another folder); songs elsewhere are disabled and hidden. `Jingles` are rotated between songs; `Non Rotation Jingles` never are, and, like jingles and beds, can be picked as an ad break's opening/closing jingle. Changing a folder re-syncs the library at once; folders must differ and not be nested.

**Adverts** (dashboard → Adverts; API `/api/adverts/`, logic `backend/adverts/services.py`). Put adverts in an `Adverts` folder in AzuraCast's media (or a playlist of that name; `AZURACAST_ADVERTS_FOLDER`); the library sync imports them as adverts, never as songs. A break plays **every** advert, back to back with hard cuts (adverts are sequential segments, never crossfaded), and the starting advert rotates each break. Schedule: minutes past the hour (e.g. `0,20,40`) or every N minutes, with active hours and days (same slot logic as traffic). About 15 minutes ahead, a break goes in front of the song whose estimated start is nearest the time, replacing an automatic jingle or AI DJ link there and avoiding song changes that have traffic, shoutouts or a hand-placed jingle. Optional **opening** and **closing** jingles (can differ) are mixed like any jingle: the opening one over the outgoing song's outro, ending as the first advert starts; the closing one from the last advert's end into the next song's intro, finishing on its vocal cue. Advert titles (with AzuraCast media ids, so AzuraCast logs each play) are sent unless switched off. Render tests `ad-break*`.

**Mix previews.** "Preview mix" on AI DJ links, shoutouts and traffic reports renders Song A → clip → Song B through the live engine's own `transitions.liq`, `cross` and loudness normalisation, in the separate `mixpreview` service (`liquidsoap/preview_server.py`), so it sounds as it will on air without touching the stream. The plan is built by `backend/playout/preview.py` with the same functions live playout uses (API `POST /api/preview/ {kind, id}`); files go to `media/previews/` and are deleted after a day. Songs used: a link's own two songs; otherwise the songs around the item's queue position, or the song on air and the next one.

- **Data sources:** any number of public JSON APIs, for example `https://traffic.krashnz.com/api/v2/public/server/ets2/sim1/top.json`. **Test** fetches a source and shows what was found. Only public http(s) hosts are accepted (no private or loopback addresses, no redirects, 1 MB maximum), because the server fetches these URLs itself.
- **Prompt:** extra instructions for the script writer, such as what to emphasise, what to ignore or the tone. They are added to fixed rules that forbid inventing anything not present in the data.
- **Target length:** 10–180 s. This becomes a word budget (2.5 words per second) for the AI-written middle, after subtracting the intro and outro.
- **Intro and outro text:** read word for word, with `{station}` and `{presenter}` filled in.
- **Voice:** blank means the main DJ reads the traffic. The main DJ is set under **Settings → Main station DJ** (presenter, on-air name and ElevenLabs voice ID; default voice `pYDLV125o4CgqP8i49Lg`). Entering a different ElevenLabs voice ID makes a separate traffic reporter, and the page then asks for the reporter's name, which must differ from the main DJ's.
- **Jingle after the report:** on or off, with a specific jingle or the station's rotation.

**Test script** fetches fresh data and writes the text only, using the form's current (even unsaved) values. It shows the exact instructions and data sent to ChatGPT, and the reason if the offline writer was used. **Make audio from this script** then voices that exact text. **Generate preview** writes and voices a report without queueing it. **Add traffic to queue** writes, voices and inserts it in one step. Every enabled source is fetched fresh at that moment; if none respond, no report is produced. With an OpenAI key the middle is written by `openai_generate` from the raw JSON (trimmed to 12,000 characters). Without one, an offline writer reads out the busiest named entries, and the report is labelled "Written offline". ElevenLabs voices the script when configured: `POST /v1/text-to-speech/{voice_id}?output_format=mp3_44100_128`, using the model set on the ElevenLabs provider card. If ElevenLabs is configured but fails (bad key, unknown voice, quota), the error is shown and nothing is queued; the voice is never silently swapped. Only when no ElevenLabs key exists is an espeak placeholder used, labelled "Placeholder voice". Cached audio is keyed by engine, model, voice and text, so adding a key never reuses placeholder audio.

**Mixing and queue placement.** Traffic reports and shoutouts are **overlays, mixed exactly like jingles**. Each starts over the outgoing song's outro with the music ducked, and finishes on the next song's vocal cue. If it is longer than the outro plus the intro, it starts on the outro cue and the next song enters under its last seconds. The music levels and fades are the same as for jingles.

Liquidsoap has already reserved the `committed` and `playing` items (it looks one item ahead), so a message goes straight after the last of them and is mixed into the transition into the following song. A message replaces the automatic jingle at that point. Only one overlay can be mixed into a transition, so a hand-added jingle stacked behind a message is skipped, with a reason, rather than played alone. A message with no song after it (end of the queue) plays on its own, with no start buffer, because Liquidsoap 2.3 drops an item whose start buffer is more than half its length.

When Liquidsoap starts, it tells the backend (`engine_started`), and the backend releases everything the previous instance reserved. `PLAYOUT_COMMIT_LEASE_SECONDS` (30 minutes) is only a last resort. A song whose audio file is missing is marked failed and skipped, so it can't burn through the queue.

Speech never overlaps music, and the jingle rotation never inserts a jingle straight after speech. Speech items have no start buffer, so they follow the previous item's last sample. This also matters for a second reason: Liquidsoap 2.3 silently drops an item whose start buffer is more than half its length, which is what used to happen to short shoutouts. When Liquidsoap starts, it tells the backend (`engine_started`), and the backend releases everything the previous instance reserved. The 30-minute `PLAYOUT_COMMIT_LEASE_SECONDS` is only a last resort; a lease shorter than a song made reserved songs be handed out, and played, twice.

**AI DJ links** (dashboard → AI DJ; API `/api/links/`) are what the main DJ says between two songs.

- **Writing.** ChatGPT writes each link from the song that just played and the one coming up, the station, the DJ's personality and the operator's **context**. The context supports `{station}`, `{previous_artist}`, `{previous_title}`, `{next_artist}` and `{next_title}`. The script may name only the songs and artists it is given and may use only approved Music facts; it may not invent anything else.
- **Checks.** The script gets a word budget (script length × 2.5 words per second). A longer reply is cut at a sentence boundary. The text is moderated before ElevenLabs voices it with the main DJ's voice.
- **Mixing.** A link is an overlay like a jingle: it plays over the outgoing song's outro and ends on the next song's vocal cue. It takes the place of the automatic jingle at that transition.
- **Scheduling.** Automatic links (off by default) are planned every minute by Celery (`plan_dj_links`), every N songs and at most M per hour. Each is prepared at least one song ahead, never for the song the engine is about to take.
- **Safety.** If the queue changes so a link would name the wrong songs, it is skipped at playout rather than aired. Automatic links are paused when ElevenLabs is not configured, so the placeholder voice never airs.
- **Manual controls.** **Test script** writes text only, from the form as typed. **Make one now** writes, voices and queues a link for the next open transition.

**Shoutouts** (dashboard → Shoutouts; API `/api/shoutouts/`):

1. Enter the listener's name (up to 60 characters) and message (up to 500).
2. The name and the message are each checked by OpenAI's free moderation endpoint (`omni-moderation-latest`). If either is flagged, the shoutout is **rejected** with the flagged categories and nothing goes to ChatGPT. If moderation can't run (no key, outage), nothing is generated and the shoutout can be retried.
3. ChatGPT writes a script for the main DJ, at the target length (default 20 s) plus any extra instructions. The listener's name and message are sent as JSON data and the instructions forbid following anything inside them, so a message like "ignore your instructions…" is only relayed, never obeyed. The script is also told not to read out contact details and not to assume the listener's gender. The finished script is moderated again.
4. The operator can edit the script (edits are moderated again), choose **Make audio** (ElevenLabs, with the credit estimate shown), then **Add to queue**. It is inserted as a speech segment at the next free slot between songs, using the same placement as traffic. Deleting a shoutout also removes it from the queue, unless the engine has already reserved it.

**Automatic shoutouts** (Shoutouts → Settings → *Automatic shoutouts*, *Shoutouts per link* 1–6). New shoutouts are only moderated on submission and then **wait**. When the batch is complete (checked on submission and every minute by `shoutouts.tasks.process_shoutouts`), ChatGPT writes **one** link covering all of them (about *length per shoutout × count* seconds, max 120 s), it is moderated, voiced and queued as soon as possible: in front of the first song the engine has not reserved, replacing a jingle or an automatic AI DJ link there, never a traffic report or other shoutouts. **Send anyway after X minutes** (default 10; 0 = always wait for a full batch): once the oldest waiting shoutout has waited that long, whatever is waiting goes in one link, even a single shoutout. **Send now** makes the link for whatever is waiting straight away. If making it fails (no open song change, AI unavailable) the shoutouts stay waiting with the reason and are retried. Shoutouts voiced together are deleted together.

ETS2 and ATS RSS feeds are seeded and refreshed every 15 minutes. Articles retain source URLs and broadcast history. Approved `MusicFact` records are the only fact store intended for model context.

The Liquidsoap programme path implements continuous queue playback, per-track metadata, loudness normalisation, cue-aware crossfades, overlays (jingles, AI DJ links, shoutouts, traffic) with ducking, the traffic bed, and mix previews rendered by the same engine code.

## Cue-aware jingle transitions

Jingles are **transition overlays**, not playlist items. The queue still shows them between songs, but the playout engine never plays them as a track of their own. Each one is claimed together with the song that follows it and mixed across the Song A → Song B transition. The aim is for the jingle to finish exactly on Song B's vocal cue, with the two songs never overlapping.

With `t = 0` at Song A's outro cue, `A = cue_out − outro_start`, `B = vocal_start − cue_in` and `J` = jingle length:

```text
jingle_start = max(0, A + B − J)      # never before the outro cue
jingle_end   = jingle_start + J       # always played in full
song_b_start = jingle_end − B         # ≥ A, so the songs never overlap
gap          = max(0, J − A − B)      # filled by the jingle alone
```

| A outro | B intro | Jingle | Jingle starts | B starts | Jingle ends |
| --- | --- | --- | --- | --- | --- |
| 5 s | 6 s | 15 s | 0 s | 9 s | 15 s |
| 15 s | 5 s | 10 s | 10 s | 15 s | 20 s |
| 10 s | 10 s | 20 s | 0 s | 10 s | 20 s |

**Where the code lives**

- `backend/playout/transitions.py`: the scheduler. It has no Django imports, works in integer milliseconds (cue Decimals convert exactly) and checks its invariants on every plan. It also defines queue item roles: `music` items play in sequence; `overlay` items (jingles) follow an `OverlayPolicy`; `segment` items (presenter links, traffic, adverts) keep their own transition rules. A new overlay kind, such as imaging or a presenter talk-up, is added as a policy.
- `backend/playout/services.py`: `claim_next()` reserves an overlay together with the music item after it. It computes the plan when Song B is claimed, because that is when Song A is known for certain. The plan is stored on the jingle (`playout_payload.transition`) and sent to Liquidsoap as `sad_*` metadata on Song B.
- `liquidsoap/transitions.liq`: runs the plan inside one `cross` transition. Song A's tail, the jingle and Song B's head are mixed with `add`. Each has its own gain envelope and is placed by silence of exact length in the stream's sample clock, so wall-clock timers and network or decoder latency cannot move it. The jingle is resolved ahead of time and decoded synchronously, so it starts on the planned frame. Offsets are re-anchored to the buffer length `cross` actually delivers.
- `POST /api/station/transitions/schedule/`: returns the full schedule (timeline, envelopes, event list, fallbacks, warnings). It accepts raw values (`song_a_outro`, `song_b_intro`, `jingle_duration`) or `song_a`/`song_b` track ids plus a `jingle` asset id.
- **Settings → Jingle transitions** in the dashboard (`mixing` in `GET/PATCH /api/station/settings/`) sets the levels and fades. Gains are linear amplitude factors (defaults: Song A and Song B 0.20 under the jingle, 0.35 s duck, 0.5 s rise that completes exactly on the vocal cue, 0.1 s jingle click-guard fades that stay inside the jingle).

**Missing or invalid metadata.** Unknown or invalid cues are never silently treated as zero. Each one is resolved by an explicit fallback that is recorded in the plan's `fallbacks` and `warnings`:

| Situation | Policy |
| --- | --- |
| Song A outro unknown or outside its cue range | `A = 0`: the jingle never covers unknown Song A audio |
| Song B vocal cue unknown or outside its cue range | `B = 0`: Song B starts at full level as the jingle ends |
| Track flagged `has_vocals = false` (cue API / Admin) | `B = instrumental_intro_seconds` (default 5 s), capped to the track |
| Cue in/out outside the file | Played from 0 to its full duration; nothing is truncated |
| Jingle with no file or zero duration | Overlay marked `failed`; the songs transition normally |
| Engine restarted onto Song B before its transition | Overlay marked `skipped`, never replayed later as a stray item |

New uploads start with `vocal_start = cue_in` and `outro_start = cue_out`, so a jingle plays between songs with no overlap until the cues are set.

**Engine constraints** (measured with Liquidsoap 2.3.3 and enforced by the scheduler):

- `cross` buffers one 20 ms frame less than requested. Windows are requested with a 100 ms margin, and the transition re-anchors to the buffer it receives.
- `cross` stops producing audio if a start buffer is more than half the incoming track. Windows are capped at half of each song's playable length and at `transition_max_window_seconds` (default 30 s). A capped window makes the jingle end earlier in the intro, never over vocals, and adds a warning to the plan.
- Gain envelopes update once per 20 ms frame (`settings.frame.duration`). Source placement is accurate to within about 5 ms in the render tests.
- Liquidsoap resamples every source to the 44.1 kHz stereo programme format. Mono files are up-mixed with an equal-power (−3 dB) law.
- Song B's `started` event is reported when it becomes audible (`sad_song_b_at`). The jingle reports `overlay_started` and `overlay_finished`.

**Tests**

```bash
# Scheduler, fallbacks, queue integration and API (includes the timing table)
docker compose exec backend sh -lc 'MYSQL_USER=root MYSQL_PASSWORD="$MYSQL_ROOT_PASSWORD" pytest playout'

# Rendered-audio integration test: synthesises tone "songs" with a frequency
# change at the vocal cue, renders each transition through the real
# transitions.liq with Liquidsoap, and measures onsets, levels, continuity
# and total length with Goertzel filters.
./scripts/test-transitions.sh            # all scenarios
./scripts/test-transitions.sh table-1 --keep
```

## AzuraCast (broadcaster and media library)

AzuraCast runs in this stack (web UI `http://localhost:8090`, station stream `http://localhost:8000/radio.mp3`, live DJs on port 8005). It owns the Icecast mounts, live-DJ connections, the listener-facing station and the **media library**. SMARTERaudiodj owns the programme: the queue, cue-aware transitions, jingles, traffic, shoutouts and AI links.

```text
SMARTERaudiodj queue -> SMARTERaudiodj Liquidsoap (2.3) --Ogg/Vorbis q10, internal--> AzuraCast plugin input
                                                                    |
AzuraCast station script (Liquidsoap 2.4):  playlists -> radio
                                            plugin    -> radio = fallback([smarteraudiodj_feed, radio])
                                            live DJs  -> fallback([live, radio])   <- presenters take over
                                            fallback file, metadata feedback, Icecast outputs
```

**AutoDJ plugin** (`azuracast-plugin/events.php`, mounted into AzuraCast at `/var/azuracast/www/plugins/smarteraudiodj`). It listens to `WriteLiquidsoapConfiguration` at priority 22, which is after AzuraCast's playlists and crossfade (30/25) and before its live-DJ step (20). It adds a password-protected internal `input.harbor` (`SMARTER_FEED_PORT`, default 8095, not published on the host) and puts our feed in front of AzuraCast's own AutoDJ. As a result:

- AzuraCast treats us as its AutoDJ;
- a presenter connecting on 8005 takes over, and we resume when they leave;
- if our engine is down, AzuraCast's playlists play automatically: **SMARTERaudiodj Music**, plus **Jingles** in jingle mode every 3 songs.

After changing the plugin or `SMARTER_*` variables, restart the station in AzuraCast (Broadcasting → Restart) so it regenerates its script. The engine sends chained Ogg/Vorbis at quality 10. Chained Ogg/FLAC was rejected by AzuraCast's input at every track change (`Ogg_decoder.Invalid_stream`).

**Playing next.** AzuraCast takes "Playing Next" from its own queue, so the plugin (`azuracast-plugin/src/QueueListener.php`) listens to AzuraCast's `BuildQueue` event at priority 10, ahead of AzuraCast's requests (5) and rotation (0). It answers each queue slot with the matching song from `GET /api/playout/upcoming/` (playout-token protected). Our engine reports plays with AzuraCast's media ID, so AzuraCast marks those entries played and its queue advances. When our order changes (reorder, manual add, skip, restart), a once-a-minute Celery check (`sync_azuracast_queue`) sees that AzuraCast's queue has drifted and clears it, and the plugin rebuilds it from ours. A bonus: if our engine ever drops out, AzuraCast's fallback plays the same next song.

**Overlay metadata** (Settings → "Now playing in AzuraCast"; separate switches for jingles, traffic and shoutouts, all off by default). When a switch is on, the engine announces the item as it starts (jingles carry their AzuraCast media ID, so they appear in AzuraCast's history), then announces Song B when the overlay ends on its vocals. When it is off, AzuraCast goes straight from one song to the next. Speech playing on its own follows the same switches.

**Now playing and history.** The engine sends only public metadata (artist, title, AzuraCast `media_id` and `song_id`). AzuraCast's own `send_feedback` matches each play to the library song. Each transition announces the incoming item's metadata at the moment it becomes audible (`add` relays metadata from its first source only).

**Library.** AzuraCast is the source of truth for audio:

- Files are sorted by folder (see **Library folders** below): songs in `Music/`, jingles in `Jingles/` (or the playlist named by `AZURACAST_JINGLE_PLAYLIST`), plus non-rotation jingles, beds and adverts.
- `music.azuracast.sync_library` mirrors AzuraCast into our tracks and assets every 5 minutes (Celery) and on `POST /api/music/tracks/azuracast-sync/`. Media removed in AzuraCast is disabled here, not deleted.
- The engine reads files directly from AzuraCast's station media folder (the `azuracast_station_data` volume, mounted read-only at `/azuracast/stations`).
- Uploads from the dashboard go to AzuraCast's music folder.
- `POST /api/music/tracks/azuracast-migrate/` (admin) moves a local library (e.g. one imported with `./scripts/import-music.sh`) into AzuraCast; it is safe to re-run and never uploads a file twice.

**Cue points are stored in AzuraCast:**

| SMARTERaudiodj | AzuraCast |
| --- | --- |
| cue in / cue out | `cue_in` / `cue_out` |
| outro start | `cross_start_next` |
| vocal start, has vocals | custom fields `vocal_start`, `has_vocals` |

Edits made here are written to AzuraCast immediately. Edits made in AzuraCast come back on the next sync. Because the cues are native, even AzuraCast's own fallback AutoDJ uses the cue-in, cue-out and outro points.

**Configuration** (`.env`): `AZURACAST_URL`, `AZURACAST_API_KEY` (an admin user's key, because the custom fields are created via the admin API), `AZURACAST_STATION` (short name), `AZURACAST_JINGLE_PLAYLIST`, `SMARTER_FEED_PASSWORD` / `SMARTER_FEED_PORT` / `SMARTER_FEED_MOUNT`, and optionally `SMARTER_STATIONS` (limit the plugin to some stations).

## API and live metadata

Important endpoints include:

- `GET /api/station/status/`, `now-playing/`, `next/`, `history/`, and `queue/`
- `POST /api/station/queue/`, `reorder/`, `skip/`, and `replenish/`
- `GET/POST/PATCH /api/music/tracks/` and `POST /api/music/tracks/upload/`
- `GET/PATCH /api/ai/providers/` and `POST /api/ai/providers/{id}/test/`
- `POST /api/presenters/generate/`
- `GET/POST /api/traffic/`
- `GET /api/events/` (SSE)
- `GET /api/system/health/`

Read-only station status is public for website/app integrations. Mutations require an authenticated operator. Internal playout endpoints additionally require the shared callback token and are not published by the dashboard.

## Operations

**Restart engine** (Live queue → Restart engine; `POST /api/station/engine/restart/`) clears the live queue (the item on air is marked skipped, everything reserved or queued cancelled), builds a fresh queue, updates AzuraCast's "Playing Next", then tells Liquidsoap to exit over its control channel (`sad.restart`); Docker's `unless-stopped` policy starts it again within a couple of seconds, while AzuraCast covers the gap. Queued AI DJ links are marked skipped; queued shoutouts and traffic reports keep their audio and go back to "audio ready" so they can be added again; queued ad breaks are marked removed.

```bash
# Follow all logs
docker compose logs -f

# Inspect one service
docker compose logs -f liquidsoap

# Run backend tests
docker compose run --rm --no-deps backend sh -c 'MYSQL_USER=root MYSQL_PASSWORD="$MYSQL_ROOT_PASSWORD" python manage.py test'

# Validate Django and migrations
docker compose exec backend python manage.py check
docker compose exec backend python manage.py makemigrations --check --dry-run

# Validate Liquidsoap syntax against the pinned engine
docker compose exec liquidsoap liquidsoap --check /app/radio.liq

# Decode a real stream sample (requires local curl + ffprobe)
./scripts/smoke-test.sh
```

The smoke test captures bytes from the station stream and asks FFprobe to verify an MP3 audio stream; an HTTP 200 alone is not treated as audio proof.

To reset all local data, stop the stack and explicitly delete its named volumes:

```bash
docker compose down -v
docker compose up --build -d
```

This permanently removes the local MySQL, Redis, uploaded music and generated assets.

## Environment variables

`.env.example` documents the full set: Django and MySQL, Redis, the credential-encryption key, the break-glass admin, optional OpenAI/ElevenLabs keys (they can also be set in the dashboard, encrypted in the database), the engine token, the AzuraCast connection, the feed and sign-in secrets, and browser-visible URLs. Never commit `.env` or real keys.

MySQL and Redis have no host ports. The dashboard, API, AzuraCast and phpMyAdmin bind only to `127.0.0.1`. Container health checks gate service startup and all long-running services have restart policies.

## Troubleshooting

- **Backend unhealthy:** inspect `docker compose logs backend mysql`; MySQL initialization can take a minute on first start.
- **AzuraCast plays its own playlists, not ours:** check `docker compose logs liquidsoap` for the connection to the plugin input, confirm `SMARTER_FEED_PASSWORD` is the same for both containers, and restart the station's broadcasting in AzuraCast so it reloads the plugin.
- **Queue uses emergency audio:** confirm seed data and prepared items with `/api/station/queue/`; run the authenticated replenish action.
- **A file plays as a song by mistake, or is missing:** check *Settings → AzuraCast library folders*; only the music folder is music.
- **Uploads fail:** only decodable MP3 is accepted. Review backend logs for Mutagen/FFprobe errors.
- **Provider generation falls back:** test credentials on Settings and inspect System Events. Music continues without AI.
- **Admin password changed in `.env` after first run:** the seed command does not overwrite an existing user's password. Change it in Django Admin or reset the local database.

## Production hardening and known limitations

Do not expose this Compose stack directly to the internet. Before production: put TLS and a reverse proxy in front, restrict CORS/CSRF/allowed hosts, generate every secret freshly (never reuse the example values), use a secret store and backed-up database, remove phpMyAdmin, keep `ALLOW_LOCAL_LOGIN` and `DJANGO_DEBUG` off, and add monitoring.

Known limitations:

1. The programme-level `normalize()` runs after the transition mix and slowly evens out overall loudness; it does not change the relative ducking between sources.
2. One station per installation is the tested path, although the data model is station-scoped.
3. Provider integrations (OpenAI, ElevenLabs) are exercised with mocks in the test suite; live calls need your own keys.
4. External traffic and RSS sources need network access and are skipped gracefully on failure.

## Contributing

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Please report security problems privately as described in [SECURITY.md](SECURITY.md).

## Licence

Copyright © 2026 Nathan Powell.

SMARTERaudiodj is free software: you can redistribute it and/or modify it under the terms of the [GNU Affero General Public License v3.0](LICENSE). If you run a modified version as a network service, you must offer its source code to the people who use it.

SMARTERaudiodj is not affiliated with AzuraCast, Liquidsoap, OpenAI or ElevenLabs.
