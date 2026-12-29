# Taste Profile & Discovery Feedback

**Status:** Built on dev 2026-12-24 (all five phases; see "As built" at the end) · **Depends on:** #53 (Deezer shutdown prep)

## Why

Discover and Tailored Mixes find new music one way today: take a seed artist, ask Deezer for related artists, filter
out what the library already has. Every recommendation path goes through `discovery.get_related_artists`:

- "Because you like" rows (`for_me.py` `_related_artist_items`, ~line 640)
- spotlight rows (`_build_spotlight_rows`, ~line 807)
- the similar row (`_build_similar_row`, ~line 867)
- the now row (`build_now_row`, ~line 1013)
- the discovery half of every tailored mix (`tailored_mixes.py` `_discovery_by_seed`, ~line 121)

Deezer plans to end unauthenticated API access in January 2027. When it does, Discover and mixes lose their
discovery side completely. That makes the similar-artist source the first job, not a footnote.

Three more gaps:

- **No way to steer.** A user can't say "more like this", "not for me", or "no more of this genre".
- **No genre on candidates.** `tailored_mix_configs.excluded_genres_json` exists, but `compile_user_mix` only logs
  that Deezer results carry no genre and skips the filter (`tailored_mixes.py` ~line 146). The setting does nothing.
- **No reasons.** Cards never say why they're there.

## What the real data looks like

Measured on a copy of a live instance (2026-12-24):

| Signal | Amount | What it means |
|---|---|---|
| Library artists with genres | 1,740 of 2,600 (67%) | Usable, but needs clean-up (below) |
| Library albums with genres | 0 of 153,876 | Album genres can't be relied on; use artist genres |
| Favorite artists (1–5★) | 0 | Optional extra, not the backbone |
| Listens (`user_listens`) | 1,398 from 2 users | The main personal signal |
| Saved shows | 2 | Too rare to weight on |

Artist genres are raw MusicBrainz tags with places and junk mixed in, for example
`disco, nu disco, pop, …, paris, vanille fraise` or `…, underground hip hop, pennsylvania`. Recommended artists
that aren't in the library have no genres at all.

So the design leans on listens and the library, treats favorites and shows as boosts, and works on day one with no
history.

## Access: ListenBrainz connected = full Discover

ListenBrainz is the free, open source TrackSeerr leans on once Deezer goes. Users already link it under
**Scrobbling** (`MusicIdentityCard`), which stores `listenbrainz_token` and `listenbrainz_username` in
`user_scrobble_configs`. No new setting or key is added; the same link unlocks more.

| | Not connected | ListenBrainz connected |
|---|---|---|
| Similar artists, genre rows, mixes | Yes (shared, keyless data) | Yes |
| Rows tuned to your own listening history | Only from listens TrackSeerr scrobbled | Full ListenBrainz history and recommendations |
| ListenBrainz "Created for you" picks | No | Yes (already exists) |
| Feedback sent back to ListenBrainz | No | Yes: "More like this" and "Not for me" on tracks also teach ListenBrainz (its feedback is per recording) |

The connect prompt already lives in `TasteSetupLine` ("Connect ListenBrainz so your listening shapes Discover").
Today it only shows while a user has no listens (`tasteSetupNeeds`). It should also show, once, when a user has
listens but no ListenBrainz link, and say what they gain: "Connect ListenBrainz for picks from your full history".
Dismissable, then never shown again.

Shared similarity data stays open to everyone, so Discover never goes blank for someone who hasn't linked an
account. Gating that data would only make the page empty without improving anything.

## Per user, all the way through

Everything personal belongs to one user and is never mixed across accounts:

- **Per user:** taste profile, feedback (Not for me, hidden genres, More like this), favorite artists and liked
  genres, the ListenBrainz link and its history, Discover row order, tailored mixes, and the reason lines on cards.
- **Shared:** only public facts about music: similar-artist lists, MusicBrainz genres and relationships, concert
  listings. These are cached once for the whole instance so each user doesn't refetch them.

One user hiding a genre or saying "Not for me" changes nothing for anyone else. Admins get no extra view of other
users' tastes. Every new table carries `user_id` with `ON DELETE CASCADE`, and every query filters on it, the way
`user_favorite_artists` and `discover_row_prefs` already do. Tests cover two users with opposite feedback getting
different feeds.

