# Recommendation Engine: Scored Picks, Hidden Gems and Song-Level Recommendations

**Status:** Planned 2026-12-24 (Ron approved all five parts) · **Backlog:** #55 · **Builds on:** #54 (taste profile & feedback), #53 (Deezer shutdown)

## Why

#54 gave Discover the right inputs: ListenBrainz/MusicBrainz similar artists, a weighted taste profile, clean
genres on every candidate, and one-tap feedback. What it does not have is a good *ranker*. Today a candidate's place
is decided by one of two crude rules:

- the similar row counts how many seeds point at an artist (`for_me.py` `_build_similar_row`, ~line 939: `scores[clean] += 1`);
- every other path takes the provider's order for one seed (`similar_artists._merge`, ~line 164: best single score
  plus a small boost per extra provider).

So the same few well-known neighbours come up for everyone, ListenBrainz sometimes strays out of genre (it is built
from co-listening, so a hip hop seed can surface a pop act many people also play), and there is no notion of
"this one is less known but fits you". Mixes pick songs as "similar artist's top 5 tracks"
(`tailored_mixes._discovery_by_seed`, ~line 176), which by construction is the most-played material.

Aurral (a comparable self-hosted app) gets noticeably better picks from the same free data with a scoring model
(read 2026-12-24 from its `lib/recommendationPipeline.ts`): seed weights by signal source, per-candidate sums across
seeds, a genre-tag fit term, seed-consensus, a novelty bonus and a popularity penalty, plus a feed that starts close
and drifts further out. Its popularity penalty is only a proxy (it has no listener counts), and it moved to Deezer for
genre fidelity — which we cannot do, because Deezer's open API ends in January 2027 (#53).

We can do one better on both: we have MusicBrainz genres for genre fidelity and ListenBrainz listener counts for real
popularity, and ListenBrainz runs real collaborative filtering for songs.

## Goals

1. Picks that stay in the user's lane (genre fidelity) without Deezer.
2. A real "hidden gems" notion: strong fit, few listeners.
3. Song-level recommendations from people who listen like you (collaborative filtering), not just top tracks.
4. Further discovery through two hops, still in lane.
5. Feedback that generalises, a feed that starts familiar and explores, and no stale cards.

Non-goals: audio analysis (sound/tempo matching), training our own model, any new paid or keyed service.

## One scoring model, used everywhere

New module `trackseerr/recommend.py` owns candidate scoring. Every artist-recommendation path calls it instead of
ranking on its own: Discover "Because you like", genre rows, similar row, spotlight, the taste map's discover
points, and the discovery half of tailored mixes.

### Seeds

Seeds come from `build_taste_profile` (already weighted by listens, favourites, saved shows, feedback). Each seed
carries a *source weight* on top of its profile weight, so explicit signals count more than passive ones:

| Source | Weight |
|---|---|
| "More like this" | 1.5 |
| Favourite artist | 1.4 |
| ListenBrainz / local listens (recent) | 1.3 |
| Library only | 1.0 |
| Chart starter (cold start) | 0.5 |

"More like this" seeds are capped at ~20% of the seed set so one tap cannot take over the feed.

### Per-candidate score

For every candidate, summed over all seeds that produce it:

- **Similarity** = provider match (0..1) × seed weight × 100.
- **Genre fit** = overlap between the candidate's MusicBrainz genres and (a) the seed's genres and (b) the user's
  genre profile, capped. Uses `memo_artist_genres` / `genres_hit` and `genre_key` from `text_fold` (invariant 9).
- **Consensus** = bonus for each additional seed pointing at the candidate (capped).

Then once per candidate:

- **Lane gate**: a candidate whose genres share nothing with any seed or the profile is dropped (or, if it has no
  genres at all, kept with a penalty). This is the fix for ListenBrainz drift.
- **Popularity** (part 2) and **novelty** terms.
- **Feedback** adjustments (part 5).

`total = similarity + genre_fit + consensus + novelty − popularity_penalty + feedback`

Every pick keeps its parts (`score_parts`) so reason lines stay honest ("Like X and Y", "Hidden gem · deep house")
and tests can assert on them.

### Modes

Three weightings of the same parts, chosen per row, not a user setting at first:

