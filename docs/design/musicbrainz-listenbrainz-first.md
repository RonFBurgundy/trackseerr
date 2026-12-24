# MusicBrainz & ListenBrainz First (Deezer and iTunes as fallbacks)

**Status:** Planned 2026-12-24 (Ron approved) · **Backlog:** #56 · **Supersedes the prep plan in** #53 (Deezer shutdown)

## Why

Deezer will end unauthenticated access to its public API in January 2027 (community manager, 2026-12-19). iTunes
search is throttled and unreliable. MusicBrainz (through the BrainzMash mirror at 10 req/s) and ListenBrainz now cover
almost everything Discover needs, and are free and open. TrackSeerr should run entirely on them, with Deezer and iTunes
only as fallbacks that can be switched off.

## What moves

| Feature | Today | After |
|---|---|---|
| Discover search (artists, albums, songs) | Deezer, iTunes fallback | MusicBrainz search (mirror); Deezer/iTunes only when MusicBrainz has nothing |
| Trending / charts | Deezer charts (+ some ListenBrainz charts) | ListenBrainz sitewide charts |
| New releases | Deezer | ListenBrainz fresh releases + MusicBrainz release groups |
| New/Soon release rows | Deezer album search per album (≈4.4 s of a warm build) | MusicBrainz release-group lookup (cached) |
| Album / artist pages | MusicBrainz-first for MB ids; one canonical artist page (done 2026-12-24) | Everything resolves to MusicBrainz ids |
| Artist pictures | Deezer picture / album cover fallback | Wikidata/Wikimedia Commons image (same Wikidata link as the fame score), album cover fallback |
| Top tracks | ListenBrainz, Deezer fallback | ListenBrainz (token-backed), Deezer fallback |
| Similar artists | ListenBrainz/MusicBrainz, Deezer/Last.fm fallback (done #54) | unchanged |
| Song previews | removed 2026-12-24 | Listen & buy (YouTube Music + stores) |
| Stored `deezer:`/`itunes:` ids | used as-is | admin-started relink task to `musicbrainz:` ids where the match is certain; safe to run twice |
| Deezer playlist import | Deezer only | **kept until Deezer breaks it** (Ron, 2026-12-24); then a clear "Deezer no longer allows this" message instead of silent failures |

## Switches

Settings → Metadata Sources gets two toggles: **Deezer fallback** and **iTunes fallback** (both on by default until the
shutdown). Every Deezer/iTunes call goes through one gate that honours them. When a source fails repeatedly (as the
ListenBrainz cool-down does), it pauses itself and the admin alert tray says so.

## The ListenBrainz token

One saved ListenBrainz token on the server (an admin's) makes TrackSeerr's shared, public lookups reliable:
ListenBrainz limits anonymous requests per IP and refused them on a live instance (401s, 2026-12-24). The token only
identifies TrackSeerr for public, read-only lookups (similar artists, top tracks, listener counts, similar listeners).
It never reads or writes anyone's personal data: each user's scrobbles and personal recommendations always use that
user's own token, and other users never see anyone else's listens.

Each user who connects their own ListenBrainz account additionally gets: "Picked by listeners like you", listeners-like-you
Hidden gems, ListenBrainz picks and recommendations, and scrobbling.

To make this obvious:
1. User guide section "Connect ListenBrainz" (plain English): what it unlocks for you, what the server token does for
   everyone, how to get a token.
2. Health check: an admin alert when no ListenBrainz token is saved anywhere on the server.
3. The per-user nudge in Make Discovery Yours gets a one-line reason.

## Phases

1. **Gate + switches + health check + docs** (small): one Deezer/iTunes gate, the two toggles, the token health check,
   the guide section.
2. **Search on MusicBrainz**: Discover search via MusicBrainz release groups / artists / recordings; ranking by match
   score + fame score; Deezer/iTunes fallback.
3. **Charts and new releases on ListenBrainz**, and the New/Soon rows on MusicBrainz release groups.
4. **Artist pictures from Wikidata/Commons.**
5. **Relink task** for stored `deezer:`/`itunes:` ids (admin-started, narrow, safe to run twice).
6. **Deezer playlist import**: detect the shutdown (auth/410/403 answers) and show a clear message; no other change.

Each phase: dev-copy before/after on real data, scoped tests per handoff, one full suite (dark-knight), changelog line,
guide update.
