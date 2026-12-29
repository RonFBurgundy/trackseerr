# External services

This page lists every outside server TrackSeerr talks to, when it does, and how much. It is for people who run TrackSeerr and want to know what leaves their network, and for the people who run those servers.

If anything here looks wrong, the code in `trackseerr/clients/` is the final word. Please open an issue.

## MusicBrainz data

TrackSeerr gets artist, album and track data from MusicBrainz. Each install has one client for this, in `trackseerr/clients/mbid_enricher.py`.

### Which servers

- **BrainzMash mirror.** By default TrackSeerr asks `https://api.brainzmash.cc`, a MusicBrainz mirror run by the community. You can change it in **Settings > Media Management > Metadata Sources** (use **Test** to check your own mirror answers), or with the `MUSICBRAINZ_URL` environment variable, which overrides the setting.
- **musicbrainz.org.** Used only as a backup: when the mirror returns an error, asks us to slow down, or is paused (see below).

### What a request looks like

- Every request is a `GET` that asks for JSON. TrackSeerr never sends changes.
- It sends `User-Agent: Trackseerr/<version> (+https://github.com/RonFBurgundy/trackseerr)`, the name the mirror's operators asked for. The mirror checks this name exactly, including the lowercase "s".
- Connections are reused, and a request gives up after 10 seconds.

### What TrackSeerr asks for

| Purpose | Request |
|---|---|
| Find an artist by name | `/ws/2/artist?query=artist:"<name>"` |
| Artist details | `/ws/2/artist/<mbid>?inc=genres+tags+url-rels+artist-rels` |
| An artist's albums | `/ws/2/release-group?artist=<mbid>&limit=100&offset=N` (25 pages at most) |
| Find an album | `/ws/2/release-group?query=releasegroup:"…" AND artist:"…"` |
| Album details | `/ws/2/release-group/<id>` |
| One edition of an album | `/ws/2/release/<id>?inc=release-groups` |
| An album's tracks | `/ws/2/release?release-group=<id>&inc=recordings+artist-credits&limit=1` |
| All editions of an album | `/ws/2/release?release-group=<id>&inc=recordings+media&limit=…&offset=N` |
| Find a track | `/ws/2/recording?query=isrc:<isrc>`, or `query=recording:"…" AND artist:"…"` |
| Find the artist behind a link | `/ws/2/url?resource=<url>&inc=artist-rels` |

### How much it sends

These limits apply to the whole install. User actions, imports and background tasks all share them.

| | Mirror | musicbrainz.org |
|---|---|---|
| Requests per second | 10 at most. Change it with `MUSICBRAINZ_MIRROR_RPS` (0.5 to 20). | 1 at most |
| Requests at the same time | 4 at most. Change it with `MUSICBRAINZ_MIRROR_CONCURRENCY` (1 to 8). | 1 |
| If the server answers 429 or 503 | TrackSeerr stops asking for as long as the `Retry-After` header says (30 seconds if there is none, 10 minutes at most). It does not retry the mirror. Requests go to musicbrainz.org until the pause ends. | Same pause, plus one retry after at most 30 seconds. |
| If the server keeps failing | After 5 failures in a row (no answer, 429 or a 5xx error), TrackSeerr stops asking for 5 minutes, then tries a single request to see if it is back. A 403 (refused) from the mirror counts as a failure too, so a mirror that blocks TrackSeerr stops getting requests. | Same, except 403. |

### What TrackSeerr remembers

Answers are saved in the install's own database, so the same question is not asked again until the saved answer expires:

| Data | Kept for |
|---|---|
| Search results and lookups | 30 days |
| Artist details | 7 days |
| An artist's album list | 7 days |
| An album's tracks | 30 days |
| "Not found" answers | 1 day, then 7 days, then 30 days if the answer is still "not found" |

Expiry times are spread out by up to 15% at random, so a big library does not refresh all at once. Answers are also kept in memory for an hour. The **Refresh** button on an artist page asks again straight away.

### What triggers requests

- People using the app: searching, requesting and adding artists.
- Importing files: each new file is matched against MusicBrainz.
- The "Artist Metadata & Discography Refresh" task. It runs once a day by default, or every 6 hours at the most. It only asks again for data whose saved answer has expired, and waits 1.5 seconds between artists.
- Bulk tasks an admin starts by hand, such as MusicBrainz Release Match.

