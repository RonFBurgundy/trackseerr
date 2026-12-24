# Roadmap

What we plan to build next. This is a plan, not a promise. Order and scope can change.

To ask for something, [open a feature request](https://github.com/RonFBurgundy/trackseerr/issues/new?template=feature_request.md).

## Planned

- **1.0.0 release.** Tagged releases started with 0.10.17 (2026-12-11). 1.0.0 is next: from then on, updates keep your settings and data in place and the API stays stable.
- **Tracks as a full library list** (after 1.0). On computers, the Tracks tab gets more columns (track number, length, year, genre, format), a column picker, click-to-sort headers and a quick filter box.
- **Your own Discover rows** (after 1.0). You can already hide and reorder Discover rows. Next: build rows from sources you choose: Apple Music and Deezer charts by country, a Deezer, YouTube Music or public Spotify playlist, ListenBrainz or Last.fm charts and playlists, a pinned "Because you listen to" artist, a genre or tag, one of your smart collections, or an RSS or JSON feed. Each person keeps their own rows. Billboard has no free API, so it is not on the list.
- **Spotify account sign-in.** With your own Spotify API keys, sign in to Spotify to sync your private and collaborative playlists and Liked Songs. Public playlists already work with or without keys.

## Being considered

- **More ways to collect.** Building on "Getting it myself" and the inbox folder: check CD rip logs (AccurateRip, CUE files) and pick the exact MusicBrainz release from the disc, sync your Discogs collection and wantlist, and offer to import albums from your Bandcamp collection.
- **"I bought it" for requesters.** Let a user who bought an album upload the files to fill their own request, held for admin review before anything reaches the library.
- **Tidal playlists.** Import Tidal playlists by link, like Spotify and Deezer.
- **Emby.** Emby shares most of its API with Jellyfin, so support could reuse the Jellyfin adapter. On hold until someone asks for it.
- **Apple Music playlists.** Import Apple Music playlists by link.

## Not planned

- **Downloading from streaming services** (Tidal, Spotify, Deezer, and others). This breaks their terms of service. TrackSeerr downloads only through the download clients and indexers you set up.

## Recently done

- Upcoming shows near you on Discover and artist pages, with Add to calendar.
- Getting it myself, an inbox folder for rips and purchases, Listen & buy links, At home (CDs, vinyl and tapes you own), and a record of where each file came from.
- Approve or reject selected requests together, and edit permissions for several users at once.
- Discover as one scrolling page, with rows each user can hide and reorder.
- Fingerprint checks and MusicBrainz linking right after import.
- Playlist songs show when they're already requested, downloading or monitored.
- Exclusions: never request, add or search an artist, album or song.
- Songs inside torrent packs can be found and downloaded on their own.
- Compilations filed under Various Artists, named by series or label if you like.
- YouTube Music playlists by link.
- Health checks with admin alerts, and a navigation search that finds every settings card.
- Add and monitor artists straight from the Library or a Discover artist page.
- Approved requests show up as Missing right away; the Requests page is paged and shows where each request came from (manual, playlist, discography, and so on).
- MusicBrainz release matching and library-wide retagging with MusicBrainz IDs.
- Smarter renames: AcoustID checks for risky moves, relinking misidentified files, Lidarr-style artist folders.
- Soulseek (slskd) as a download source, with whole-folder album grabs and peer tuning.
- Manual search, release history, and rejecting a bad release.
- Smart collections and library filters (genre, decade, country, and more).
- Release calendar with an iCal feed.
- Per-user notifications: in-app inbox and browser push.
- Backup and restore, a "What's new" changelog, and update checks.
- Tasks page with pause, resume and cancel.
- Playlist missing tracks are requested automatically, and users can fix unmatched songs.
- Lidarr-compatible API so Prowlarr can sync indexers; fast Lidarr library import with a report.
- More download clients (Transmission, Deluge, NZBGet).
- Jellyfin and Subsonic servers (Navidrome, Gonic, Airsonic), and running with no media server.
- Local accounts with invites and two-factor authentication.
- Two-container setup for internet exposure.
- Quality, metadata, delay, and release profiles, and custom formats.
- Per-indexer seeding rules and seed cleanup.
- Library health check against the media server.
- AcoustID fingerprint matching on import.
