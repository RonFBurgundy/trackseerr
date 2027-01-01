# Backlog

Persistent working list (orchestrator-maintained). Items here are NOT part of `various-artists.md`; that plan covers
per-track credits, VA naming, Appears On/Remixes, single-compilation requests, misfiled detection and MB/AcoustID
contributions. Priority: P1 = user-facing bug or data risk, P2 = noticeable friction, P3 = polish.

## Post-1.0 features

35. **PARTLY DONE 2026-12-11 (1.0 slice: Getting it myself, inbox + scan webhook, where to buy) · P2 · Collect your way: ripping and buying, not only downloading** (requested 2026-11-07). Help users get music
    through their own physical media and legitimate purchases, alongside indexers and Soulseek. Pieces, roughly in order:
    - **DONE (1.0) · "Getting it myself" state** on a wanted album/track: stops automatic searching (like an exclusion, but temporary)
      and shows it on a "Collecting" list, so a planned rip or purchase doesn't race a download.
    - **DONE (1.0) · Rip and purchase inbox**: a watched folder per source (CD rips, store downloads). Files there go through the normal
      manual-import path (AcoustID, MusicBrainz match, naming, quarantine) and are tagged with where they came from
      (`rip`, `purchase:<store>`) in item history. Lossless rips/purchases count as the profile's top tier.
    - **CD rips**: read EAC / XLD / whipper / dBpoweramp rip logs and CUE files next to the audio. Show AccurateRip /
      CUETools verification, flag rips with errors, and use the disc ID (TOC) to pick the exact MusicBrainz release.
    - **DONE (1.0) · Where to buy**: "View on Bandcamp" / "View on Qobuz" (and other stores MusicBrainz lists) in the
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
    Also shipped with the 1.0 slice: **At home** (mark owned CDs, vinyl and tapes per album) and a per-file record of
    where music came from, which covers the "owned on vinyl/CD, not ripped" state the Discogs piece needs.
    Still open after 1.0: CD rip logs, Discogs, Bandcamp collection sync. Requester uploads are #43, which revisits
    the admin-only decision.

42. **DONE 2026-12-25 (iTunes-style Songs list, Albums and Artists outline modes) · P2 · Tracks tab with an iTunes-style list feel** (Ron, 2026-12-10). Decided: no unified all-tabs Library mode;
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

43. **P2 · "I bought it": requesters upload a purchase to fill their own request** (Ron, 2026-12-11). A requester
    buys the album where it comes as real files (Bandcamp, Qobuz, 7digital, HDtracks, Beatport, iTunes AAC), using the
    store links on Discover, then taps "I bought it" on their request and uploads a zip or loose files. The upload goes
    through the existing import hardening (magic bytes, quarantine, archive limits) and the manual-import matcher
    against the requested album; on a match the request is fulfilled and item history records the requester as the
    source (`purchase:<store>`). Builds on #35's inbox; overturns its "admin only, no user uploads" decision for this
    one path.
    - **Security first:** this is the first non-admin upload, and it passes through the gateway. Needs per-user size and
      rate limits, a gateway body cap, quarantine before anything reaches the library, and an admin switch "review
      uploads before import" (default on) with an approve/reject queue.
    - **Phones:** resumable/chunked uploads; zip or loose files.
    - **Not doing:** linking requesters' store accounts (no official Bandcamp collection API, scraping with their
      cookies, storing others' credentials) or taking payment in TrackSeerr.
    Split: upload + quarantine API and gateway rules → review queue → requester UI.

## From the 2026-12-11 concerts round

47. **P3 · Notification threads outlive test databases.** The main part of this item (a slow moment rejecting a good
    release) shipped in e9b1cd17: a regex budget overrun now gets a second try with four times the budget before it
    rejects. Still open: notification dispatcher threads (`Notify-*`) outlive test databases
    (`no such table: user_notification_prefs` warnings); stop them in test teardown.
48. **P3 · Concerts follow-ups.** SeatGeek, Edmtrain (17b3885a) and the card layout all shipped. Still open: check
    real SeatGeek and Edmtrain listings on a live instance once Ron has keys.