## "Make Discovery Yours": one place to set it all up

Today the onboarding banner (`PickArtistsBanner`) opens `PickArtistsModal`, where a user searches, picks and rates
artists, sees "More like your picks", and can share ratings with their media server. That stays the front door, and
each phase adds to it inside the same modal instead of new screens:

1. **Artists** (exists). Suggestions come from the phase 1 sources, so they keep working after Deezer.
2. **Genres** (phase 2). "What do you listen to?": a grid of tappable genre chips, the top ones pre-selected from
   the user's library and picks. Tap once to like, again to hide, again to clear. Liked genres feed the profile;
   hidden ones are the same as "Hide [genre]" from a card.
3. **ListenBrainz** (phase 4). If not linked: a short line, "Connect ListenBrainz for picks from your full listening
   history", with the token field and save action reused from `MusicIdentityCard`. Skippable; already linked shows
   "Connected as [name]".

Three steps, each skippable, with a step indicator and Back/Next, built from existing controls. Finishing rebuilds
Discover straight away. The same three sections show in Account (`FavoriteArtistsCard`) for changes later, and
`CustomizeRowsModal` links to them. `TasteSetupLine` keeps nudging until a user has done at least one step.

## Fitting into TrackSeerr

- **No new pages and no new widgets.** Everything lands in Discover rows, `DiscoveryCard`, the card's existing ⋯
  menu, `CustomizeRowsModal`, and the Tailored Mix editor.
- **Discovery feedback is not an exclusion.** "Not for me" or a muted genre only changes what Discover and mixes
  show. It never writes to `exclusions.py`, so the user can still search for, request, or play that music.
- **Nothing downloads because of feedback.** Requests and mix quotas work exactly as now.
- **One naming fold.** Artist keys go through `clean_library_name`, genre keys through a single new
  `normalize_genre` helper in `text_fold.py` (see repo invariant 9).

## Phase 1: similar-artist sources (replaces Deezer related artists)

Add one interface, `similar_artists(name, mbid, limit) -> list[SimilarArtist]` (name, MBID when known, score 0–1,
source), in a new `trackseerr/similar_artists.py`. Each call site listed under **Why**, plus the "More like your picks"
suggestions in the artist picker (`api/routes/account.py` `_related_suggestions`, ~line 511), calls it instead of
`get_related_artists`. Providers, merged by MBID or `clean_library_name` with scores combined:

1. **ListenBrainz similar artists** (keyless, built from listening data). Main source. Needs an MBID; library
   artists have one, others resolve through the MusicBrainz lookup already cached in `mb_metadata_cache`
   (`artist_lookup`). Before building, check the endpoint is stable enough: it is served from ListenBrainz Labs.
2. **MusicBrainz relationships** (members, side projects, collaborators) through the existing mirror. Low volume but
   precise, and it explains itself ("Side project of …").
3. **Deezer related artists**, kept while Deezer still answers, behind the `DEEZER_ENABLED` switch from #53.
4. **Last.fm similar artists**, last resort only. Used only when the admin has already set a Last.fm API key for
   scrobbling (`get_lastfm_credentials`), and only when the sources above return too few artists for a seed. No key
   means it is never called, and nothing in Discover depends on it. Last.fm access is heading toward paid, so no
   feature may need it.

Results are cached in `mb_metadata_cache` under a new `similar_artists` kind with a long expiry, so Discover builds
stay fast and polite to each source. Cards keep working when the artist has no `deezer:` id: they link by MBID or
name, the way library search does. `user_favorite_artists` gains an `mbid` column so picks no longer depend on a
`deezer_id`.

**Done when:** Discover and tailored mixes build with Deezer switched off, on the dev copy, with every row and mix
filled.

## Phase 2: clean genres on everything

- `normalize_genre` in `text_fold.py`: keep only names on MusicBrainz's official genre list (a bundled, periodically
  refreshed file), fold spelling (`nu-disco` = `nu disco`), drop places and free tags.
- A one-off recompute pass over `library_artists.genres` that stores the clean list next to the raw one (raw stays
  for display and Retag).
- Candidates outside the library get genres from the MusicBrainz artist lookup, cached like other lookups, fetched
  only for artists that actually appear in a row or mix.
