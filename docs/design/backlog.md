# Backlog

Persistent working list (orchestrator-maintained). Items here are NOT part of `various-artists.md`; that plan covers
per-track credits, VA naming, Appears On/Remixes, single-compilation requests, misfiled detection and MB/AcoustID
contributions. Priority: P1 = user-facing bug or data risk, P2 = noticeable friction, P3 = polish.

## Next up

0. **DONE 2026-10-13 (573f60e) · P1 · AcoustID verification in the rename preview** (after the Lidarr track-identity fix lands). When an AcoustID
   key is set: a "Verify with AcoustID" action on risky rows (track_number, file_title, album_title, album_year,
   disc_layout, collision). Fingerprint the file (existing manual-import AcoustID code), compare the identified
   recording MBID with the target track's `mb_recording_id`: match → `verified` reason, pre-selected; mismatch →
   "Audio is actually X" with the correct track linked, apply blocked for that row; no result → unchanged. Cache
   fingerprint + result per file (by path + size + mtime) so reruns are instant and the fingerprints feed the later
   AcoustID submission work (various-artists.md phase 6). Background job with progress; respect AcoustID's ~3 req/s.

## User QA list (2026-10-12)

1. **DONE 2026-10-14 · P2 · Searches run with no indexers or clients configured.** Wanted sweep / RSS / backlog search monitored tracks
   right after onboarding or a Lidarr import, burning CPU and filling logs. Gate every search task on "≥1 enabled
   indexer AND ≥1 enabled download client for that protocol"; skip with one INFO line ("no indexers configured —
   skipping") instead of per-item logs. Show the reason on the Tasks page. Start: `trackseerr/backlog_worker.py`,
   RSS sync, `task_manager.py`.
2. **DONE 2026-10-14 · P2 · Tasks can't be paused, cancelled or ended gracefully.** Add cancel (and pause/resume for interval tasks) to
   the task manager: a per-run stop event checked between items, a "Cancel" button on the Tasks page, and a graceful
   shutdown that signals all running tasks to stop at the next item instead of waiting minutes (e.g. switching to
   Trackseerr mid-run). Manual tasks currently pass `should_stop=None` (credits backfill, art backfill) — wire them.
   Start: `trackseerr/task_manager.py`, `trackseerr/api/routes/system/tasks.py` (`_run_manual`, `_running_tasks`).
   Also **sort/group the Tasks page better**: running tasks pinned at the top; then grouped by purpose (Library:
   scan, Lidarr import, credits backfill, rename/retag · Acquisition: wanted sweep, RSS, download queue, retries ·
   Metadata & art: artist refresh, art backfill · Maintenance: health, seed cleanup, recycle bin, backups, update
   check · Playlists & listening: playlist sync, scrobbles, mixes); within a group, scheduled tasks by next run, manual
   tasks last. Add the group to `TaskSpec` in `task_manager.py` so the order is defined server-side. Goal (user): easy to navigate, find a task fast, manage it quickly and cleanly, not cluttered — e.g. collapsible
   groups, a search/filter box, one compact row per task (name, status, last/next run) with actions (Run · Cancel ·
   Pause · interval) in the row, details/history behind a click instead of always shown. Mobile-first and fully within the frontend skill (tape-deck controls, amber accent, sharp fillets, full-width
   mobile layout) — shared primitives only (`TactileSwitch`, `SelectionCheckbox`), no browser-default controls.
3. **DONE 2026-10-13 · P1 · Requesting a track that's already in the library.** Discover/search results don't always show the
   "In library" badge, so the request goes through; the track page does detect it. Two fixes: (a) server-side guard
   in `create_request` (`trackseerr/api/routes/requests.py` ~L89) — reject/short-circuit when the library has a
   matching track (recording MBID, ISRC, or artist+clean title), returning "already in library"; (b) find why the
   search results miss the badge on a 30k-track library (likely a capped/paginated in-library lookup) and fix it.