| Mode | Use | Similarity | Genre fit | Novelty | Popularity penalty |
|---|---|---|---|---|---|
| Close | "Because you like", opening picks | 1.2 | 0.9 | 0.6 | 0.7 |
| Balanced | genre rows, map | 1 | 1 | 1 | 1 |
| Deeper | Hidden gems row, "Further out" | 0.7 | 1.15 | 2 | 1.4 |

## Part 1 — scoring model and lane gate

- Add `recommend.py` with `score_candidates(db, discovery, profile, view, *, mode, limit, exclude) -> list[Pick]`.
- Port the five Discover row builders and `_discovery_by_seed` to it. Rows keep their titles; only the order and
  filtering change.
- Similar-artist lists are already cached (`similar_artists:v2:*`); genre lookups are memoised per build. No new
  network calls in this part.
- **Genre families (added after measuring):** exact MusicBrainz genre keys are too strict. On the dev copy only 26%
  of Ron's current picks share an exact top-3 genre with their seed, and good picks fail (Bad Religion for The
  Offspring: "hardcore punk" vs "pop punk"). The lane gate therefore matches on exact genre *or* genre family
  (`artist_genres.genre_family`: punk, metal, hip hop, soul, electronic, … then broad rock/pop/indie), top 5 genres.
- **Seed weights** come straight from the taste profile, which already weights "more like this" (+4), favourites
  (rating × 1.5), saved shows and recent listens; the table above is expressed through those, normalised to 0.5–1.5.
- **Done when:** on the dev copy, for Ron's account, the share of artist picks whose genres (exact or family) match
  their seed rises clearly from the baseline (26% exact-key on 2026-12-24; script in the handoff notes), spot checks
  of dropped picks show they were off-genre, and no row loses more than a third of its items to the lane gate.

## Part 2 — real popularity and a "Hidden gems" row

- ListenBrainz popularity API: batch listener counts per artist MBID (`/1/popularity/artist`; confirm the exact
  request and fields against the live API in the handoff scouting). Cache per artist for 7 days in the metadata
  store; one batched request per build, inside the BrainzMash/ListenBrainz rate limits.
- `popularity_penalty` grows with log(listeners) relative to the candidate set (so it works for niche and
  mainstream users alike); artists with unknown counts get the median.
- New Discover row **"Hidden gems"**: Deeper mode, listener count in the bottom third of the candidate pool, genre
  fit above a floor. Reason line: "Hidden gem · <genre> · like <seed>".
- **Done when:** the Hidden gems row is filled for Ron's account with artists whose listener counts are below the
  row median of "Because you like", and a spot check of 10 shows they are in lane.

## Part 3 — song recommendations from listeners like you

- ListenBrainz collaborative filtering (`/1/cf/recommendation/user/{username}/recording`) — already fetched by
  `listening_playlists.listenbrainz_recommendations` (~line 309) and already shown as the Discover track row
  "Recommended for you" (`for_me.build_rows_with_meta`). Part 3 adds the missing uses below; cache per user 24 h.
- Use it in three places:
  - rename the existing "Recommended for you" row to **"Picked by listeners like you"** and make it honour hidden
    artists/genres;
  - tailored mixes: CF recordings become a discovery source alongside similar-artist tracks, preferred when the
    user has a ListenBrainz username;
  - the scorer: artists that appear in the user's CF recordings get a CF bonus.
- Mix song choice for similar artists changes from "top 5" to a spread: one or two top tracks plus tracks ranked
  6–25 (deeper cuts), still from ListenBrainz popularity.
- Users without ListenBrainz keep today's behaviour.
- **Done when:** for a ListenBrainz-connected user on the dev copy, the row shows ≥ 10 tracks not in the library,
  and a generated mix (dry run, no push) contains CF tracks.

## Part 4 — two-hop discovery

- For the strongest first-hop picks (top ~15), fetch *their* similar artists (cached; capped calls per build).
  Second-hop candidates get similarity × 0.5 and must pass the lane gate against the *original* seed.
- They feed Deeper mode only (Hidden gems, "Further out"); Close mode never shows them.
- Reason line: "Via <first hop>".
- **Done when:** second-hop picks appear only in deeper rows, every one passes the lane gate, and the build time
  for a warm cache stays within 20% of today (the Discover warm-up absorbs cold builds).

