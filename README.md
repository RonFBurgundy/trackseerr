<p align="center">
  <img src="unraid/trackseerr.png" alt="TrackSeerr Logo" width="180">
</p>

# TrackSeerr

[![CI](https://github.com/RonFBurgundy/trackseerr/actions/workflows/ci.yml/badge.svg)](https://github.com/RonFBurgundy/trackseerr/actions/workflows/ci.yml)
[![Docker](https://github.com/RonFBurgundy/trackseerr/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/RonFBurgundy/trackseerr/actions/workflows/docker-publish.yml)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE.md)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/release/python-3120/)
[![Status: 1.0.0 cued up](https://img.shields.io/badge/status-1.0.0%20cued%20up-brightgreen.svg)](#status)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-support-555555?logo=ko-fi&logoColor=white)](https://ko-fi.com/ronfburgundy)

TrackSeerr is a self-hosted music request and library manager. Your users find music and ask for it. TrackSeerr gets it, files it, and puts it on your media server, along with their playlists.

It works with Plex, Jellyfin, and Subsonic servers such as Navidrome. It can download music on its own, or hand the work to Lidarr if you already use it.

<p align="center">
  <a href="docs/screenshots/desktop-discover-map-zoom.png"><img src="docs/screenshots/desktop-discover-map-zoom.png" width="720" alt="The Discover taste map for the last 30 days: genres as islands of lights with artist names"></a>
</p>

## Highlights

- **Discover.** New albums, charts and picks based on what you listen to, and a map of your taste by genre.
- **Requests.** Users ask for a song, an album or a whole artist. You set quotas and approve requests.
- **Playlists.** Import from Spotify, Deezer, YouTube Music, Last.fm or ListenBrainz. TrackSeerr keeps them in sync on your media server.
- **Downloads.** Usenet, torrents or Soulseek, picked to match your quality settings. Or let Lidarr do it.
- **Library.** Tags, cover art and file names fixed for you. AcoustID checks the audio, so a wrong file is caught before it is renamed.
- **Safety.** Backups, a recycle bin, a quarantine for suspicious downloads. Files still seeding are never touched.

<details>
<summary><strong>More screenshots</strong></summary>

Desktop

<p>
  <a href="docs/screenshots/desktop-discover.png"><img src="docs/screenshots/desktop-discover.png" width="260" alt="Discover feed" title="Discover feed"></a>
  <a href="docs/screenshots/desktop-discover-map.png"><img src="docs/screenshots/desktop-discover-map.png" width="260" alt="Taste map, Timeline view" title="Taste map, Timeline view"></a>
  <a href="docs/screenshots/desktop-artist.png"><img src="docs/screenshots/desktop-artist.png" width="260" alt="Artist page" title="Artist page"></a>
  <a href="docs/screenshots/desktop-library-albums.png"><img src="docs/screenshots/desktop-library-albums.png" width="260" alt="Library albums" title="Library albums"></a>
  <a href="docs/screenshots/desktop-tracks.png"><img src="docs/screenshots/desktop-tracks.png" width="260" alt="Tracks list with an artist open" title="Tracks list with an artist open"></a>
  <a href="docs/screenshots/desktop-library-artists.png"><img src="docs/screenshots/desktop-library-artists.png" width="260" alt="Library artists" title="Library artists"></a>
  <a href="docs/screenshots/desktop-activity.png"><img src="docs/screenshots/desktop-activity.png" width="260" alt="Download queue" title="Download queue"></a>
  <a href="docs/screenshots/desktop-wanted.png"><img src="docs/screenshots/desktop-wanted.png" width="260" alt="Missing" title="Missing"></a>
</p>

Phone

<p>
  <a href="docs/screenshots/mobile-discover.png"><img src="docs/screenshots/mobile-discover.png" width="140" alt="Discover feed" title="Discover feed"></a>
  <a href="docs/screenshots/mobile-discover-map.png"><img src="docs/screenshots/mobile-discover-map.png" width="140" alt="Taste map, Timeline view" title="Taste map, Timeline view"></a>
  <a href="docs/screenshots/mobile-discover-map-zoom.png"><img src="docs/screenshots/mobile-discover-map-zoom.png" width="140" alt="Taste map, zoomed in" title="Taste map, zoomed in"></a>
  <a href="docs/screenshots/mobile-artist.png"><img src="docs/screenshots/mobile-artist.png" width="140" alt="Artist page" title="Artist page"></a>
  <a href="docs/screenshots/mobile-tracks.png"><img src="docs/screenshots/mobile-tracks.png" width="140" alt="Tracks on a phone" title="Tracks on a phone"></a>
  <a href="docs/screenshots/mobile-library-albums.png"><img src="docs/screenshots/mobile-library-albums.png" width="140" alt="Library" title="Library"></a>
  <a href="docs/screenshots/mobile-wanted.png"><img src="docs/screenshots/mobile-wanted.png" width="140" alt="Missing" title="Missing"></a>
</p>

All pictures are in [docs/screenshots](docs/screenshots/).

</details>

## Quick start

You need Docker and a folder for your music.

```yaml
services:
  trackseerr:
    image: ghcr.io/ronfburgundy/trackseerr:latest
    container_name: trackseerr
    restart: unless-stopped
    ports:
      - "5250:5250"
    volumes:
      - ./appdata:/config
      - /path/to/data:/data   # holds media/music and downloads
    environment:
      - PUID=1000
      - PGID=1000
      - TZ=Etc/UTC
      # With Plex: the server owner signs in with Plex
      - PLEX_URL=http://192.168.1.100:32400
      - PLEX_TOKEN=your_plex_token
      # Without Plex: sign in as "admin" with this password instead
      # - ADMIN_PASSWORD=change-me-to-12-or-more-characters
```

Run `docker compose up -d` and open `http://<server-ip>:5250`. Media servers (several at once if you like), download clients, indexers and Lidarr are all set up in the web UI.

| Setup | Use it when | Guide |
|---|---|---|
| Single container | TrackSeerr is only reachable on your LAN, a VPN, or Tailscale | [Install guide](docs/INSTALL.md#single-container) |
| Two containers | TrackSeerr is reachable from the internet | [Install guide](docs/INSTALL.md#two-containers) |
| Unraid | You run Unraid | [Unraid guide](docs/UNRAID_INSTALL_GUIDE.md) |

<details>
<summary><strong>Which image tag?</strong></summary>

`:latest` is the stable release. `:dev` is the testing channel. It updates whenever a change passes the tests, and it can break. Most people should stay on `:latest`. Each `:dev` build is also tagged `:dev-<commit>` so you can go back to an exact build.

</details>

## Status

1.0.0 is cued up. TrackSeerr now has official access to the BrainzMash MusicBrainz mirror, the last thing 1.0.0 was waiting on. The newest tagged release is 0.13.7 ("Discovery"), and the `:dev` image has what is coming next.

Settings and the API have held steady since 0.7.7, but until 1.0.0 that is not a promise. Updates only play forward: you can't roll back to an older version, so take a backup before you update.

## What it Do

<details>
<summary><strong>Discover and the taste map</strong></summary>

One scrolling page of music you don't have yet: albums just out or coming soon from your artists, charts and new releases, ListenBrainz and Last.fm picks, hidden gems, and "Because you listen to…" rows built from your listening, favourite artists and genres. Each card says why it is there. Tap ⋯ on a card for **More like this**, **Not for me** or **Hide genre**. Each user can hide and reorder rows.

Press **Map** to see your taste drawn as a city at night. Each genre is an island. Amber lights are artists you play, gold ones are artists you liked, and white points are artists to discover. Pick 30 days, this year or all time, zoom in to read the names, and tap any light to open it.

Picks made from what you play, Hidden gems, charts, and a taste map of your genres that you can scroll back through the years. Similar artists come from ListenBrainz and MusicBrainz, with no API keys needed. [Connect ListenBrainz](docs/USERS_AND_REQUESTS.md#connect-listenbrainz) for much better picks, and [bring your Spotify or YouTube Music history](docs/LISTENING_HISTORY.md) so Discover knows your taste from day one. See the [Discover guide](docs/DISCOVER.md).

</details>

<details>
<summary><strong>Upcoming shows</strong></summary>

Pick your city and how far you'll travel, and Discover lists concerts by artists in your library, with ticket links. Artist pages show when an artist is on tour. Save a show to the calendar or subscribe to it from your phone. Listings come from Ticketmaster, SeatGeek, Edmtrain (free keys), Showpass and MusicBrainz. See [Upcoming shows near you](docs/CONCERTS.md).

</details>

<details>
<summary><strong>Requests and users</strong></summary>

Users request a track, an album, or a whole discography. You set quotas and approve requests, or let trusted users skip approval. Users sign in with Plex or with a local account, and each has their own requests, playlists, quotas and scrobbling. See [Users and requests](docs/USERS_AND_REQUESTS.md).

</details>

<details>
<summary><strong>Playlists</strong></summary>

Import playlists from Spotify, Deezer, YouTube Music, Last.fm, ListenBrainz, or plain text. TrackSeerr matches them to your library, keeps them in sync, and pushes them to your media server for each user. See [Playlists](docs/PLAYLISTS.md).

</details>

<details>
<summary><strong>Getting the music</strong></summary>

Search Usenet and torrent indexers, or Soulseek, and download through SABnzbd, NZBGet, qBittorrent, Deluge, Transmission, rTorrent, or slskd. Or send requests to Lidarr. See [Downloading music](docs/ACQUISITION.md).

</details>

<details>
<summary><strong>Buying and ripping</strong></summary>

Every album has **Listen & buy** links, artist-direct stores like Bandcamp first. Mark an album **Getting it myself** and TrackSeerr won't download it. Note the CDs, vinyl and tapes you own **At home**, and filter the library by format or by where each album came from. Drop store downloads and CD rips from any ripper into the inbox folder, and they're imported like everything else. See [Buy it, rip it, or download it](docs/COLLECT_YOUR_WAY.md).

</details>

<details>
<summary><strong>Library, tags and file names</strong></summary>

Scan and import files. Track quality and upgrade it over time. Find files your media server missed. See [Library management](docs/LIBRARY.md).

Write MusicBrainz tags and album art to your files, and rename files and folders to your own naming format. You see every change side by side before anything happens. AcoustID listens to the audio, so a file linked to the wrong song is flagged before it gets renamed. Files that are still seeding as torrents are protected.

A weekly Library Self-Heal links albums to MusicBrainz, joins artists listed twice under different spellings, fills in missing IDs from AcoustID, and applies only the renames it is sure about. It never rewrites tags on its own.

</details>

<details>
<summary><strong>Safety nets and alerts</strong></summary>

Scheduled database backups, a recycle bin instead of instant deletes, a quarantine for suspicious downloads, and health checks that tell you when a service stops answering. Send alerts to Discord, Telegram, Pushover, email, or a webhook ([webhooks for scripts](docs/WEBHOOKS.md)).

</details>

<details>
<summary><strong>MusicBrainz and AcoustID</strong></summary>

TrackSeerr lists the albums MusicBrainz doesn't know yet, with a form already filled in so you can add them. If you turn it on, it also sends your files' audio fingerprints to AcoustID, so other people's copies get identified too.

Album and artist data comes from a community MusicBrainz mirror, with musicbrainz.org as a backup. Run your own mirror? Point TrackSeerr at it with one setting. See [External services](docs/EXTERNAL_SERVICES.md).

</details>

## How it works

1. A user requests a song, album or artist, or follows a playlist.
2. TrackSeerr checks your library. Anything you already own at the quality you want is skipped. For the rest it looks up the right album and song details.
3. It searches your indexers (or Soulseek), picks the best release for your quality profile, and sends it to a download client.
4. The download client tells TrackSeerr when the download is finished.
5. TrackSeerr checks the files (is it the right song, the right version, a safe file?), tags them, renames them to your naming format and moves them into your music folder. A wrong version is blocklisted and searched again.
6. Your media server picks up the new songs. TrackSeerr updates the playlists on it for each user and lets the user know.

With Lidarr as the library manager, Lidarr does steps 3 to 5 and TrackSeerr is the request and playlist front end.

<details>
<summary><strong>Diagram</strong></summary>

```
         You and your users (web app or phone)
                          |
                          | 1. request music or follow a playlist
                          v
 +--------------------------------------+      Spotify, Deezer, YouTube Music,
 |              TrackSeerr              | <--  Last.fm, ListenBrainz: playlists
 |                                      |
 |  2. checks what you already own and  | <--  MusicBrainz, Deezer, AcoustID:
 |     picks the best release           |      artist, album and song details
 +--------------------------------------+
     |                   |         ^
     |                   | 3.      | 4. finished
     | 5. check, tag,    | search  |    download
     |    rename, move   | + send  |
     |                   v         |
     |              +-------------------------------+
     |              | Indexers and download clients |
     |              | Usenet: SABnzbd, NZBGet       |
     |              | Torrents: qBittorrent, Deluge |
     |              | Soulseek: slskd               |
     |              +-------------------------------+
     v
 +------------------------------+
 |      Your music folder       |
 +------------------------------+
     |
     | 6. new songs show up, playlists are updated
     v
 +------------------------------+
 |    Media server (optional)   |
 |  Plex, Jellyfin, Navidrome   |
 |  or another Subsonic server  |
 +------------------------------+
```

</details>

<details>
<summary><strong>Why it is built this way</strong></summary>

**You choose the media server.** Media servers plug in as adapters. TrackSeerr runs fine with no media server at all; it then manages files and finds missing tracks but pushes nothing.

**One library manager at a time.** TrackSeerr has its own library manager, built to do what Lidarr does with more control at the track level. If you prefer Lidarr, switch to it in one setting and TrackSeerr becomes the request front end. Only one can manage the library at a time, so the two never fight over the same files. You can also import an existing Lidarr library into TrackSeerr.

**Two ways to deploy.** Run one container on your home network. If you put TrackSeerr on the internet, split it into two containers: a public one that holds no files and no secrets, and a private core that holds everything else. If the public container is compromised, the attacker gets request data, not your library or admin controls. See [Architecture and security](docs/ARCHITECTURE_AND_SECURITY.md).

```
 Internet
    |
 Reverse proxy
    |
 +------------------------+    signed     +----------------------------+
 | Gateway (public)       | ------------> | Core (private)             |
 | user pages only        |   requests    | library, secrets, admin    |
 | no files, no secrets   |               | media server, downloads    |
 +------------------------+               +----------------------------+
```

</details>

## Documentation

**Setup:** [Install guide](docs/INSTALL.md) (Docker Compose, folders, networking, reverse proxies, two containers) · [Unraid guide](docs/UNRAID_INSTALL_GUIDE.md) · [Configuration reference](docs/CONFIGURATION.md) (every environment variable) · [Media servers](docs/MEDIA_SERVERS.md) (Plex, Jellyfin, Subsonic, or none)

**Using TrackSeerr:** [Discover and the taste map](docs/DISCOVER.md) · [Bring your listening history](docs/LISTENING_HISTORY.md) (Spotify, YouTube Music) · [Users and requests](docs/USERS_AND_REQUESTS.md) · [Playlists](docs/PLAYLISTS.md) · [Downloading music](docs/ACQUISITION.md) (clients, indexers, profiles, seeding, Lidarr) · [Buy it, rip it, or download it](docs/COLLECT_YOUR_WAY.md) · [Upcoming shows near you](docs/CONCERTS.md) · [Library management](docs/LIBRARY.md) (scanning, importing, tagging, renaming, MusicBrainz linking, quality, cleanup) · [Webhooks for scripts and tools](docs/WEBHOOKS.md)

**Sister project:** [Home Lobby](https://github.com/RonFBurgundy/homelobby) is one site where your users request movies, TV, music and books, with TrackSeerr handling the music. It can also be your secure front door instead of the TrackSeerr gateway: see [Use Home Lobby as the front door](docs/INSTALL.md#use-home-lobby-as-the-front-door).

**Reference:** [Architecture and security](docs/ARCHITECTURE_AND_SECURITY.md) · [External services](docs/EXTERNAL_SERVICES.md) (every outside service, the MusicBrainz mirror, using your own) · [Roadmap](docs/ROADMAP.md) · [Contributing](CONTRIBUTING.md) · [Security policy](SECURITY.md)

## Acknowledgments

TrackSeerr started from [rnagabhyrava/plex-playlist-sync](https://github.com/rnagabhyrava/plex-playlist-sync). Thanks to its author for the original playlist matching idea.

It has since grown into its own project, built on the work of many others.

<details>
<summary><strong>Full list</strong></summary>

It owes a lot to:

- [Overseerr](https://github.com/sct/overseerr) and its successors, for the discovery, request, and quota model.
- [Lidarr](https://github.com/Lidarr/Lidarr), [Sonarr](https://github.com/Sonarr/Sonarr), and the rest of the *arr projects, for naming templates, quality profiles, and the download lifecycle.
- [Mutagen](https://github.com/quodlibet/mutagen) (Christoph Reiter and the Quod Libet team), for reading and writing audio tags.
- [slskd](https://github.com/slskd/slskd), for a clean API to the Soulseek network.
- [MusicBrainz](https://musicbrainz.org) and the MetaBrainz Foundation, for the open music database behind every match.
- BrainzMash, the community-run MusicBrainz mirror at `api.brainzmash.cc`, for fast metadata lookups and for letting TrackSeerr use it.
- [fflate](https://github.com/101arrowz/fflate) (MIT), for reading a Spotify history ZIP in the browser.
- [ListenBrainz](https://listenbrainz.org), for the listening data, similar-artist links and listener counts behind Discover, Hidden gems and the taste map.
- [Wikidata](https://www.wikidata.org) (CC0), for the genre family tree that lets TrackSeerr treat neighbouring genres like deep house and house as related, and [Wikipedia](https://www.wikipedia.org), whose coverage across languages feeds the artist popularity score.
- MusicBrainz's community-voted genres, for the official genre list the taste map's islands are built from.
- [Wikimedia Commons](https://commons.wikimedia.org), for artist photos (each image keeps its own licence).

A lot of what TrackSeerr does rests on libraries and services built by independent developers, often one person in their spare time. Thank you:

- [ytmusicapi](https://github.com/sigma67/ytmusicapi) by sigma67, for reading YouTube Music playlists without an account.
- [deezer-python](https://github.com/browniebroke/deezer-python) by Bruno Alla, for the Deezer catalog and playlists.
- [Spotipy](https://github.com/spotipy-dev/spotipy), started by Paul Lamere, for the Spotify Web API.
- [python-plexapi](https://github.com/pushingkarmaorg/python-plexapi), started by Michael Shepanski, for talking to Plex.
- [Chromaprint](https://github.com/acoustid/chromaprint) and [AcoustID](https://acoustid.org) by Lukáš Lalinský, for audio fingerprinting and the open fingerprint database.
- [pyacoustid](https://github.com/beetbox/pyacoustid) by Adrian Sampson (of [beets](https://github.com/beetbox/beets)), for the Python side of AcoustID.
- [mrab-regex](https://github.com/mrabarnett/mrab-regex) by Matthew Barnett, for Unicode-aware matching.
- [FastAPI](https://github.com/fastapi/fastapi) by Sebastián Ramírez, for the API layer.
- [pywebpush](https://github.com/web-push-libs/pywebpush) by JR Conlin, for push notifications.
- [cryptography](https://github.com/pyca/cryptography) by the Python Cryptographic Authority, for encrypting per-user media server credentials.
- [TanStack Virtual](https://github.com/TanStack/virtual) by Tanner Linsley, for the long, fast-scrolling lists.
- [Lucide](https://github.com/lucide-icons/lucide), the community icon set grown from Cole Bemis's Feather.

And to the [MetaBrainz Foundation](https://metabrainz.org) and the volunteers behind MusicBrainz, the Cover Art Archive and ListenBrainz, whose open data makes accurate tagging possible at all.

</details>

## License

GNU General Public License v3.0. See [LICENSE.md](LICENSE.md).