4. **DONE 2026-10-13 · P1 · Library sorted by tracks takes minutes; track search slow (30k tracks, 317k catalog tracks).** Profile the
   tracks paged/index endpoints (`trackseerr/api/routes/library/browse.py` `/tracks/paged`, `/tracks/index`): likely
   OFFSET paging + sort over all catalog tracks instead of tracks-with-files, missing indexes on sort/search columns,
   or N+1 lookups. Same fix pattern as the rename preview (keyset paging, drive from library_files when "owned only").
5. **DONE 2026-10-14 · P3 · Use the tape-deck loader + messages instead of plain spinners.** Library modal, track/artist pages, Wanted
   and its sub-pages, Activity sub-pages, etc. Idea: tape deck with rotating messages overlaid on the skeleton while
   content loads. Find the existing tape-deck loader/messages (App.tsx / views use them) and make one shared
   `<PageLoader>` used everywhere a spinner is shown. Frontend skill applies.
6. **DONE 2026-10-14 · P3 · Nav drawer: opening a section should collapse the others** (accordion). With Library expanded, tapping
   Settings leaves its sub-pages below the fold. Frontend skill applies; find the drawer under
   `frontend/src/components/layout`.

## Carried over from the 2026-10-12 rename/naming session

7. **DONE 2026-10-15 · P2 · Rename preview leftovers after the naming fixes:** ~130 disc/track renumberings that come from Lidarr's
   own track lists (e.g. Baby Keem "The Melodic Blue" now 2 discs; Miami Horror "I Look to You" mapped to a remix
   track) — investigate whether the file→track mapping from the Lidarr import is wrong or Lidarr's release choice
   changed; ~30 bad Lidarr metadata values (Rod Stewart "Every Picture Tells a Story" dated 1884, "Miley Cyrus" →
   "MILEY", Brent Cobb 2006) — an artist refresh from MusicBrainz should correct them; 9 collisions (two files →
   same path). The preview now labels these and leaves them unticked.
8. **DONE 2026-10-15 · P2 · Library-wide retag pass writing MusicBrainz IDs** into every file (recording, release, release group,
   artist, album artist) once the data is clean — this is what makes Plex/Jellyfin/Picard match reliably.
9. **DONE 2026-10-14 · P2 · Plex play history across folder moves.** Before the user's one-time "Rename artist folders" cleanup,
   check how Trackseerr's Plex integration handles moved files (Plex tracks by path; moves can reset play counts/
   ratings) and whether a Plex rescan/refresh call after rename keeps them.
10. **DONE 2026-10-14 · P3 · New downloads with no catalog match** still render the artist folder from the format (no artist row);
    look up the library artist by name/MBID so they land in the existing folder too.
11. **DONE 2026-10-14 · P3 · Rename preview response has no total** — the UI counts returned rows; add a total if the 5,000 cap is hit.
12. **DONE 2026-10-14 · P2 · Guard against browser-default controls regressing.** Two layers: (a) a global safety net in
    `frontend/src/index.css` — `input[type=checkbox], input[type=radio], input[type=range] { accent-color:
    var(--accent-amber) }` so a stray native control can never render blue; (b) a CI check (small node script next to
    `frontend/scripts/gen-api.mjs`, run in the CI workflow beside `check:api`) failing on `blue-|indigo-|sky-` Tailwind
    classes or a raw checkbox/radio outside `components/ui`. Rule already added to the frontend skill (Phase 4d #5,
    Phase 6 gate 7).