### Checking it

System → Status shows, for the mirror and for musicbrainz.org: requests in the last hour, the request limit, and whether TrackSeerr is currently pausing that server.

## Discover and metadata sources

Where Discover and artist pages get their data. "Switch off" means an admin can turn it off.

| Source | What it is used for | Key needed | Switch off |
|---|---|---|---|
| MusicBrainz (BrainzMash mirror, musicbrainz.org as backup) | Artists, albums, tracks, genres, store links and search. The mirror gets up to 10 requests a second by default. | No | Pick another mirror in Metadata Sources |
| ListenBrainz (`api.listenbrainz.org`) | Similar artists, top tracks, how popular an artist is, charts, fresh releases, listeners like you, and your own stats and picks. | No for shared lookups. A saved token makes them reliable, and your own token unlocks your picks. System status warns if none is saved. | No. Don't save a token to keep your own data out |
| Wikidata | The genre family tree, how many Wikipedia languages cover an artist, and finding artist photos. | No | No |
| Wikimedia Commons | Artist photos. Album covers are used when there is none. | No | No |
| Cover Art Archive | Album covers. | No | No |
| Apple Music public charts | What's hot and Hot songs, for the country of your concert city (United States if none). | No | Hide the rows in Customize rows |
| YouTube Music | A search link in Listen & buy. TrackSeerr sends nothing there. | No | No |
| Deezer and iTunes | Fallbacks only, when MusicBrainz has no good match. Deezer plans to stop letting apps read playlists without signing in in January 2027; when that happens, TrackSeerr says so. | No | Yes, Settings > Metadata Sources |
| Last.fm | Similar artists as a last resort. | Yes, paid. Only used if you set a key. | Leave the key empty |

## Other services

| Server | What for | When | Account needed |
|---|---|---|---|
| `api.deezer.com`, `www.deezer.com`, `e-cdns-images.dzcdn.net` | Fallback search and artwork when MusicBrainz has no good match; Deezer playlists | Fallback browsing, playlist sync | Yes, fallback switch (playlists stay on) |
| `open.spotify.com`, `api-partner.spotify.com`, `image-cdn-ak.spotifycdn.com` | Public Spotify playlists | Adding and syncing playlists | No (or your own Spotify API keys) |
| `music.youtube.com` | Public and unlisted YouTube Music playlists | Adding and syncing playlists. Answers are kept for 5 minutes, and requests are retried after a 429 or 5xx error. | No |
| `coverartarchive.org` | Album artwork | Imports, artwork refresh | No |
| `api.acoustid.org` | Identifying files by their sound, and sending fingerprints if you turn that on | Imports that match poorly, AcoustID tasks | Your AcoustID keys |
| `itunes.apple.com` | Fallback search when MusicBrainz has no good match; iTunes library import | Fallback browsing, imports | Yes, fallback switch |
| `ws.audioscrobbler.com`, `api.listenbrainz.org` | Import lists and scrobbling | Scheduled import lists, sending your plays | Your keys |
| `app.ticketmaster.com`, `api.seatgeek.com`, `edmtrain.com` | Upcoming shows near you. They get the location you picked in Account and a search distance (Edmtrain also gets your state). They never get your artists. | Once a day (Concert Refresh), only when someone has picked a city and the key is set | Your free keys |
| `www.showpass.com` | Upcoming shows near you. TrackSeerr asks for music events and keeps only the ones within your distance | Once a day (Concert Refresh), only when someone has picked a city | No |
| `musicbrainz.org/ws/2/event` | Concerts MusicBrainz knows for artists in your library, looked up by artist ID | Once a day (Concert Refresh), only when someone has picked a city | No |
| `geocoding-api.open-meteo.com` | Finding your city when you pick a concert location in Account | Only while you type in the city search | No |
| `api.github.com` | Checking for a new TrackSeerr version | Every 12 hours by default | No |
| `api.telegram.org`, `api.pushover.net`, browser push servers | Notifications | Only for the events you turn on | Your tokens |

TrackSeerr also talks to the services you set up yourself (Plex, Jellyfin, Subsonic, Lidarr, indexers, download clients, slskd) at the addresses you enter.
