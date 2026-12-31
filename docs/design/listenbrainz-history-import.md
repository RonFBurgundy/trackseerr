# ListenBrainz history import

Status: shipped to dev 2026-12-31. User guide: docs/LISTENING_HISTORY.md#plays-from-navidrome-and-other-players.

## Goal

Plays scrobbled to ListenBrainz from anywhere (Navidrome, phones, other players) land in TrackSeerr's play log
(`user_listens`) and count exactly like Plex plays: one play, one row, whatever the source. The taste map (All time,
Lifetime, Timeline, seasons), Discover, picks and mixes then reflect Navidrome listening, and a user on both Plex and
Navidrome gets both, evenly, with nothing counted twice.

## Why the current setup falls short

- Navidrome plays never reach `user_listens`: the Subsonic API has no play history, so there is nothing to poll.
- ListenBrainz only enters through top-artist stats (`listenbrainz_user_stats.py`), blended by max into the taste
  profile. The map's listen-only views (`taste_map._all_profile`, seasons, timeline) ignore it once a user has any
  local plays, and the stats lag up to ~36 hours (LB daily compute + 12 h cache).

## Live numbers (backup 2026-12-31)

| User | LB listens | Local listens | Server links |
|---|---|---|---|
| RonTube | 99,843 | 97,336 | 2 |
| kenhanson853 | 294 (Spotify + TuneIn via LB Android; 36 = his forwarded Plex plays) | 36 | 1 |
| meganireland | 1,020 (all Spotify via LB Android) | 0 | 1 |

Dedup probe on RonTube's latest 100 LB listens against `user_listens` (±10 min, same title): all 57 non-Navidrome
listens matched an existing row (TrackSeerr's own Plex forwards and pushed Spotify/YouTube Music imports); all 43
`submission_client: navidrome` listens were new. The existing time-window dedup is enough to keep counts even.

## Design

**Source.** `GET https://api.listenbrainz.org/1/user/{name}/listens` (public; send the user's token when saved for
the higher rate limit), `count=1000`, paged with `max_ts` going back and `min_ts` going forward. Honour
`X-RateLimit-Remaining` / `X-RateLimit-Reset-In`; reuse `listenbrainz_auth.cooling_down()` / `note_failure()` and the
shared `get_json` helper.

**Who.** Every user with a ListenBrainz username saved, unless they switch it off. Per-user switch
"Import my ListenBrainz listens" (default on), next to the ListenBrainz fields on the Account page.

**State.** New table `listenbrainz_history_state(user_id PK, newest_ts, oldest_ts, backfill_done, last_run_at,
last_error, imported_total)`. Migration plus `storage_schema.sql`.

**Backfill, then follow.** First runs page backwards from now until LB returns nothing, at most N pages per run
(N=50 ≈ 50k listens) so a 100k history finishes in two or three runs without hogging the worker. After that each run
pulls only `min_ts = newest_ts`.

**Storing.** Each listen becomes a `user_listens` row with `source = 'listenbrainz_import'`, `played_at` from
`listened_at`, album from `release_name`, duration from `additional_info.duration_ms`. Both forward statuses
`skipped`, so nothing is ever re-scrobbled to ListenBrainz or Last.fm.

**Dedup (the "evenly" guarantee).** Skip a listen when the user already has a row within ±10 minutes whose title
matches after `text_fold.fold_text` (artist not required: Plex says "Walker & Royce", LB says
"Walker & Royce feat. …"). Folding goes through `text_fold.py` only (repo invariant 9). Also skip listens whose
`additional_info.submission_client` is `TrackSeerr`, and start sending that tag on TrackSeerr's own outbound
ListenBrainz submissions (scrobble forwarder and the Spotify/YouTube Music push) so future round-trips are dropped
without a lookup.

**After a run.** When a user gained rows, call `spotify_history.invalidate_user_discovery(db, user_id)` so Discover,
the map and the timeline rebuild.

**Taste profile.** For users whose import is on and backfilled, stop blending the LB top-artist stats
(`taste_profile._add_listenbrainz`): their plays are already in the log, and the stats would only skew toward
LB's view. Users without the import keep the blend.

**Task.** New scheduled task "ListenBrainz History" in the Tasks page (library group), default every 15 minutes,
editable interval, Run now, pausable. That is the cron. Result line:
`users=…, imported=…, duplicates=…, backfilling=…`.

**Account UI.** Reuse the existing switch and status-text widgets: switch plus one line
("12,340 listens imported · last checked 3 min ago" or the last error). No new components.

## Handoffs

1. **Backend: import core** (`implementer`, medium). Migration + schema snapshot, state store methods,
   `trackseerr/listenbrainz_history.py` (fetch, page, dedup, store), task registration in `task_manager.py` and
   `api/routes/system/tasks.py`, outbound `submission_client` tag. Tests with mocked LB pages: backfill across runs,
   forward follow, dedup against Plex row with different artist credit, TrackSeerr-tagged skip, rate-limit back-off,
   forward statuses skipped, discovery invalidated only when rows added. Ruff C901/PLR0915 must pass.
2. **Backend: setting + taste profile** (`implementer`, low). Per-user switch in scrobble config + account API
   schema/route, status fields, `_add_listenbrainz` skip rule. Tests. Regenerate `frontend` API types.
3. **Frontend** (`implementer`, low; read the frontend practices skill). Switch + status line on the Account page.
   Ron's UI OK before push.

## Verification on the dev copy

Run the import inside `trackseerr-dev` against the copied DB (LB reads only, no writes leave the box). For each of
the three users: count `user_listens` before/after by source, confirm RonTube gains roughly his Navidrome plays and
not ~100k, spot-check 20 imported rows against LB and 20 skipped ones against their matching Plex/Spotify rows, and
check the taste map Timeline shows December Navidrome artists. Then CHANGELOG line, push to dev.

## Not in scope

- Last.fm history import (same shape; add later if anyone asks).
- Forwarding Navidrome plays from TrackSeerr to Last.fm (Navidrome can scrobble to Last.fm itself).
- Deleting local rows when a listen is deleted on ListenBrainz.