50. **P2 · Prefer complete releases (opt-in upgrade)** (Ron, 2026-12-12). Queued: start after album-first search
    (feat/album-first-search) ships and has run for a while. A switch next to the upgrade settings, off by default.
    When it's on, an album whose files came from more than one download (per-file source records) is upgraded to one
    whole release: a single folder or torrent from one source that matches the tracklist (album-first's match). Rules:
    the release must meet the quality profile and be at least as good as every file it replaces (never a
    downgrade); an album whose files all come from one download is done and is never revisited; replaced files go to
    the recycle bin; files still seeding are kept; it's recorded in the album's history as an upgrade ("whole
    release"); albums are fed through the normal upgrade sweep's pacing and back-off, so turning it on doesn't start a
    flood. Partly owned albums also search album-first while it's on. **Forward only (Ron, 2026-12-13):** turning the setting on only affects what's imported from then on (a new
    import that leaves an album mixed). It never starts searching albums you already have. A manual **Prefer
    Complete Releases** task on the Tasks page goes back over the existing library: it finds mixed-source albums,
    marks them for a whole-release upgrade (listed under Wanted → Cutoff Unmet with a "Mixed sources" reason), and
    the normal upgrade sweep then works through them at its usual pace. The task is narrow, shows what it marked, is
    safe to run twice, and never runs on its own. Needs a media-management setting (migration and
    snapshot), the mixed-source check, an import-side rule letting a whole-release grab replace same-quality files,
    the UI switch, docs, and a read-only audit of the integration before shipping.

51. **P3 · Keep more than one edition of an album** (Ron, 2026-12-13). For collectors: the standard edition, the
    deluxe and a remaster side by side, each with its own files, tracklist and folder. Today the library holds one
    album per artist per release group: lookups, the twin and duplicate-album merges in Self-Heal, Wanted and
    imports all assume that, so a second edition would be merged back into the first. Needs: an album keyed by
    release group plus pinned edition (builds on the pinned-edition flag from Change edition), "Add another
    edition" in Change edition, merges and Self-Heal that leave pinned editions apart, imports that pick the edition
    whose tracklist and file count fit, folder names that include the edition, and Wanted/requests counting a song
    owned if any edition has it. Off unless an album has more than one edition, so nothing changes for everyone
    else. Read-only integration audit before shipping.

52. **DONE (HEALTHCHECK reads $PORT) · P2 · Core Docker healthcheck probes the wrong port** (Ron, 2026-12-22). `Dockerfile` hardcodes
    `http://127.0.0.1:5250/api/health` in the HEALTHCHECK (L34-35), but the app binds `$PORT` (default 5250; the live
    Unraid deploy sets `PORT=5251`), so `TrackSeerr-Core` shows `(unhealthy)` even though `/api/health` returns 200 on
    5251. Fix the HEALTHCHECK to read `$PORT` (e.g. `http://127.0.0.1:${PORT}/api/health`) instead of hardcoding 5250,
    then rebuild the image. Cosmetic today, but a false `(unhealthy)` hides real health issues and can trigger a
    restart-on-unhealthy policy.

53. **DONE 2026-12-25 (Deezer/iTunes switchable fallbacks, relink task for stored ids, plain playlist-import message; Deezer playlist import kept until it actually breaks) · P1 · Deezer public API shuts down Jan 2027** (Ron, 2026-12-23). Deezer confirmed (community-manager reply; still
    no formal announcement or exact date) that it will discontinue unauthenticated access to the public API in January
    2027; the developer portal already closed to new apps Oct 2025. TrackSeerr's Deezer surface: browse/search and
    charts (`clients/discovery.py`, already dual-sourced with iTunes and degrades fine), compilation-track placement
    (`deezer_home.py`, fallback only), and playlist import/sync (`clients/deezer.py`) — the one hard break, Deezer-only.
    Prep: gate every Deezer call behind a `DEEZER_ENABLED` flag (default on); confirm `deezer:*` stored IDs fail soft;
    **open decision** = drop Deezer playlist import or move to the unofficial GraphQL/ARL path (fragile, advised
    against). Revisit when Deezer firms up the date.

54. **P2 · Taste profile & discovery feedback** (Ron, 2026-12-24) — **built on dev 2026-12-24**; follow-ups: ListenBrainz love/hate from track cards, MBID artist pages (#53), popularity damping.
55. **DONE 2026-12-25 (scored picks, Hidden gems, fame score from Wikipedia reach) · P2 · Recommendation engine: scored picks, hidden gems, song recommendations** (Ron, 2026-12-24). One scoring model with a genre lane gate, ListenBrainz popularity for a Hidden gems row, ListenBrainz collaborative-filtering songs in Discover and mixes, two-hop discovery, generalised feedback + close-to-further feed + freshness. Plan: `docs/design/recommendation-engine.md`.
56. **DONE 2026-12-25 (all 6 phases) · P1 · MusicBrainz & ListenBrainz first; Deezer and iTunes as fallbacks** (Ron, 2026-12-24). Search, charts, new releases, release rows, artist pictures on MusicBrainz/ListenBrainz/Wikidata; fallback toggles; ListenBrainz token health check and guide; relink task; Deezer playlist import kept until it breaks. Plan: `docs/design/musicbrainz-listenbrainz-first.md`.
    6. **Taste map (phase 6, planned)**: Discover Feed/Map toggle; your taste as a night city seen from orbit (amber
       lights = your music, white = to discover); stable server-side layout, one canvas, no new dependency. Every Discover row and every tailored mix's
    discovery half comes from Deezer related artists, which go away with Deezer's API (#53). Replace that source,
    then make Discover steerable and explain itself. Linking ListenBrainz (already under Scrobbling) unlocks the full
    version; shared similarity data stays open to everyone. See [taste-profile-and-feedback.md](taste-profile-and-feedback.md).
    Everything personal is per user; only public music facts are shared. Setup lives in "Make Discovery Yours"
    (artists → genres → ListenBrainz, same modal).
    1. **Similar-artist sources**: ListenBrainz similar artists, MusicBrainz relationships, Deezer while it lasts;
       Last.fm last resort, only with an admin key, nothing depends on it. Also feeds the artist picker. Done when Discover and mixes fill with Deezer off.
    2. **Clean genres**: official MusicBrainz genre list, genres on candidates; makes the dead `excluded_genres` mix
       setting work; adds the genre step to onboarding.
    3. **One-tap feedback** in the card ⋯ menu: More like this, Not for me, Hide genre; undo list in Customize rows.
       Never an acquisition exclusion.
    4. **Taste profile, genre rows, reasons**: weighted listens/favorites/feedback, "Because you listen to [genre]"
       rows, genre focus for mixes, a plain reason line per card (no % scores); ListenBrainz step in onboarding.
    5. **Shows**: support acts on bills with artists you play, local shows in your genres.

57. **DONE 2026-12-30 (Subsonic; Jellyfin skipped, no stars) · Low star ratings as issues on Jellyfin and Subsonic servers** (Ron, 2026-12-30). Plex shipped first (per-server switch, star limit, hourly Low Rating Check, `media.rate` webhook, clear the star when fixed; `trackseerr/rating_issues.py`). Wait until the Plex version is dialed in on the live box, then: **Navidrome/Subsonic** has a per-user 1-5 `userRating` (read per saved login or Navidrome admin account; clear with `setRating` 0, the adapter already has `set_rating`). **Jellyfin** has no stars, only favourite/like, so the nearest trigger is "disliked" (`UserData.Likes == false`), which few clients can set; decide whether it is worth it. Both reuse `flag_rating` and the settings, and need the Plex-only check in `server_settings._validate_rating_issue_settings` lifted per kind.

## Watching

- **Artist skipped by the genre rebuild and popularity fill (2026-12-27).** On the live box, "!!!" keeps its old genres ("dance-punk, alternative rock, rock, rock and indie, sillyname, warp") and has no popularity score after two rebuilds and a Self-Heal, with no error logged. The same code against MusicBrainz gives "dance-punk, alternative rock, rock". Likely a bad cached MusicBrainz entry for that artist, or something keyed on its cleaned name, which is empty for "!!!". Left alone for now; if another artist shows the same thing, compare the two and add a per-artist refresh that skips the cache.

## Done

Shipped items, one line each. Details are in the commit and in `CHANGELOG.md`.

- #0 · 2026-10-13 (573f60e) · AcoustID verification in the rename preview
- #3 · 2026-10-13 · Requesting a track that's already in the library
- #4 · 2026-10-13 · Library sorted by tracks takes minutes; track search slow (30k tracks, 317k catalog tracks)
- #13 · 2026-10-13 · Housekeeping: stray 8-day-old `tsc -w` process on the host
- #15 · 2026-10-13 · Retag modal doesn't scroll file paths horizontally
- #1 · 2026-10-14 · Searches run with no indexers or clients configured
- #2 · 2026-10-14 · Tasks can't be paused, cancelled or ended gracefully
- #5 · 2026-10-14 · Use the tape-deck loader + messages instead of plain spinners
- #6 · 2026-10-14 · Nav drawer: opening a section should collapse the others
- #9 · 2026-10-14 · Plex play history across folder moves
- #10 · 2026-10-14 · New downloads with no catalog match
- #11 · 2026-10-14 · Rename preview response has no total
- #12 · 2026-10-14 · Guard against browser-default controls regressing
- #14 · 2026-10-14 · Scanner can still merge same-title tracks on one disc
- #16 · 2026-10-14 · Activity, Wanted and album item cards are cluttered (mobile first, desktop too)
- #17 · 2026-10-14 (40e3fad) · Playlist missing tracks vanish silently — route them through the request loop
- #18 · 2026-10-14 · Plex playlist "find in library" search returns nothing for artist names
- #19 · 2026-10-14 · Playlist sync cards too tall for admins with many sync targets
- #20 · 2026-10-14 · Wanted → Missing needs "date added / monitored" sort
- #21 · 2026-10-14 · Artist discography tabs ignore the metadata profile
- #22 · 2026-10-14 · Admin's own permission toggles look editable but saves drop them
- #23 · 2026-10-14 (eaabc2a) · Playlists with no target users are never matched, so their missing tracks are never recorded
- #24 · 2026-10-14 (hash skip, import grace and daily resync instead of per-playlist intervals) · Playlist sync rematches every list every cycle
- #7 · 2026-10-15 · Rename preview leftovers after the naming fixes
- #8 · 2026-10-15 · Library-wide retag pass writing MusicBrainz IDs
- #25 · 2026-10-15 · Approved requests never become Missing
- #26 · 2026-10-15 · Requests list has no pagination
- #27 · 2026-10-15 · Show how a request was made
- #28 · 2026-10-15 · Admins can't add/monitor an artist directly
- #29 · 2026-10-15 · Contribute missing albums to MusicBrainz
- #30 · 2026-10-15 · Submit AcoustID fingerprints
- #31 · 2026-10-15 · Discover "Add & monitor" never flips to "View in library"
- #32 · 2026-10-15 · Mobile Tasks rows: titles truncated to 1-3 chars
- #33 · 2026-10-15 · Scrubber rail on every long list
- #34 · 2026-10-15 · Library Retag and MusicBrainz Release Match report no progress
- #36 · 2026-11-18 (Plex) · Match playlist songs to the library by ID, not only by fuzzy title
- #37 · 2026-12-10 (86458e2d) · Discover chart cards show placeholder art that the preview has
- #39 · 2026-12-10 (879fd23d) · Lidarr mode: For Me library check
- #40 · 2026-12-10 (879fd23d) · For Me release-date strip can be 12 h stale
- #38 · 2026-12-10 · Dropped: the partial badge on same-title releases was correct (ce01a95a)
- #41 · 2026-12-10 (3911bffb, Self-Heal refile) · Clean up comma-joined "artists"
- #46 · 2026-12-11 · Settings search finds the concert keys (Ticketmaster, SeatGeek, Edmtrain)
- #47 (main part) · 2026-12-11 (e9b1cd17) · A slow moment no longer rejects a good release
- #44 · 2026-12-12 (caffd0d3) · Bulk edit user permissions
- #45 · 2026-12-12 (caffd0d3) · Select pending requests to approve or reject together
- 2026-12-12 (0c81877a) · Held downloads were grabbed again for the same request. Manual import now closes the request
- #49 · 2026-12-12 · API-key calls act as a real account (oldest admin, or `X-Api-User`), fixing 500s on admin changes