13. **DONE 2026-10-13 · P3 · Housekeeping:** an 8-day-old `tsc -w` process from another session is running on the host.
14. **DONE 2026-10-14 · P2 · Scanner can still merge same-title tracks on one disc.** `_pick_title_match`
    (`trackseerr/library_catalog_store.py`) returns the first same-disc row with that title when no row has the
    requested track number, so a fresh scan of two new "[silence]" files (#90, #91) lands both on one track. The Lidarr
    import is guarded by an exact disc+number+title check. Fix: with a track number given, cross numbers only when the
    candidate row has no file yet (keeps renumbered catalog rows matching) — test with the scanner two-file case.
15. **DONE 2026-10-13 · P2 · Retag modal doesn't scroll file paths horizontally** (desktop and mobile), so long file names are
    truncated or unreachable. Apply the same fix the rename modal got: each row's path block in its own
    `overflow-x-auto` container with a `w-max min-w-full whitespace-nowrap` inner wrapper, `tabIndex={0}` +
    `role="group"` + `aria-label` for keyboard scrolling, full path in `title` (see
    `frontend/src/components/library/RenameModal.tsx` ~L450-470). Target: `frontend/src/components/library/RetagModal.tsx`
    file rows and the per-field diff values. Frontend skill applies.
16. **DONE 2026-10-14 · P2 · Activity, Wanted and album item cards are cluttered (mobile first, desktop too).** On phones the per-item
    action buttons fill the right half of every card and squeeze the track details into a narrow left column (user
    screenshot `Screenshot_20261012-214949.png`, Queue: a status word + Retry/Blocklist/Delete icon buttons take
    ~55% of the width, so the artist truncates to "OK …"/"Her…"/"Ha…", the progress % clips to "1(", and a stalled
    row's WARNING/STALLED badge + Manual Import button wrap the actions onto a second row).
    **Decided with user 2026-10-13:** one shared item-card component, same layout on every viewport (desktop only
    gets slightly tighter spacing, so switching devices never feels different):
    row 1 = full-width details (title · artist · album, truncating) + monitor state as a compact icon toggle (not a
    labelled switch) + one ⋯ `OverflowMenu` (`frontend/src/components/ui/OverflowMenu.tsx`) at the right edge holding
    ALL actions; row 2 = the existing status badges, quality/source chips and progress bar; a chevron expands
    secondary details (indexer, size, paths, errors, history) inline. Attention state (stalled, failed, needs review):
    the badge stays in row 2 and is tappable to run the recommended action; that action (e.g. Manual Import) is the
    first menu item, amber-highlighted; the ⋯ trigger gets a small amber dot. No per-row banners.
    **Constraint (user):** nothing new visually — keep the current colours, badges, chips, progress bars and
    tape-deck controls; this is a re-layout plus slight compaction only.
    Scope: every Activity sub-page (Queue, Searches, History, Blocklist, Needs Review), every Wanted sub-page
    (incl. Calendar agenda rows), and the Library album cards — `ArtistAlbumCard.tsx` currently splits by design
    (`sm:hidden` chevron + ⋯ on phones, `hidden sm:flex` inline TactileSwitch + Search/Import/Info on desktop,
    ~L184-240); unify it onto the shared card. Page-level toolboxes (`LibraryView.tsx`, `ArtistDetail.tsx`) are
    already ⋯ on all viewports. Reuse the card for the Tasks page compact rows in #2.
    Files: `frontend/src/components/activity/Activity*Panel.tsx`, `NeedsReviewPanel.tsx`/`ReviewMappingCard.tsx`,
    `SoulseekQueueDetail.tsx`, `wanted/WantedPanel.tsx`, `calendar/CalendarAgenda.tsx`,
    `library/ArtistAlbumCard.tsx`. Frontend skill applies. Decompose: (a) shared card + Queue, (b) remaining
    Activity panels, (c) Wanted + Calendar, (d) album cards.

## User QA list (2026-10-13)

17. **DONE 2026-10-14 (40e3fad) · P1 · Playlist missing tracks vanish silently — route them through the request loop.** User added several Spotify
    playlists (some set to monitor tracks/albums, "auto-request missing" on) and has never seen a missing track become
    monitored or requested. Findings 2026-10-13 from the live logs: syncs (`Syncing playlist 'Classic rock' (148
    tracks)`, `LCD and Friends`, `VIBES ONLY`…) push to Plex and log nothing about missing tracks; every
    `WantedBacklogWorker grabbed release` line in the last 1,000 has `missing_id=None` (all native monitored-library
    tracks, sweeping alphabetically L→M). How it is wired today: `auto_request` only applies to *listening* playlists
    (`listening_playlists.auto_request_missing`, called from `list_monitoring.apply_playlist_missing` ~L612);
    a Spotify/Deezer playlist in `track` mode returns at once (~L627) and its rows in `missing_tracks` are only searched
    one by one by `backlog_worker._collect_unfulfilled_missing` (~L530) — no request card, no catalog monitoring, not
    shown in Wanted; `album`/`artist` mode monitors the album/artist via `apply_list_item`. First confirm on the real
    DB why none were grabbed (are rows written? `attempts`/`next_attempt_at` backoff? `lidarr_status`?).
    **DB checked 2026-10-13 (backup 115154):** rows ARE written — 215 missing across 5 playlists (Classic rock 43,
    Terror Reid 40, LCD 10, VIBES ONLY 116 in `track` mode, all `attempts=0`, `unmonitored`; Punk 6 in `album` mode, all
    6 `list_applied_at` set). `auto_request=0` on every playlist (and it only affects listening playlists anyway). The
    rows were created 11:40–11:48, after the running backlog sweep had already collected its item list, so they wait
    for the next sweep behind ~hundreds of native monitored tracks — working as coded but invisible to the user. The
    request-card change fixes visibility; also run `apply_playlist_missing` right after the first sync of a new playlist.
    **Decided with user 2026-10-13: request cards.** Make every playlist's missing tracks go through `submit_track_request` as the
    playlist owner (same as listening playlists: quota, duplicate and in-library guards, approval policy), so they
    appear as request cards with the playlist as source and the user can watch progress — `track` mode = request the
    track, `album`/`artist` = request + monitor as today; `none` = list only. Fix the UI copy ("request the songs on
    the list") to say exactly which happens. Sync should log one summary line per playlist (`N missing, M requested,
    K already requested/owned`) and the Tasks page should show it. No new task needed — `apply_playlist_missing`
    already runs after each sync (`list_monitoring.py` ~L670).
18. **DONE 2026-10-14 · P2 · Plex playlist "find in library" search returns nothing for artist names.** Searching "offspring" gives zero
    results on a library with many Offspring tracks. `clients/plex.py` `search_library_tracks` calls
    `server.search(query, mediatype="track")`, which matches track *titles* only, then calls `item.artist()` and
    `item.album()` per result (two extra HTTP round-trips each — slow on a big library), and swallows errors with a
    bare `except Exception` (invariant 2). Fix: query the music section(s) with `section.searchTracks(title=…)` plus an
    artist pass (`section.search(libtype="track", filters={"artist.title": …})` or search artists then their tracks),
    merge/dedupe, read `grandparentTitle`/`parentTitle` instead of fetching, log the root cause on errors. Consider
    matching against Trackseerr's own library index first (already fast after #4) and resolving to Plex rating keys.
    Test with mocked plexapi results for artist-only, title-only and "artist title" queries.
19. **DONE 2026-10-14 · P2 · Playlist sync cards too tall for admins with many sync targets.** Each card lists every user target with
    its toggle. Put the targets behind a chevron, collapsed by default; expanding shows the toggles, collapsing hides
    them again. Collapsed header shows a count ("3 of 7 users"). Reuse the chevron-expand pattern from the item-card
    work (#16). Frontend skill applies; find the card under `frontend/src/components/playlists`.
20. **DONE 2026-10-14 · P3 · Wanted → Missing needs "date added / monitored" sort.** Show when each item entered the backlog and allow
    sorting by it (newest first) next to the existing sorts. Needs a timestamp on the monitored item (check whether
    catalog tracks already store `monitored_at`/`added_at`; if not, a schema migration that backfills from
    `created_at`), exposed by `/api/wanted/missing` (`trackseerr/api/routes/wanted.py` ~L67) with a `sort=added`
    option, and a column/chip on `wanted/WantedPanel.tsx`. Backend then frontend handoff; regen API types.
21. **DONE 2026-10-14 · P2 · Artist discography tabs ignore the metadata profile.** User applied a profile (primary album/ep/single,
    secondary studio/remix) and still sees Live and Compilations tabs full of dimmed out-of-profile albums. Tabs are
    hardcoded and split on `album_type` only (`categorize()` + `tabs` in `frontend/src/components/library/ArtistDetail.tsx`
    ~L82 / ~L243); "Hide outside profile" (~L126, ~L258) is off by default and not remembered. Agreed fix: when the
    artist has a profile, default hide-outside to on (toggle still shows excluded albums); hide any tab with no
    in-profile albums; add a Remixes tab when the profile allows `remix`. First confirm how remix releases are stored
    (`album_type` vs `secondary_types` on the album payload). Remix releases currently seem to land in Studio, and
    categorizing by secondary type may need `secondary_types` exposed on the album item (backend + gen:api if so).
    Don't relabel tabs. A tab is a release type. Frontend skill applies.
22. **DONE 2026-10-14 · P3 · Admin's own permission toggles look editable but saves drop them.** In `frontend/src/components/admin/UserEditModal.tsx`
    only the admin bit is disabled for yourself (`lockedAdmin`, ~L262). The other toggles stay clickable, but `save`
    leaves `permissions` out of the payload when `isSelf` (~L192), so ticks show "Changes saved." and nothing is stored.
    The server only forbids changing your own admin bit (`admin_users.py` ~L310), and `has_permission`
    (`api/dependencies.py` ~L586) grants every permission to admins anyway. Fix (UI-only): when the edited user is an
    admin (self or another admin), render every toggle checked and disabled, and replace "Your own permissions cannot be
    changed here." with "Administrators hold every permission." Other admins keep only the admin toggle editable
    (subject to the server's last-admin guard). Unchecking it restores the stored bits. Frontend skill applies.
23. **DONE 2026-10-14 (eaabc2a; UI "no users assigned" flag done 2026-10-14) · P1 · Playlists with no target users are never matched, so their missing tracks are never recorded.** Live log
    2026-10-13: `Billboard Greatest Of All Time Hot 100` and `Rolling Stone's Top 500 Albums…` (2,678 tracks) logged
    `has no target users assigned; skipping` every cycle until the user assigned RonTube ~21:00. The `continue` at
    `trackseerr/api/routes/sync.py` ~L241 (inside the `not no_media_server` branch) skips the whole playlist, so
    library matching and `missing_tracks` writes never happen. The no-media-server path already matches without targets.
    Fix: with a media server configured and no targets, still scrape, match against the native library and record
    missing rows (and run `apply_playlist_missing`); skip only the media-server push, logging that once per playlist.
    The UI should flag a playlist with no targets ("not pushed to Plex — no users assigned") on its card. Test: a
    mocked sync with Plex configured and zero targets records missing rows and makes no Plex calls.
24. **DONE 2026-10-14 (per-playlist intervals not done; hash skip + 30 min import grace + daily resync instead) · P2 · Playlist sync rematches every list every cycle.** The sync task runs every `wait_seconds` (`task_manager._sync_interval`
    ~L256). Live log shows full cycles at 20:44, 20:54, 21:04 (10 min) rescraping and rematching every playlist. The
    2,678-track Rolling Stone list alone takes many minutes, so a cycle can approach or overrun the next tick on the
    user's small host. Options, cheapest first: skip the match/push only when BOTH the scraped track list hash is
    unchanged since the last successful sync (store the hash on the playlist row) AND none of the playlist's missing
    tracks has been acquired since then (user, 2026-10-14: a newly imported track must still land in the Plex
    playlist; e.g. a `missing_tracks` row fulfilled, or any library import after `last_synced_at` matching one of its
    missing rows). If either changed, rematch and push. Run each playlist on its own
    interval with a slower default for large lists; make sure a cycle never starts while the previous one is still
    running (check the task manager's overlap guard). Log per-playlist duration so the Tasks page can show it.
25. **DONE 2026-10-15 · P1 · Approved requests never become Missing.** Native `approve_request` (`trackseerr/api/routes/requests.py`
    ~L294, `_native_approve`) only runs a one-shot `acquisition_coordinator.search_and_grab`; no catalog rows are
    written or monitored until a file imports (`acquisition_catalog.py` ~L205 `set_track_monitored`). Wanted→Missing
    and library stats both count `t/al/ar.monitored = 1 AND no file` (`activity_store._WANTED_MISSING_FROM`,
    `library_catalog_store.get_library_stats`), so every approved-but-not-yet-grabbed request is invisible there and
    the numbers don't add up (user, 2026-10-15). Fix: on approve, resolve/ingest the artist + album into the catalog
    and monitor just the requested track (album/discography requests: that album/all), Lidarr-style; then the
    backlog worker, Wanted and stats all see it. Pending (unapproved) requests stay out of Missing but get their own
    count on the stats card.
26. **DONE 2026-10-15 · P2 · Requests list has no pagination.** `GET /api/requests` (`requests.py` ~L75) returns every row
    (`request_store.list_requests`, no LIMIT); large playlist imports flood the page. Add page/page_size + total
    (reuse `library_paging.py`), filter by status and source, frontend paged list.
27. **DONE 2026-10-15 · P2 · Show how a request was made.** `music_requests` already stores `trigger`/`trigger_ref`/`trigger_label`
    (set in `request_submission.py` ~L239) but the Requests UI never shows them. Badge each request: Playlist
    (with name), Manual, Discography, Import list, etc.; filter by it (pairs with #26).
28. **DONE 2026-10-15 · P2 · Admins can't add/monitor an artist directly.** `POST /api/library/artists/ingest` and
    `libraryService.ingestArtist` exist but no UI calls them. Add: "Add artist" in the Library ⋯ toolbox (search
    discovery → pick → monitor options); an "Add artist" CTA when a library search returns few/no results; and on the
    Discover artist profile, a combo button — "Open in library" when the artist exists, "Add / monitor" (admin only)
    when it doesn't.
29. **DONE 2026-10-15 · P2 · Contribute missing albums to MusicBrainz.** (user, 2026-10-15) A "Not on MusicBrainz" list (albums with
    files and no release MBID: no release group at all vs. missing edition), and per album a "Submit to MusicBrainz"
    button that opens MB's release editor prefilled (release editor seeding: tracklist, lengths, label, barcode,
    Deezer URL, edit note) — the user logs in to MB and reviews. MB redirects back with `release_mbid`, which links
    the album. No MB credentials in TrackSeerr. Backend: `mb-seed-backend` handoff; frontend next.
30. **DONE 2026-10-15 · P3 · Submit AcoustID fingerprints** for files whose recording MBID is known, with the user's AcoustID user key
    (follow-up to #29).

## User QA list (2026-10-15)

31. **DONE 2026-10-15 · P2 · Discover "Add & monitor" never flips to "View in library".** The artist is ingested, but
    `resolve_from_discovery` returns the fresh negative `artist_links` row (1-day TTL) without re-checking the local
    library. Fix: a fresh negative row re-checks the library by cached MBID/name (local only). Branch `fix/artist-link-stale-negative`.
32. **DONE 2026-10-15 · P3 · Mobile Tasks rows: titles truncated to 1-3 chars.** Icon-only Run/Cancel on phones, no
    RUNNING badge while the progress bar shows, two-line titles. Branch `feat/task-row-mobile`.
33. **DONE 2026-10-15 · P2 · Scrubber rail on every long list.** Requests, Blocklist, Searches get date-group indexes
    (backend `feat/list-date-indexes`), then rails in the UI; Queue gets a position-only rail.
34. **DONE 2026-10-15 · P3 · Library Retag and MusicBrainz Release Match report no progress** (`progress: null` while running,
    so the bar is indeterminate for a 70-minute task). Add current/total via `job_tracker` and `_task_progress`.

## User QA list (2026-11-15)

1. **P2 · Bulk edit user permissions.** Row selection on Settings → Users plus an "add / remove permissions for
   selected users" action. Needs a bulk endpoint (`POST /api/admin/users/bulk-permissions` with `ids`, `add`, `remove`
   bits), guarded so an admin can't strip their own admin bit, and the same `PermissionSwitches` component the
   create/edit dialogs use. Start: `trackseerr/api/routes/admin_users.py` (`apply_user_changes`), `UsersPanel.tsx`.
2. **P3 · Select individual pending requests to approve or reject together.** "Approve all" (2026-11-15) covers the
   common case; per-row checkboxes on Requests → Pending would feed the existing `POST /api/requests/bulk-approve`
   `ids` field. Add a matching bulk reject.

## Post-1.0 features

35. **P2 · Collect your way: ripping and buying, not only downloading** (requested 2026-11-07). Help users get music
    through their own physical media and legitimate purchases, alongside indexers and Soulseek. Pieces, roughly in order:
    - **"Getting it myself" state** on a wanted album/track: stops automatic searching (like an exclusion, but temporary)
      and shows it on a "Collecting" list, so a planned rip or purchase doesn't race a download.
    - **Rip and purchase inbox**: a watched folder per source (CD rips, store downloads). Files there go through the normal
      manual-import path (AcoustID, MusicBrainz match, naming, quarantine) and are tagged with where they came from
      (`rip`, `purchase:<store>`) in item history. Lossless rips/purchases count as the profile's top tier.
    - **CD rips**: read EAC / XLD / whipper / dBpoweramp rip logs and CUE files next to the audio. Show AccurateRip /
      CUETools verification, flag rips with errors, and use the disc ID (TOC) to pick the exact MusicBrainz release.
    - **Where to buy**: "View on Bandcamp" / "View on Qobuz" (and other stores MusicBrainz lists) in the
      artist and album tools menu, next to the existing "Open on MusicBrainz" link (`ArtistDetail.tsx` ~L451). Built
      from MusicBrainz URL relationships; prefer stores selling lossless downloads (Bandcamp, Qobuz, HDtracks, 7digital).
      Links only: no store accounts, no scraping, no affiliate tracking.
    - **Discogs**: import a user's Discogs collection (owned physical copies → "owned on vinyl/CD, not ripped yet") and
      wantlist (→ wanted, optionally "getting it myself"); export TrackSeerr's wanted albums to the Discogs wantlist;
      link wanted albums to their Discogs marketplace page. Uses the user's own Discogs token.
    - **Bandcamp collection sync** (later): match purchases in the user's Bandcamp collection and offer to import the
      downloaded files from the inbox.
    Decided 2026-11-07: **admin only** (no user uploads; the inbox is a server folder only the admin fills). Files in
    the library count for requests as usual, wherever they came from. A Discogs copy with **no files** is "owned on
    vinyl/CD, not ripped": it does not count as in the library, so requests and playlists still want a digital copy;
    the item shows the physical copy so the admin can choose to rip it. Store links live in the existing tools menu.

36. **DONE 2026-11-18 (Plex) · P2 · Match playlist songs to the library by ID, not only by fuzzy title** (backlogged 2026-11-18, pick up when
    convenient). Playlist → Plex sync and Missing detection search by title/artist/album today
    (`trackseerr/clients/plex.py` `match_track` ~L421, after match-memory overrides). Add an ID step before the fuzzy
    one: playlist song ISRC → MusicBrainz recording (MB recordings carry ISRCs) → library track with that
    `mb_recording_id` → its file path → the Plex item with that file. ID sources per service: **Spotify** gives
    `external_ids.isrc` on every playlist track; **Deezer** gives `isrc` on the full track lookup (`/track/{id}`, not
    always in playlist listings — batch and cache); **YouTube Music** and pasted/iTunes lists have no ISRC, so use the
    existing MusicBrainz recording text search (`trackseerr/recording_search.py`) to get a recording ID, accepting it
    only on a confident artist + title + duration match. Fall back to today's fuzzy match when no ID resolves. Cache
    ISRC → recording lookups. Also feeds Missing detection (a song already owned under a different title stops
    showing as missing) and the same path works for Jellyfin/Subsonic once the media-server match is by file path.

42. **P2 · Tracks tab with an iTunes-style list feel** (Ron, 2026-12-10). Decided: no unified all-tabs Library mode;
    make Tracks the "whole library as a list" view instead. Desktop only; phone keeps today's ListRow rows.
    Today `frontend/src/components/library/TracksPanel.tsx` has 6 columns (title, artist, album, quality, size,
    added) and 7 sort keys (`SORT_OPTIONS` ~L30). Wanted:
    - **More columns**, mostly from fields the track record already carries: track/disc #, duration, year, genre,
      format/bitrate, date added, size, plus popularity. Year/genre/bitrate may need joins in the paged track query.
    - **Column picker** (show/hide, saved per user) and an **art on/off** toggle (small album thumb per row).
    - **Click a header to sort, click again to reverse**; every visible column sortable on the server (allowlisted
      sort keys + indexes). Sorting by album keeps disc/track order inside the album.
    - **Live filter box**: debounced text filter on title/artist/album, on top of the existing filter sheet.
    - **Denser rows** with zebra striping in this view; reuse existing widgets (no new UI vocabulary).
    Split: backend (sort keys, extra fields, saved column prefs) → frontend (columns, picker, art toggle, filter).

## From the 2026-12-10 request-state round

37. **P2 · Discover chart cards show placeholder art that the preview has** (Ron, 2026-12-10). ListenBrainz chart
    rows (`trackseerr/discover_charts.py`): `_resolve_release_group` (~L69) takes a cover only from the Cover Art
    Archive (`caa_release_mbid`, often missing or 404) and, when the album resolves to Deezer
    (`for_me.resolve_album_discovery_id`), keeps only the id and drops Deezer's cover; `_resolve_recording` gives no
    cover when the song does not resolve on Deezer/iTunes (live: K-pop titles in Hangul or with "feat."). The album
    preview does a fuller lookup, so the art appears there. Fix: return the matched Deezer album's cover with its id
    and prefer it over CAA; fall back to CAA, then to the preview's lookup (cached) for unresolved items. Live
    2026-12-10: 8 of 94 For Me items without a cover, all in `lb_recordings` / `lb_release_groups`.
39. **P3 · Lidarr mode: For Me library check** (audit BUG-6 remainder). `trackseerr/for_me.py` filters owned artists
    and tracks against native tables only (`_library_clean_names` ~L119); in Lidarr mode use `lidarr_library.snapshot`.
40. **P3 · For Me release-date strip can be 12 h stale** (audit INC-7.3). `release_status` is baked into the
    `for_me_snapshots` row at build time (`for_me.py` ~L201); recompute it at read time from `release_date`.
41. **P2 · Clean up comma-joined "artists"** (2026-12-10). 15 library artists are collaboration credits saved as one
    artist ("Weiss (UK), Purple Disco Machine", "Lil Peep, XXXTENTACION" with 76 albums, …), which duplicates
    albums under the real artists. Manual Library Health task: split or merge into the real artists, safe to run twice.