- `compile_user_mix` applies `excluded_genres` for real once candidates carry genres, and the "not applied" log line
  goes away.

**Done when:** a mix with an excluded genre contains none of it, checked by hand on the dev copy.

## Phase 3: one-tap feedback

New table `user_discovery_feedback` (user_id, kind, target_type, target_key, display_name, created_at), with
`target_key` being the clean artist name, album key, or normalized genre.

| Action | Where | Effect |
|---|---|---|
| **More like this** | Card ⋯ menu | Adds the artist as a seed with extra weight; on a track card with ListenBrainz connected, also sends a "love" |
| **Not for me** | Card ⋯ menu | Hides the card from Discover and mixes and weakens the seed that produced it; on a track card with ListenBrainz connected, also sends a "hate" |
| **Hide [genre]** | Card ⋯ menu (lists the card's top genres) | Filters that genre out of Discover rows and all tailored mixes (merged into `excluded_genres` at build time) |

`CustomizeRowsModal` gains a short "Hidden from Discover" list (artists and genres) under the row order, each with an
**Undo**, built from the existing `ListRow` component. The feed rebuilds in the background after any change, with the
card disappearing straight away.

**Done when:** each action changes the next build in the expected way and Undo reverses it.

## Phase 4: taste profile, genre rows, and reasons

**Taste profile.** A per-user list of weighted artists and genres, kept in its own table (`user_taste_profile`) and
rebuilt with the For Me snapshot:

| Signal | Weight |
|---|---|
| Listens | Repeat plays count more; the last 30 days count more than the last 90; one-off plays count little |
| ListenBrainz history (when connected) | Same rules, fills in listening done outside TrackSeerr |
| Favorite artists | 1★ to 5★ map to a boost |
| Saved shows | Small boost to the artist |
| Feedback | More like this boosts; Not for me and hidden genres suppress |
| Liked genres (onboarding) | Boost those genres and seed artists from them |
| Library | Fallback seeds when there's no history (what `_similar_library_seeds` does today) |

Genre weights come from the weighted artists' clean genres.

**New rows** (new keys in `discover_layout.py` `ROW_GROUPS`, reorderable and hideable like any other row):

- *Because you listen to [genre]*: artists strong in one of your top genres, not in your library.
- *More [genre] for you*: a second top genre, same rule.

**Mixes.** The Tailored Mix editor gets an optional "Focus on genres" picker next to the existing exclude list, drawn
from your profile's top genres. Seeds then come from those genres.

**Reasons.** Each card carries a short line built from the signals that picked it, with no percentage scores (the
data is too thin for a number to mean anything):

- "Like Fontaines D.C. and IDLES"
- "Post-punk · you've played 40 post-punk tracks this month"
- "Side project of Thom Yorke"
- "Playing near you on 14 Feb"

It goes in the card's chevron details row, not the cramped end slot.

**Done when:** each user on the dev copy gets rows that match what they actually play, checked by hand per user.

## Phase 5: shows

`concert_events.performers_json` already stores full lineups.

- *On the bill*: support acts playing with artists you play or rated, when they aren't in your library.
- *Near you, your genres*: local shows whose headliner matches your top genres.

Both appear as cards in the existing Concerts section on Discover, using the current concert card, with the reason
line from phase 4.

## Phase 6: the taste map ("city at night")

**Status:** planned. Build after phases 1-5 have been used on the dev copy for a while.

### What it is

Your taste profile drawn as a city seen from orbit at night: think New York from the space station, or Tokyo in 1986.
Each genre is an island, and its lights are artists. Bright, dense districts are what you play most. Faint pinpricks
out at the edges and across the water are artists TrackSeerr thinks you'd like but you don't own yet. Thin lines
join similar artists, like roads and bridges between districts.

It isn't a new tool. It's a picture of what Discover already uses to pick music for you, and you can steer Discover
from it.

### Where it lives

A **Feed / Map** toggle at the top of Discover (`SegmentedChoice`, the same control used elsewhere). No new page
and no new nav entry. The feed stays the default and the accessible way in.

### Look (TrackSeerr's obsidian theme, as a night city)

- **Ground:** the obsidian page background, with a faint scan-line/CRT texture at very low opacity. That's the
  1986 feel, matching the tape-deck UI.
- **Your music:** warm sodium-amber lights in the house accent colour (`#e5a00d`). Brightness and density follow
  play weight, so your core genres glow like a downtown.
- **To discover:** small cool-white points, dimmer, at the edges of each island and in the water between islands.
- **Hidden genres:** dark water. Their islands aren't drawn.
- **Links:** hairline amber lines at low opacity, brighter on hover or tap.
- **Labels:** genre names in the house mono font, small uppercase, like district names on a map. Artist names only
  when zoomed in or tapped.
- **Colour rules:** green and blue are not used on the map. They already mean "in library" and "working on it" in
  the status lights, so the map keeps to amber and white. No pulsing or animated lights; only a short fade when you
  zoom.

### How it behaves

- **Window switch:** "30 days / This year / All time" changes the profile window, so you can watch your taste
  move. The layout stays put; only the brightness changes.
- **Tap an artist light:** a small card with the reason line ("Like Radiohead"). Your artists open their library
  page; new ones open the discovery artist page. The same ⋯ actions as Discover cards: More like this, Not for me.
- **Tap a genre island:** zoom in, with "Like" / "Hide" for that genre (the same feedback as the onboarding chips).
- **Phone:** pinch to zoom and drag to pan. It opens zoomed out on genre islands only (about 12 islands, 150
  lights) and adds artist lights as you zoom in.

### Data and layout (kept simple to maintain)

- **One endpoint:** `GET /api/discovery/map?window=30d|365d|all` returns `genres` (name, weight, x, y, radius),
  `artists` (name, genre, weight, owned, discovery id, reason, x, y) and `links` (pairs with score). It's built
  from `taste_profile.build_taste_profile` plus the cached `similar_artists` lists, so there are no new sources or
  keys.
- **Positions are computed on the server and stay stable.** Genres sit on a spiral by weight. Each artist's spot
  is seeded from a hash of its name within its genre's island, so the city doesn't rearrange itself between
  visits. There's no physics simulation and no graph library.
- **Cached with the Discover snapshot**, rebuilt when it rebuilds. Capped at about 30 genres, 400 artists and 800
  links.
- **Drawn on one `<canvas>`** with plain 2D drawing: radial-gradient sprites for the glow, additive blending for
  dense districts. That needs no new frontend dependency. It goes through a hook (`useTasteMap`) and a presentational
  `TasteMapCanvas`, following the frontend skill.
- **Per user:** like everything else in #54, the map shows only the signed-in user's own profile.

### Done when

On the dev copy, each user's map shows their actual top genres as the brightest islands. Tapping a light and using
More like this / Not for me changes the next Discover build. The map is smooth at 60 fps on a mid-range phone at
the default zoom.

## Not doing

- Nothing that needs Last.fm or any paid service; Last.fm is an optional last resort only.
- No paid recommendation services, no outside tracking, no account TrackSeerr requires.
- No downloads triggered by feedback.
- No percentage "match" scores.
- No new Discover page or new card style.

## As built (2026-12-24)

Where the build differs from the plan above:

- **No stored clean-genre column.** Clean genres are computed when needed (`tag_options.clean_genres`, `artist_genres.artist_genres`) from the bundled MusicBrainz genre list, so no migration rewrites library rows.
- **Taste profile is computed, not stored.** `taste_profile.build_taste_profile` runs once per Discover build; the snapshot caches the result.
- **Favorite artists have no MusicBrainz ID column yet.** `similar_artists` looks the ID up from the name (cached).
- **Cards must open an artist page**, which today only accepts Deezer or iTunes ids, so recommendations that resolve to neither are dropped. Opening artist pages by MusicBrainz ID belongs with #53.
- **ListenBrainz love/hate sync from track cards is not built.** It needs the recording ID on track cards; left for a follow-up.
- **Shows**: TrackSeerr only stores shows for library artists, so phase 5 ranks and explains those (`show_taste.annotate_shows`, `sort=for_you`) rather than finding shows by new artists. Support acts appear only when the listing provider sends a lineup.
- **Popularity bias**: ListenBrainz similar artists lean popular (Radiohead → The Beatles, Pink Floyd). Watch whether Discover feels generic; damping popular names is the next tuning step.
