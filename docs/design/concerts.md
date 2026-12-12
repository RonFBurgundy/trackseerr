# Concerts: upcoming shows near you

Status: shipped on dev 2026-12-11/12 (all slices, plus SeatGeek and Edmtrain). User guide: [docs/CONCERTS.md](../CONCERTS.md). Orchestrator-maintained.

## Goal

Show each user upcoming concerts by artists in the library, near where they live. A Discover row "Upcoming shows
near you", an "On tour" strip on artist pages, a pink "Tickets" out-link, and "Add to calendar", which saves the show
to TrackSeerr's Calendar and to a private per-user calendar feed (.ics) phones can subscribe to.

## Decisions

- **Per-user location**: city picked from a search (geocoded once on save) + radius in km, in Account. No location
  set = no concerts row for that user. Coordinates stay on the server; other users never see them.
- **Daily per-city pull, not per-artist**: one refresh task fetches music events around each distinct saved location
  (locations rounded so near-identical cities share a pull), then matches performers to library artists locally.
  MusicBrainz is the exception (artist-keyed) and only runs for the most-played/most-owned artists as a fallback.
- **Matching**: performer MBID when the provider gives one (MusicBrainz), otherwise the shared name fold
  (`storage_common.clean_library_name`). Never fuzzy-match across different names.
- **Duplicates**: the same show from two providers (same matched artist, same local date, venue name folded) is one
  card; prefer the provider with a ticket URL, list the other as a second source.
- **Resilience**: per-provider backoff; one provider failing never empties the row. Provider health on Status.
- **Keys**: admin enters them in Settings → Metadata Sources, masked like the AcoustID key. Providers without a key
  are skipped quietly.
- **Official APIs only.** No scraping.

## Providers

| Provider | Key | Notes (probed 2026-12-11) |
|---|---|---|
| Ticketmaster Discovery | free key, 5000 calls/day | Primary. `latlong` + `radius` + `classificationName=music`. Includes TicketWeb/Universe. |
| Showpass public discovery | none | Works server-side. `categories=music` (~1,500 events, mostly Canada); no geo filter, so page all (50/page) and filter by distance locally using `location.position`. `artists` is filled on about a third of events; otherwise match the event name. |
| SeatGeek | client id, approval | Shipped 2026-12-11, same provider interface. |
| Edmtrain | assigned key | Shipped 2026-12-11 (17b3885a), EDM. Sends the state as well as lat/lng. |
| MusicBrainz events | none | Artist-keyed (`arid:`) with performer MBIDs; place has no coordinates without a second lookup. Fallback only, 1 req/s. |
| Open-Meteo geocoding | none | City search for the Account location picker. |

Not usable: Bandsintown (partner app id), Songkick (closed), Eventbrite search (shut 2020), RA/DICE (partner-only).

## Slices (each one handoff, in order)

1. **Data layer**: v127 migration + snapshot (location, events, event artists, saved shows, provider keys),
   `concert_store.py` mixin, tests.
2. **Location + keys**: Open-Meteo geocoding, `GET/PUT /api/account/location`, location search, three provider key
   settings with masking.
3. **Providers + refresh**: Ticketmaster, Showpass, MusicBrainz clients behind one interface; daily `concert_refresh`
   task (group: Discover); matching, dedupe, prune past shows; provider health.
4. **API**: For Me row `shows`, artist `GET .../shows`, save/unsave show, Calendar items for saved shows, per-user
   .ics feed with a revocable token + per-show .ics download. Gateway allowlist for every user route.
5. **Frontend** (two handoffs): Account location + Metadata Sources keys; Discover row cards, artist "On tour",
   Calendar marker, Add to calendar, .ics subscribe link.