## Part 5 — learning, feed order, freshness

- **Feedback generalises:** "More like this" on X also lifts candidates that share genres or seeds with X
  (smaller than the direct lift); "Not for me" lowers them. Direct hides stay absolute.
- **Close → further feed:** the main Discover list orders picks by position: first 10 lean Close, drifting to
  Deeper by ~36, with every 6th slot pulled back to a close match.
- **Freshness:** track how often each card was shown per user without a tap; after 3 builds with no engagement it is
  rested for 2 weeks. New picks get a small boost on first appearance. Stored per user (new table, migration +
  `storage_schema.sql`).
- **Done when:** a card shown 3 times untouched is gone on the next build and back after two weeks (time-shifted
  test), and a "Not for me" on one artist visibly lowers its genre-mates in the next build (before/after rank list).

## Order and dispatch

Parts 1 → 2 → 3 → 4 → 5, each one backend handoff (with tests) followed by a small frontend handoff where a row or
reason line is new (Hidden gems, Picked by listeners like you). Part 1 is the base all others plug into; 2 and 3 are
independent of each other once 1 lands and may run in parallel worktrees.

Every part: verify on the dev copy against real data (counts before/after, hand-check picks), scoped tests per
handoff, one full suite before push, changelog line at merge, user guide update (`docs/USERS_AND_REQUESTS.md`
"Discover and the taste map").

## Risks

- **Over-filtering:** the lane gate can starve users with sparse genre data. Mitigation: no-genre candidates are
  penalised, not dropped; rows fall back to Balanced if they end up short.
- **API load:** popularity and two-hop add requests. Batched, cached (7 days popularity, existing similar-artist
  TTL), and run by the Discover warm-up, not on page open.
- **ListenBrainz CF gaps:** CF needs enough listening history and refreshes on ListenBrainz's schedule; an empty
  answer simply means the row is hidden.
- **Taste-map cache:** scores change the map's discover points; bump the map cache key when Part 1 lands.

## Hidden gems engine (Ron, 2026-12-24: build all nine)

Goal: the feeling of stumbling on something you love and had never heard. Other engines optimise for broad engagement
(popular drift) or show raw co-listening. Ours seeds from the user's rarest loves and weights rare overlap.

1. **Niche seeds** — seed from the user's favourite/listened artists with the *lowest* ListenBrainz listener counts
   (bottom half of their own taste), not their biggest artists.
2. **Rare-overlap weighting** — a similarity edge counts more when both ends are small:
   `weight = match × idf(seed) × idf(candidate)`, `idf = 1 / log10(users + 10)`.
3. **Gem-of-gem** — second hop from the strongest first-hop gems, ×0.5, lane-gated (genre tree) against the original seed.
4. **Quality floor** — at least one album or EP in MusicBrainz, at least one genre, cover art for some release.
5. **Never heard** — drop artists in the library, in listens, in favourites, or already shown as a gem 3+ times
   without a tap (shown history table).
6. **New and small** — one slot band for artists whose first release is ≤ 3 years old (MusicBrainz release groups).
7. **Wildcard** — one pick from a genre *adjacent* to the profile but not in it, backed by ≥ 2 niche seeds.
8. **Learns** — gem events (shown, opened, requested, more-like, hidden) per user; artists similar to opened/requested
   gems get a boost next build; hidden ones suppress their neighbours.
9. **Listeners like you** — ListenBrainz `/1/user/{name}/similar-users` (verified: pappa-ron has a list), then each
   neighbour's public top artists (`/1/stats/user/{name}/artists`); keep small, in-lane, never-heard artists, weighted
   by neighbour similarity. Cached 24 h per user; token sent.

Data: `user_gem_events` (migration v138, also in `storage_schema.sql`). Row: "Hidden gems", 20–30 cards, reason lines
say why ("Loved by listeners like you", "Via <gem>", "New · deep house", "Wildcard · near <genre>").

Build order: G1 core (1, 2, 4, 5 + events table + row) and G4 neighbours provider (9) in parallel → G2 (3, 6, 7) →
G3 learning (8, with frontend event hooks) → integrate 9 into the row.
