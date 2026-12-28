# Changelog

All notable changes to TrackSeerr are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

Each release has up to four groups: **Added**, **Changed**, **Fixed** and
**Removed**. Write entries for users, not developers: say what changed in the
app, in one line each. New entries go under `[Unreleased]`; on release, that
heading becomes the version and date.

## [Unreleased]

### Added
- Settings > General has a Display time zone. Every time in TrackSeerr is shown in that zone, whatever your browser reports. Leave it empty to use the server's TZ.
- The listening-history import (Settings > Account > Music identity, and the Discover setup step) now also takes your YouTube Music history from Google Takeout: pick only YouTube and YouTube Music history in JSON format, then choose the ZIP with the same button as Spotify. TrackSeerr tells the two apart on its own. Skips count as listens because YouTube Music doesn't record play length.
- Each song's menu now has Rename file, Retag file and Delete file, which open the usual windows for just that song instead of the whole album.
- The Discover taste map can travel back in time: on All time, drag the rail on the map's right edge to see your taste over any 12 months since your listening began, with genres and artists growing and fading as you go.
- Artists have a popularity score from 0 to 100, based on ListenBrainz listeners and how many languages of Wikipedia cover them. It shows in the Tracks list, sorts, and drives the Popularity filter (Hidden gems, Known, Popular, Famous) and the smart collection popularity sort. Deezer fan counts are no longer used.
- Tasks has a "Rebuild artist genres" task that replaces artist genres with MusicBrainz's official genres, most-voted first, and drops junk tags. Run the dry run first: Tasks shows how many artists would change, examples, and any smart collection affected. Artists with no MusicBrainz genres keep only the entries that are real genres. Artists with no genre at all get one from the genres on their MusicBrainz albums, the genre tags in your files, or Last.fm, in that order.
- Tasks that support it have a Dry run button and a Results view.
- Settings → Users marks users whose media server account isn't linked, can filter to them, and has a "Check against Plex" action that lists users no longer on your Plex server so you can disable or delete them. The health warning names the unlinked users.
- Queue rows for songs from a torrent pack show the pack's name and the song's file in their details.
- Library → Tracks is one list you open up, like iTunes: artists A to Z, then their albums oldest first, then the songs in album order. Pick columns (including artist photos and album covers) from the Columns button, click a column title to sort at its own level, and search opens every match. An open artist's photo grows into a large picture that stays at the top while you scroll their albums. Works on phones too, with a large photo that shrinks into a slim bar as you scroll.
- On wide screens the navigation deck stays open on the left, with shortcut keys in the header. It collapses to icons with the eject key on its edge.
- Import your Spotify listening history (from Spotify's privacy page download, no Spotify login) in Account or Make Discovery Yours; it shapes your Discover and taste map right away, and can optionally be added to your own ListenBrainz.
- Tasks page has a manual "Relink Deezer/iTunes ids" task that switches stored Deezer and iTunes links on requests, issues and track fixes to MusicBrainz when the match is certain (with a dry run, safe to run twice).
- Artist pages and cards use real artist photos from Wikimedia Commons where available, with album covers as the fallback.
- Discover has What's hot and Hot songs rows from Apple Music's charts for the country of the city you set for concerts (United States if none).
- Settings → Metadata Sources has switches for the Deezer and iTunes fallbacks, and the system status page warns when no ListenBrainz token is saved. The user guide explains what a ListenBrainz token unlocks.
- Discover has a Further out row: artists similar to your best picks, a step further from what you already know but still close to your genres.
- Tailored mixes add songs picked by ListenBrainz listeners with taste like yours, artist radio adds songs people play alongside the artist's best-known tracks, and mixes include deeper cuts instead of only each artist's top five.
- Hidden gems is now its own engine: it starts from your least-known favourite artists, favours artists that small audiences share, goes one step further through gems you might like, keeps a few slots for new artists and one wildcard from a neighbouring genre, adds artists loved by ListenBrainz listeners with taste like yours, and learns from the gems you open, request or hide. It only shows real artists you have never heard.
- "Where to buy" is now "Listen & buy": a Listen on YouTube Music link, the real store links MusicBrainz knows for the album, searches on Bandcamp, Qobuz, Apple Music, Beatport, 7digital, Juno and Amazon, a headphones icon on stores whose pages play samples, and it also appears on single tracks.
- Discover has a Hidden gems row: lesser-known artists that fit your genres, based on ListenBrainz listener counts.
- Discover Warm-up task: each user's Discover page and taste map are built ahead of time, so they open ready instead of loading for minutes on the first visit.
- Discover and Tailored Mixes now find similar artists through ListenBrainz and MusicBrainz first, so they keep working when Deezer's public API shuts down. Last.fm is only used as a last resort, and only if you've set a Last.fm key.
- "Make Discovery Yours" now has three steps: pick artists, pick the genres you like or want hidden, and connect ListenBrainz. You can change all three later in Account.
- Every Discover card has a ⋯ menu: **More like {artist}**, **Not for me**, and **Hide {genre}**. Hidden artists and genres disappear from your Discover and your mixes only, and never block searching or requesting. Undo them under **Customize rows**.
- Discover has new rows built from your genres ("Because you listen to post-punk"), and each card says why it's there, such as "Like Radiohead" or "Member of Radiohead".
- Tailored mixes can focus on genres or leave genres out, from the new **Genres** section on each mix.
- Discover has a **Map** view: your taste drawn as a city at night, with each genre an island, amber lights for your artists and white points for artists to discover. Switch between 30 days, this year and all time, and tap a light or an island to open it, like it or hide it.
- Artist and album pages now open from MusicBrainz too, so Discover recommendations work without Deezer or iTunes.
- Upcoming shows on Discover are ordered by your taste, say why each one is there, and list support acts when the listing has them.
- New tag options under Settings > Media Management > Audio Tagging: year tag from the first release or from your edition, featured artists in the artist or the title, genre tags from MusicBrainz, sort tags (The Smiths under S), and ID3v2.3 for older iPods and car stereos. The original release date is now always saved too.
- Library Self-Heal now fixes tags it is sure about each week, such as the original release date and the featured-artist style, on files AcoustID has confirmed. Albums whose files come from a different edition are listed in Needs review instead. Turn it off with **Let Self-Heal fix tags**.
- Featured artists can now go in file names as "Song (feat. B)" with the new **Add to the title** naming option.

### Changed
- The Discover map's All time view is now **Lifetime**: every play you've ever recorded, each counted once. Bigger islands are where you've spent the most listening, and the brightest artists are your most played.
- The map scrubber moved to a new **Timeline** view. Each step shows the three months ending that month, so you can watch genres from years ago rise and fade. Islands from every era are on the map, in fixed places.
- Lifetime and Timeline now refresh with the scheduled Discover warm-up every 6 hours, so newly learned genres show up without opening the map first.
- Opening an album from Needs review, Wanted (Missing and Cutoff unmet) or an issue now shows it on top of the list. Fix it, close it, and you're back where you were with the list refreshed.
- Your own listening settings (ListenBrainz, Last.fm, scrobbling on or off, Spotify history import and Recent Listens) moved to Account, for admins and users alike. Settings → Scrobbling now holds only the server-wide scrobbling settings, and each page links to the other.
- The Tracks list shows up to three genres per artist, and every column title sorts. Clicking an artist photo or album cover opens its page; clicking anywhere else on the row opens or closes it.
- Artists with no genre get one from MusicBrainz during the weekly Self-Heal, and new genres are always MusicBrainz's official genres instead of free-form tags.
- Checkboxes everywhere are smaller and cleaner, and the bar that appears when you select items is one slim row with simple choices instead of dropdowns.
- Every group of tabs, filters and sort keys now sits in one tab strip, including the sort row on Queue, Wanted and History and the source filter on Searches.
- The Discover map's card has a close button in the corner, evenly sized buttons, and the same size for every artist and genre. Feed and Map sit next to the search bar, and the time choices are one tab strip.
- On phones, Library sorting moved into the ⋯ menu so the search box has room.
- Library opens faster: the filter options and library totals are remembered until the library changes, the list loads before everything else, switching between Artists, Albums and Tracks shows the rows you had straight away, and the small covers in the Tracks list are a tenth of the size.

### Fixed
- Times on Searches, Blocklist, Exclusions, Requests, Playlists, the library, Users, Settings and System events were shown hours off (in UTC instead of your time). The Logs page also showed server time. All of them now show your local time.
- Plays read from Plex play history were saved several hours off (by the server's time zone offset) and sent to ListenBrainz with the wrong time. New plays now get the right time.
- A Retag that fixes an album now clears its Needs review item right away instead of waiting for the next weekly Self-Heal.
- Edition items in Needs review no longer show a Dismiss folder button that did nothing; Dismiss file covers the album.
- Retag and Self-Heal no longer swap the artist name in your files for an older credit when the MusicBrainz artist is the same and your files already use the name your library has for that artist (for example an artist who changed their name), so those albums stop landing in Needs review. Misspelled or different names still go to Needs review.
- Library Self-Heal now fixes the tags on songs that clearly belong to the album's chosen edition (for example a downloaded single song, or a song Self-Heal itself moved when it merged two albums) instead of listing them in Needs review. Songs with a different title or artist, and your own complete copy of another edition, still go to Needs review.
- Change edition, Apply match (single or bulk), linking an album to MusicBrainz, and Relink now fix the affected songs' tags right away instead of waiting for the weekly Self-Heal. Songs AcoustID says are a different song are left alone.
- Downloaded songs no longer keep the uploader's MusicBrainz release, recording id or track count when they're filed under an album from another release, which later made them show up in Needs review. A song from the same album keeps its tags.
- A single-song search no longer takes a live, acoustic, karaoke, instrumental or demo version when you asked for the studio song: Soulseek results from such folders are skipped, and a file that slips through is caught at import (by its title, album tag or folder, or when AcoustID says it's a different recording of the song, such as a live take), blocklisted and searched again. Asking for that version on purpose still works.
- A wrong song or version from Soulseek is now deleted from the downloads folder when it's blocklisted and searched again, instead of being left behind. Torrents and hardlinked files are never touched.
- A torrent held as the wrong version is no longer imported again on the next check, so it stays in seed cleanup and the song can be searched again.
- When two albums share a title, imports now pick the one that actually has songs, preferring a full album over a single.
- Security hardening from code scanning: artwork files can only be read and written inside their own folders, unexpected errors no longer show internal details in replies, concert service keys are kept out of the logs, and title and file-name patterns can no longer be slowed down by very long input.
- The dry run of "Relink Deezer/iTunes ids" actually runs as a dry run (before, it could only be started as a real run).
- Songs picked out of one torrent pack show their own size and progress in the queue instead of the whole pack's (qBittorrent), and their seeding line says the seeding is shared with the pack.
- Sorting songs by album, artist or year keeps each album's songs in disc and track order, and albums with the same title by different artists no longer mix together.
- Card lists (Wanted, Activity history, queue and blocklist) no longer squeeze a short value down to a few letters next to a long one, the queue's status line no longer runs under its badges, and Wanted labels its dates (Released, Searched, Added).
- The log viewer's WARNING label no longer runs into the logger name.
- When Soulseek disconnects, backlog sweeps and manual searches keep searching your torrent and usenet indexers instead of stopping after the first song, and a search that finds Soulseek just reconnected tries again right away.
- When slskd drops off the Soulseek network, TrackSeerr now presses Connect for you (at most every 10 minutes, disconnecting first if a plain reconnect does not work) and alerts the admin only if it stays offline for an hour. Change the hour under System → Health thresholds ("Soulseek offline for"). Reconnecting needs an slskd API key that is allowed to connect.
- After an update, the Discover warm-up rebuilds people with their own listening first, and people without any share one library build, so personal pages catch up much sooner.
- Spotify history imports are read on your phone or computer and sent in small pieces, so large exports work everywhere, including through the internet-facing site and on mobile.
- Song search in Discover leads with MusicBrainz too, with the same two-second answer and Deezer or iTunes only when MusicBrainz has no good match.
- Discover and the taste map use each person's own ListenBrainz listening (for example Spotify scrobbles) when TrackSeerr hasn't recorded plays for them, instead of falling back to the shared library; when the shared library is used, the page says so.
- The Account page tells you when TrackSeerr isn't seeing your plays (no linked media server account), and System status counts users whose plays aren't recorded.
- Artist and album search in Discover leads with MusicBrainz (better album matches and typo handling), answers within two seconds, and only blends in Deezer or iTunes when MusicBrainz has no good match.
- Concert refresh and ListenBrainz lookups back off quietly instead of filling the log when MusicBrainz or ListenBrainz is busy.
- Discover rebuilds for everyone after an update, so new rows show up right away instead of after 12 hours.
- The Top songs, albums and artists on ListenBrainz rows show at most two picks per artist and put your library and genres first.
- Deezer playlist import says plainly when Deezer no longer allows it, and a single private playlist no longer pauses Deezer playlist syncing.
- Trending (now "Top on ListenBrainz") and New releases come from ListenBrainz, ranked for your library and genres, with at most two picks per artist and no compilation filler; the New and Soon release rows no longer wait on Deezer.
- Artist pages are the same wherever you open them (Discover, the map, the library), and top tracks show the songs you already own instead of offering to request them.
- The "In Library · N albums" badge on artist pages stays on one line with three-digit album counts.
- Popularity now uses how many Wikipedia languages have an article about an artist as well as ListenBrainz listeners, so Hidden gems and Further out leave out famous artists in every genre.
- "More like this" adds the artist to your favourites and, if you share ratings, rates them on your media server; "Not for me" removes the favourite. A short message after each tap says how your picks were tuned.
- Taste map: when zoomed out, tapping a genre name selects the genre instead of a nearby artist light.
- "Recommended for you" is now "Picked by listeners like you" and leaves out artists and genres you hid.
- "More like this" and "Not for me" also move similar artists, Discover rows start close to your taste and explore further as you scroll, and artists you keep scrolling past are rested for two weeks while new picks get a small boost.
- Taste map: tapping an artist's name or a genre label selects it, lights have a bigger touch area on phones, and a faint ring shows what you are about to pick.
- Discover genre rows fill up with closely related genres (for example nu disco next to deep house), using a genre family tree from Wikidata.
- Soundtrack and TV-show artists no longer bring voice actors and cast into Discover.
- Hidden gems only shows artists with a small ListenBrainz audience.
- Discover builds fetch fewer artist pictures when a cached album cover will do.
- Discover, the taste map and tailored mixes pick artists with one scoring model: artists several of your favourites point to rank higher, picks stay in your genres, and very famous names no longer crowd "Similar to your library".
- Recommendations no longer suggest fictional characters from soundtracks (for example cartoon characters credited as artists).
- Artwork and artist pages on Discover work again when ListenBrainz limits anonymous requests: TrackSeerr sends your saved ListenBrainz token, pauses after a refusal instead of retrying every page, and falls back to album covers for artist pictures.
- Imported files get exactly the tags Retag would write, so new imports no longer show up in Self-Heal or Needs review. Torrent hardlinks are handled as before.
- Taste map: artists and genres you liked glow gold, and the white points for artists to discover are brighter and larger.
- Artist and album pages from Discover open faster: they jump ahead of background MusicBrainz work, and the MusicBrainz mirror is used at a higher rate (10 requests a second by default).
- Taste map: zooms in further, labels are larger, lighter and follow the Text size setting, and names no longer pile on top of each other.
- Taste map: the loading screen keeps its rotating messages, and the colour key moved to a legend at the bottom like Library's.
- Library Self-Heal listed hundreds of albums as "edition mismatch" when only track numbers, track counts or MusicBrainz track IDs were out of date. With **Let Self-Heal fix tags** on, it now fixes those itself, and switches an album to the edition its files come from when every file agrees and AcoustID has confirmed them (same album only). What's left stays in Needs review and no longer counts toward the attention badge.
- An artist's genres were kept in alphabetical order instead of by how many MusicBrainz voters chose them, so the "primary genre" tag option could write the wrong genre. Genres are now ranked by votes; library artists pick up the new order on their next metadata refresh, and Retag writes it to files.
- Tapping a row to read its full text now wraps long titles onto more lines instead of running off the screen (download queue and every other list using the same rows).
- The "excluded genres" setting on tailored mixes was saved but never applied; it works now.
- With the default featured-artist setting, featured artists were left out of file names and tags, because MusicBrainz lists them in the artist credit rather than the song title. Pick **Add to the title** or **Add to the artist** to keep them.
- Library Self-Heal no longer slows to hours when a batch of saved MusicBrainz lookups expires at once; those lookups are now kept for 90-180 days.
- Custom format names show again next to their scores when editing a quality profile.
- Seeding items in the download queue show a compact "Seeding" percentage badge instead of a long ratio-and-time line, with the full details behind the chevron.

### Removed
- In-app song previews (they depended on iTunes and Deezer, which are unreliable or shutting down). Use Listen on YouTube Music or a store with a headphones icon in Listen & buy.

## [0.12.0] - 2026-12-19

### Added
- Admins (or the admin API key) can create accounts for Plex users who haven't signed in yet with `POST /api/admin/users/plex`. New accounts get the same defaults as a first Plex sign-in, are never admins, and existing accounts are never changed. The API key with `X-Api-User` can also clear that user's concert city.
- Apps using the API key can now act as a named user (`X-Api-User`) to read the account, set the concert city, and manage favourite artists and onboarding. Without `X-Api-User` these calls are refused, and password, two-factor and calendar-feed settings still need the person signed in.
- Soulseek shares are rescanned after TrackSeerr imports, renames, moves or deletes files, so other users see your current library. It waits 15 minutes for changes to settle and runs at most every 30 minutes. A daily **Soulseek Share Rescan** task covers changes made outside TrackSeerr, and the Soulseek client has a switch to turn it off.
- Discover shows a **Make Discover yours** row until you've picked artists or have listening history, with buttons to pick artists and to connect ListenBrainz. Mixes that can't be built yet point to the same two steps instead of showing an error. Last.fm is only shown when your server has it set up or you've already connected it.
- **Pick your artists**: the first time you open Discover you can pick a few artists you love (with search and "more like your picks"), or skip. Your picks shape For Me and your mixes straight away, until your own listening takes over. Edit them any time under Account → Favourite artists.
- Admins can let users send their favourite artists to a media server (**Users can send favourite artists as ratings**, off by default). Users who opt in get a star rating on their own Plex or Navidrome account, or a favourite on Jellyfin, so those apps' own mixes lean their way. Account shows what was sent.
- **Open in…** under Go to in song, album and artist menus opens the item in Plex, Jellyfin or Navidrome (Plex and Navidrome open a song's album, since they have no page for a single song). Media servers have an optional **Link address** for when people reach the server at a different address than TrackSeerr does.
- **Open in…** also sits in the album window, on artist pages, on owned albums in Discover, and in the menus of Cutoff Unmet rows, History import rows and matched songs in a playlist.
- Long ⋯ menus show a fade and arrow when there's more below, and opening a sub-list near the bottom scrolls it into view.
- Wanted → Missing and Cutoff Unmet have a search box for artist, album or song, link artists and albums to the library, and show **Why** each song is wanted (a playlist, a request, monitored by hand, or the library). Each row's menu opens the song's full history.

### Changed
- Discover no longer opens the pick-your-artists window by itself. A **Make Discover yours** card at the top of the feed offers it instead, alongside a ListenBrainz button that shows a check once you're connected. Tap ✕ to hide the card for good.
- The pick-your-artists window opens with ten trending artists, so there's something to pick before you search.
- If you've already picked artists but haven't connected ListenBrainz, Discover shows the same bright card with just a ListenBrainz button. Tap ✕ to hide it on that device.
- Admins (or the admin API key) can bring back the pick-your-artists card for one user with `POST /api/admin/users/{id}/reset-onboarding`. Saved picks are kept.
- Scrobbling settings lead with ListenBrainz, the free community service. Last.fm sits below it in a section you can expand.
- Playlist sync to Plex remembers which Plex item each song is, so later syncs check those items in one quick batch instead of searching Plex for every song again. Songs that were renamed, moved or replaced are looked up fresh.
- Playlist sync to Jellyfin and Navidrome remembers item ids the same way.

### Fixed
- TrackSeerr no longer searches or downloads from your own Soulseek account. Your own shares used to show up in results, and downloads from them always failed.
- Library albums opened from Discover no longer fail when a song's length has fractions of a second.
- Discover rows swipe freely on phones instead of stopping at every card.
- Lists with a scrubber keep its space from the moment they open, on phones too, so rows no longer shift sideways when it appears.
- While a list loads, a faint placeholder scrubber holds its place, and the real scrubber fades in once the list is ready.
- A Soulseek user who can't be reached, or who doesn't answer when a download is queued, now gets the usual cooldown, so the same unreachable user isn't tried again every hour.
- Songs filed under "Unknown Album" are no longer searched as a whole album called "Unknown Album". They're searched song by song.
- A download is no longer rejected as the wrong song just because its fingerprint names the song in another script (for example Japanese 花園 for "The Flower Garden"), as long as the length matches.
- The daily concert refresh now shares MusicBrainz's rate limit with metadata lookups and stops asking MusicBrainz for the rest of the run after repeated busy answers, so it no longer slows down album and song matching.

## [0.11.7] - 2026-12-13

### Added
- **Change edition** album tool: pick which MusicBrainz edition of an album you have (editions with the same songs are grouped, best fit for your files first), preview the renumbering, then apply. Songs move to the right disc and number, missing ones are added, empty extras are removed, and the album keeps that edition through refreshes.
- Manual import's **Change album** now searches MusicBrainz too: albums you don't have yet, songs, and every edition of an album. A song that isn't in your library yet is added when you import it.
- **Where to buy**: album details list the stores MusicBrainz knows for the album, artist-direct and lossless stores like Bandcamp and Qobuz first, with a Bandcamp search when there's no link. Artist pages list the artist's own store links in the tools menu.
- **Getting it myself** on an album stops automatic searches and downloads for it while you buy or rip it, including RSS and delayed grabs. It also monitors the album, gives it a steady violet status light and a "Getting it myself" filter in the library and on artist pages, and turns itself off once the files arrive. Your own Search clicks still work.
- **Getting it myself on Discover**: album cards show a violet GETTING IT strip, and admins can start it from an album preview even when the album isn't in the library yet. It's added without a search.
- **At home**: mark the CDs, vinyl and tapes you own on an album and choose what to do about a digital copy: rip it yourself, download one too, or none. Albums show a small format chip, and you can mark many albums at once.
- **Where your music came from**: every new import records whether it was downloaded, bought (and from which store), ripped, or imported by hand, and files TrackSeerr downloaded before are marked too. The album window shows it, and the library filters and smart collections can use **At home** and **Got it from**.
- **Inbox folder** for CD rips and music you bought. Folders that clearly match one album are imported every 15 minutes, and the rest wait for Manual import. Subfolders like `rips/` or `purchases/bandcamp/` record where the music came from, and scripts or rippers can call `POST /api/inbox/scan` to import right away. See the new guide, [Buy it, rip it, or download it](docs/COLLECT_YOUR_WAY.md).
- **Upcoming shows near you**: pick your city and distance in Account, and Discover shows upcoming concerts by artists in your library, with a pink Tickets link. Artist pages get an **On tour** section. Listings come from Ticketmaster, SeatGeek and Edmtrain (keys in Settings → Metadata Sources), Showpass and MusicBrainz, refreshed daily by the new Concert Refresh task. The row says when nothing is near you yet, and you can hide or move it under Customize rows.
- **Add to calendar** on any show saves it to TrackSeerr's Calendar and lets you download it as a calendar file. Account has a private calendar link your phone can subscribe to. Making a new link turns the old one off.

- **Approve or reject selected requests**: tick requests on Requests → Pending to approve or reject just those.
- **Edit permissions for several users at once** on Settings → Users. You still can't remove your own admin rights or demote the last admin.
- **API key for scripts and AI agents**: a call with the API key now acts as a real account, the oldest admin by default. Add an `X-Api-User` header with a user's ID or username to act as that user, with only their permissions. Managing users and changing passwords or two-factor settings still need a person signed in.
- **Delete files…** for an album lists its files so you can pick one, some or all, and moves them to the recycle bin while keeping the album. Deleted songs go back to Wanted, or tick **Also unmonitor these songs** so they aren't downloaded again. Files still seeding are kept.
- Manual search shows each Soulseek user's upload speed, and whether they have a free slot or how many files are queued ahead of you. A new **Speed** sort puts free slots and the fastest users first.

### Changed

- On phones, a list row with only one action shows that button directly instead of hiding it behind ⋯ (for example Choose in the city search).

- Links that leave TrackSeerr are pink everywhere: the album window now has a labelled **View on MusicBrainz** key next to a pink **Where to buy** key.
- Settings switches no longer show their label twice.
- Concert cards are shorter and match the other Discover cards: the date runs down a spine on the left, the card shows the act and venue, and there's one pink **Tickets** button. Tap a card for the full details (time, venue, city, distance, lineup) with **Add to calendar**, **Download .ics** and **Tickets**. The Calendar page opens the same window.
- When every monitored song on an album is missing, the automatic search and **Search selected** on Wanted now look for the whole album as one release first, so the songs come from one source instead of many. After two tries or three days without a whole album, it goes back to song by song. Albums you partly have are searched song by song as before.
- **Reject current release** on an album now blocklists every release its files came from and looks for the whole album as one release, then song by song if none turns up. On a single song it works as before.
- One toolbox everywhere: artists, albums, songs and the Library page each have one **⋯** menu with the same headings (Search, Files, Collect, Library, Go to, and View, Add and Clean up on the Library page). An album's tools are the same on the artist page and in the album window.
- The album window is now for viewing. Its tools are under **⋯ Tools** at the top, and the bottom bar keeps only links and Close.
- On an artist page, tap an album's cover or title to open it, or the arrow to see its songs.
- **Search now** searches one album's wanted songs, as a whole album when all of them are missing. Albums that aren't out yet are never searched.
- Selecting albums now also offers **Search selected**, **Getting it myself**, **Add to Collection…** and **Exclude…**.
- Blocklisting has its own eject icon everywhere (Reject current release, the Blocklist tab, blocklisted history entries), so it no longer looks like Exclude. **Reject current release** is in every album's and song's **History** and shows its name.

### Fixed
- Requests whose titles include a year, remaster, soundtrack ("From …"), or censored spelling now match the song you already own (while still keeping live, remix, and acoustic versions separate), so TrackSeerr stops re-downloading copies you already have.
- An open request that downloads a file matching a song you already own under a different title three times now pauses automatic searches and tells you which song it matched, instead of looping every hour. Upgrading a song you already have below your quality cutoff also no longer flips the request back to Processing or re-grabs the same quality.
- Unreleased albums with placeholder "Track 1", "Track 2"… rows now replace or remove those placeholders once the real tracklist arrives, keeping any files you already have and legitimate "Untitled" tracks intact.
- A held song whose request title ends in "Bonus Track", "Remaster" or "Deluxe Edition" (common on Spotify) now gets added to its album from MusicBrainz and imports, instead of waiting for a manual import.
- A held download that failed its import retry no longer retries over and over every few seconds. It now gets one retry, then waits for you.
- Changing a playlist's users (or turning it on or off, or changing how it's monitored) no longer reloads the page and throws you back to the top. The change shows at once.
- Upcoming shows no longer pick up the wrong artist from a word in an event title (a venue like "The Common", or "Kieran Campbell" for Campbell). A title has to name the act exactly. Shows that stop matching drop off at the next Concert Refresh, except ones you saved, and the same show no longer appears twice. Concert card buttons also fit on narrow phone cards.
- A release is no longer rejected just because the server was busy for a moment while checking it against your quality profile. The check gets a second, longer try first.
- A download that came back as "couldn't be matched" is no longer grabbed again by automatic searches for the same request, so removing it from the queue sticks. A manual search still shows it.
- Importing a request's download by hand now marks the request available and links it to the song you picked. If that copy is below your quality cutoff, later searches only take a better release, not the same file again.
- Admin changes made with the API key, such as linking a playlist song to a library song, no longer fail with a server error.
- A release you pick yourself, in Manual search or with **Reject current release**, now replaces your files even at the same quality (for example FLAC for FLAC). Before, it was thrown away as a duplicate. Automatic searches still need a better file.
- With a delay profile on, a release waiting out its delay for an album and one waiting for a song from that album no longer cancel each other out.
- The monitor switch on song rows showed Off for monitored songs, and tapping it unmonitored them. It now shows the real state.
- Deleting an item's files and leaving it unmonitored, or deleting the album, now lets it be requested again, like Seerr. The old request stays in history.
- Requests waiting for approval now say **Pending approval**, and requesters see **Requested** on things the admin monitors.
- Importing your own rip or purchase (inbox or Manual import) closes its request and turns off Getting it myself, so the album isn't downloaded again. The inbox scan webhook imports a finished rip after two minutes.
- Your own searches, upgrades and retries are no longer blocked by Getting it myself, while automatic ones (including playlist syncs and RSS) still are.
- RSS no longer grabs a release you blocklisted, excluded, or that already came back unmatched.
- A failed download is re-searched straight away, but only for songs you still want.
- **Reject current release** on an album only blocklists the releases behind your current files, and an audio-quality issue's replacement must be better than the file it replaces.
- Calendar links stop working when a user is disabled, concert ticket links are checked before they go into calendar files, and the inbox folder can't be a download client's folder.

## [0.10.17] - 2026-12-11

### Added

- **Discover is now one scrolling page** for every user, with rows of music you don't have yet. There are rows for albums out soon and just out from any artist in the library (following each artist's metadata profile), Trending and New releases, and ListenBrainz's top songs, albums and artists this week. Others show songs you play on Last.fm but don't own, ListenBrainz picks for you, "Because you listen to…", and artists similar to your library. **Spotlight** rows ("You like X, check these out") change every refresh. Rows scroll sideways, load more as you go, and end with **See all**. Every card opens the same preview as before.
- **Customize** on Discover lets each user hide and reorder rows.
- Cards on Discover show their status as a coloured strip down the left edge: the release date for albums out soon or just out (blue or amber), **Partly here**, or **In library**.
- New **Import completed** webhook event for scripts and tools: it sends the album folder and every imported file after each download or manual import. [Webhooks guide](docs/WEBHOOKS.md), including a ready-made template that runs RSGain (ReplayGain tags) on each new album.
- **Unblock Other Soulseek Users** on the Tasks page turns old Soulseek blocks caused by a user being offline or slow into short timeouts, so those copies get tried again. Run it once. It only runs when you start it.
- Rare songs on Soulseek: when only one user has a song, TrackSeerr remembers them, waits longer in their queue, and keeps trying them even after they go offline and vanish from search results.

### Changed

- The compose examples and Unraid templates list more optional settings (admin username, Jellyfin user, Subsonic API key, log level, update check), and the minimal compose example no longer ships a sample feed token.
- Soulseek never blocks a user or file because they were offline, busy or slow. Each failure starts a timeout that grows (1 hour, 6 hours, 1 day, 1 week), and a successful download from that user clears it. Users who almost never deliver are tried last instead of being blocked.
- Chat "human check" messages from Soulseek users only reach you when no other source can be found. Otherwise TrackSeerr tries the next source without telling you, and the message clears itself once the song arrives.
- A brief hiccup from slskd (an error reply or a timeout) no longer fails and blocklists the download. TrackSeerr checks again on its next look at the download. Album downloads from Soulseek where some files failed get the same timeout instead of a block.
- Activity → Blocklist shows which blocks cover one Soulseek user only. Removing a block also clears that user's timeout.

### Fixed

- Discover rows stay lined up when a row's albums all fit on screen: its rewind and fast-forward buttons now stay in place, greyed out, instead of disappearing.
- Album and artist art from your library now shows for regular users and on the separate Requests site (Discover's "Out soon" and "New from your artists" rows were placeholders).
- Discover chart cards use the matched album's cover instead of a placeholder when the Cover Art Archive has none.
- Discover's release strips (Out soon, New, Partly here) are worked out when the page loads instead of up to 12 hours earlier, and in Lidarr mode For Me checks your Lidarr library.
- Self-Heal files collaboration credits saved as one artist ("Weiss (UK), Purple Disco Machine") under the real artist in the credit when MusicBrainz confirms the full name is not an artist, folding the moved copy into the same release.
- Requests now show the same state on every page, straight away and after a reload: Discover rows, cards and previews, artist pages, the library, playlists, search and the Requests page agree on Requested, Processing, Monitored and In Library.
- An album that is monitored in the library but not downloaded yet shows "Monitored" instead of offering a Request button. Songs you own below your quality cutoff count as owned.
- Requests for an album always add and monitor that artist's own copy, including "Request N missing" and "Add all", and an album that was not in the library yet is added.
- Unmonitoring an album or track by hand closes its open requests with "Unmonitored in library", so they are not searched again.
- Requests waiting for an album's release say "Waiting for release on …" on the Requests page.
- On the separate Requests site, Discover, its Customize and refresh, and the Requests page filters work again, and request states survive a reload.
- Requests that are approved straight away (for example an admin's own) now add and monitor the album in the library at once, instead of waiting for the next hourly sweep.
- Albums that are not out yet are no longer searched for. Searching starts on the release day. An approved request for an upcoming album is monitored at once and searched once it is out.
- Release dates no longer carry a time ("2027-01-29T08:00:00Z" is stored as 2027-01-29), so "monitor future releases" judges those albums by their real day and the Discover preview shows a plain date.
- The calendar only shows releases with a known day. Albums dated only by year or month no longer pile up on January 1 or the first of the month.
- Usenet and torrent results must now start with the artist you want. A song by The Coup no longer grabs Eminem's *Coup De Grace* every day, and an artist called "16bit" no longer matches every release with "16BIT" in its name.
- A better copy of a song you already own (same format, higher score) now replaces the old file instead of failing and being blocklisted. A copy that is not better is thrown away and not grabbed again.
- The fingerprint check no longer calls a correct file the "Wrong song" when the artist matches and one title is a shorter form of the other (for example "Steamroller" and "Steamroller Blues") and the two are the same length.
- Library track badges no longer show FLAC files as "MP3" with a bitrate such as "MP3 731". They show the stored quality, or the file's real format (for example "FLAC 24bit").
- A song you have twice in the same folder (for example on an album and a single with the same name) no longer downloads again every day and fails with "Destination escaped music root". It's recognised as already in your library, a better copy replaces the existing file, and a different version is held for you to check instead of failing.
- A song requested for a quality upgrade is marked done when the better copy is already in your library, instead of being downloaded again on every sweep.

## [0.9.0] - 2026-12-08

### Added

- **Fingerprint on import** (Settings → Metadata Sources) chooses when downloads are checked by their audio fingerprint: Every import (new default), Only when tags are unsure, or Off. You need an AcoustID API key. With Every import, a download that turns out to be a different song is stopped before it reaches your library. A single song TrackSeerr downloaded on its own (for a request or a Wanted search) is blocklisted and searched again, up to three times. A release you picked by hand is flagged for you to review. On an album, only that file is held back. Songs that check out get an `ACOUSTID_ID` tag, the same one MusicBrainz Picard writes.
- **Link to MusicBrainz after import** (on by default) matches a newly imported album to MusicBrainz straight away when TrackSeerr didn't have it linked yet. Certain matches link on their own. The rest wait in Not on MusicBrainz.
- An eye button next to Sort on the Library Artists, Albums and Tracks tabs filters by status: Monitored, Missing, Upgrade wanted, Done, Unmonitored, Downloading, Upcoming, and Ended for artists. It replaces **Monitored only** in the ⋯ menu.
- The library stats line shows **Below cutoff**: how many songs you have that are still waiting for a better-quality copy.
- A playlist's song list shows **Requested**, **Downloading** or **Monitored** next to **Missing** when that song is already on its way.

- **Repair Playlist Requests** on the Tasks page reopens playlist requests that were marked done with a different version of the song, and queues playlist songs that were never requested. It only runs when you start it.
- `READ_ONLY=1` runs a look-only copy of TrackSeerr: no background jobs, and anything that would change data is refused. Use it with a copy of your database.
- **Text size** setting under Account → Display makes text bigger (110%, 120% or 130%) on tablets and computers without changing the layout. Auto picks 110% on very wide screens. Find it by searching "text size" in the menu.
- The Indexers page explains how to sync indexers from Prowlarr (add TrackSeerr as a Lidarr app in Prowlarr). The guide folds away once you have indexers.
- Tab rows with more tabs than fit now fade at the edge, and on computers get rewind and fast-forward keys to scroll them.
- **Recheck Quality Cutoff** on the Tasks page checks every file against its quality profile again. Run it after changing a profile or after a Lidarr import. Saving a profile change now reminds you.

### Changed

- Settings pages with set-once options are tidier: Root Folders & Naming, Metadata Sources, Clients, Indexers, Import Lists, Media Server and Lidarr. Advanced fields are hidden behind a **Show advanced** switch at the top, which each browser remembers. Longer descriptions tuck behind **More**.
- Downloaded songs are tagged with the MusicBrainz IDs (including artist and album artist) and track count your library already has for that album and song, so Retag no longer finds changes on songs TrackSeerr just imported. With an AcoustID key set, each new song is also checked by its audio fingerprint within minutes of arriving, instead of waiting for the weekly Library Self-Heal.
- TrackSeerr now identifies itself to the BrainzMash MusicBrainz mirror under its own name, with the mirror operators' approval.
- TrackSeerr asks the MusicBrainz mirror for the same thing less often: an artist's album list is checked weekly instead of nightly, and a "not found" answer waits 1 day, then 7, then 30 days before it is asked again. The **Refresh** button on an artist page still checks straight away.
- **Wrong files** no longer re-checks songs that were only renamed or moved: their saved AcoustID result carries over, so a check after a big rename is much faster.
- Status filters now give short, separate lists: Upgrade wanted and Done only cover monitored items, Unmonitored on Albums and Tracks shows the unmonitored things you own, Upcoming covers artists you follow, and picking a status ignores Owned only. The eye button shows how many items the filter found.
- An unmonitored artist, album or song now always shows the hollow light, even when you have its files.
- The stats line under each Library tab now leads with that tab's numbers. Albums shows complete, partly owned, not owned and below cutoff. Tracks shows files, missing and below cutoff. The status-light legend shows on Albums and Tracks too. Album tiles now use the same status lights as everywhere else.
- Library status lights now say more at a glance. Green means you have it. Yellow-green means you have it, but a better-quality copy is wanted. Amber means monitored songs are missing. A slowly pulsing blue light means something is downloading or importing right now. The lights update by themselves while the page is open.
- **Needs review → weak tag matches** now explain why each match was weak (for example, a different track number or a close-but-not-exact title) and show the file next to the album song.
- **Owned only** moved into the Library ⋯ menu, next to Monitored only, and now filters the Albums tab as well as Tracks. It's one setting for both tabs and starts on.
- The album window only offers **Submit to MusicBrainz** for albums MusicBrainz doesn't know at all. Albums already linked to MusicBrainz just show the button that opens them there.
- On phones and tablets, the Library **Tracks** list uses the same rows as Missing and Requests. Tap a row to read the full name. Expand it for album, artist, length, size, file and date added. Use ⋮ to open the album or artist, or to change monitoring.
- On phones, the artist page's Monitor and Profile menus sit in their own full-width row under the artist picture, so their names no longer get cut off.
- Song lists on the playlist, missing-songs and album pages are tidier on phones: the title gets the whole line and actions moved into the ⋮ menu. Computers keep one main button on the row.
- Status badges use one set of colors everywhere: orange needs you, green is done, blue is in progress, red went wrong, grey is a plain fact.
- Quality badges are green only when a file meets your quality profile. Files still waiting for an upgrade show orange.
- Monitoring shows as a small amber light on rows and album cards. On phones you switch it from the ⋮ menu. On computers the switch stays on the row. The bookmark icon is gone.
- Dim grey text is brighter and easier to read.
- The sign-out button in the header is now an icon.
- Every list in the app now uses the same compact row: title first, badges on the right, actions in the ⋮ menu (one main button stays on the row on computers). This covers Requests, Activity, Wanted, Playlists, settings lists (indexers, download clients, media servers, import lists, notifications, profiles, users, backups, scrobbling) and the library tools.
- Info-heavy rows (manual search results, Rename, Retag, Wrong files, Duplicates, Manual import, Not on MusicBrainz) show the key facts on the row and the rest behind a chevron. File paths wrap instead of scrolling sideways.
- Tool windows like Wrong files and Rename fold their header away while you scroll the list. It slides back in when you scroll up for a couple of seconds, reach the top, or tap **Filters**. A small nudge or the bounce at the end of the list doesn't bring it back. The select and batch bar stays put.
- Tap a cut-off title to read it in full. Long badges, like a playlist name on a request, are capped and open on tap.
- All badges are one height and use the same colors on every page, including task status, calendar, issues, history events and quality profiles. They grow with the Text size setting.
- Deleting from a list now asks in a pop-up window instead of an inline confirm button.
- On Activity and Wanted, filters sit on the left and action buttons on the right, like other pages.

### Fixed

- Songs on a collaboration single (for example Mac Miller and Ariana Grande's "My Favorite Part") no longer swap between the two artists. Rename stopped offering to move them into the other artist's folder, Retag stopped flipping the album artist back and forth, and the weekly Library Self-Heal puts any songs filed under the wrong artist back with their album.
- The Tasks page no longer shows Acquisition Worker and Metadata Refresh as running all the time. They now show as running only while they are actually working, matching the activity drawer in the header.
- The download queue now shows how much is downloaded ("40 MB / 71.8 MB", or just "71.8 MB" when finished) instead of how much is left, which made finished downloads look empty.
- When the same song is on two releases, the Wanted search no longer grabs the same file twice in one pass. A download whose file was already imported by an identical download is now marked done instead of waiting forever, and any download whose files never show up turns into a warning after 6 hours.
- Imports are flagged as weak matches less often. A song that shares its title with others but clearly matches one by length, or whose title differs only in punctuation (like "Laugh/Love/Fuck" and "Laugh, Love, Fuck"), now imports as a confident match. Existing weak-match findings like these clear from Needs review on their own within the hour. Anything you dismissed stays dismissed.
- Albums and artists with no cover art on Cover Art Archive now show the usual disc or person placeholder instead of a broken image (or an empty box in the grids).
- Library Self-Heal now removes records for song files that are gone from disk, checking the whole library instead of only the first 10,000 files. It skips the cleanup if the music folder looks offline.
- Lists no longer shake back and forth when their content is almost exactly one screen tall (for example, a search with a handful of results on a phone).
- Albums and artists only count as missing when a monitored song has no file. Songs you unmonitored (bonus tracks, other editions) no longer turn the light amber or show up under the Missing filter.
- The Artists tab no longer lists artists that only appear as song credits (no albums or songs of their own). They still show up in song credits.
- The Tasks page keeps Refresh in its own header with the running count, which stops the list from jumping while you scroll on a phone.
- Pressing **Request** again on a song you already requested no longer makes a second request, for admins too. The button just shows **Requested**.
- **Fix** on a missing playlist song: **Request it** now shows a spinner and then a **Requested** badge, and it remembers what you requested. Requesting a song there also saves it as that track's match, so the playlist picks it up once it downloads (other users' choices go to an admin, like **This is it**).

- Library artist tiles show the same picture as the artist page. Artists with no picture, including ones you don't monitor, now get one from Deezer the first time their tile loads.
- Chart covers on the Featured tab (Add playlist) load again. They are fetched fresh from Spotify and Deezer, and a cover that still fails shows a placeholder instead of a broken image.
- Finished downloads that were the wrong version of a song (a live or unplugged take, a remix) are now blocklisted and searched again automatically instead of waiting for manual import. It gives up after three wrong grabs for the same song and leaves it for you.
- A download of a song you already own below your quality cutoff now imports as an upgrade instead of waiting for manual import, and playlist downloads keep their link to the song in your library.
- Song and artist names now match when they differ only by accents, fractions or dotted initials ("Beyoncé" and "Beyonce", "33⅓" and "33 1/3", "B.S." and "BS") everywhere names are compared, including imports and library search.
- Albums with no cover on Cover Art Archive now get their cover from Deezer, and artists linked to MusicBrainz now get an artist picture.
- Playlist tracks with a version label from Spotify, such as "Single Version", "Edit", "Bonus Track" or "2006 Remaster", now show as owned when your library has that song, instead of staying missing forever.
- Requested playlist songs with a version label are now found in the music catalog and show up in Wanted as monitored.
- Requested songs that are only on a deluxe or soundtrack edition, or whose title uses a fraction like "33⅓", are now placed on the right album and show up in Wanted.
- The **View missing** list on a playlist now shows each song's real state (Monitored, Requested, Downloading or Not monitored). It used to say "unmonitored" for every song in native mode.
- Playlists set to album or artist mode now request a song by itself when MusicBrainz can't find its album, or when the album it found doesn't contain the song. This works in Lidarr mode too.
- Songs credited to several artists, such as "Angèle & Justice", now match a request for one of them, and labels like "(from GTAVI: The Album)" no longer count as a different version.
- A playlist song whose request is already linked to a file you own now shows as owned, even when the playlist spells the title a little differently.
- ⋮ menus inside pop-up windows now open. They used to open behind the window.
- Badges no longer show a white outline.
- Tapping a status badge on Activity → Queue no longer opens Manual import by surprise. Manual import is in the row's ⋮ menu.
- Artist and album on Activity → Queue line up with the title again for Soulseek downloads.
- Tables that had to be scrolled sideways on phones (users, backups, scrobbling users, import list history) are now normal lists.
- The Lidarr import marked every file as good enough for your quality profile, so MP3s under a FLAC profile never showed as wanting an upgrade. New imports check each file, and the recheck task fixes files imported before.
- Files whose stored quality name didn't match the actual file (for example an MP3 labelled FLAC) are corrected by the recheck task.
- Dropdown lists no longer open with a white background that made the options hard to read.
- Settings pages use the full width of large screens instead of half-width cards.
- Library → Tracks and the artist page show monitoring with the amber light like the rest of the app.

## [0.7.7] - 2026-12-04

The first TrackSeerr release. It began as a fork of plex-playlist-sync. The earlier `v1.0.0` to `v1.0.3`
tags belong to that project.

### Added

- Missing tracks from Spotify and Deezer playlists set to "track" monitoring are now requested automatically as the playlist's owner, so they show up as request cards you can follow (quota and approval rules apply). Each sync logs how many were requested, already owned or waiting.
- Native library management: monitored artists and albums, missing and cutoff-unmet lists, upgrades, rename preview and apply, tag writing on import.
- Acquisition through Torznab and Newznab indexers, qBittorrent, SABnzbd and slskd, with RSS sync, interactive search, a blocklist and failed-download handling.
- Quality, metadata, delay and release profiles, and custom formats.
- Per-indexer seeding rules and seed cleanup.
- Import security: file type checks, quarantine and archive limits.
- AcoustID fingerprint matching and manual import.
- Library health checks against the media server, an issues tracker and a recycle bin.
- Requests with approvals, quotas and auto-approve, plus per-item history.
- Discovery with unified artist profiles and artist tags.
- Import lists from Last.fm, ListenBrainz and MusicBrainz collections, and iTunes library import.
- Playlist sync from Spotify and Deezer, listening playlists, tailored mixes and scrobbling.
- Plex, Jellyfin and Subsonic servers (Navidrome, Gonic, Airsonic), or no media server at all.
- Local accounts with invites and two-factor authentication.
- A two-container setup for exposing TrackSeerr to the internet.
- Notifications through Discord, Telegram, Pushover, webhooks and email.
- A Tasks page for scheduled jobs, log rotation and a mobile-first web UI.
- Optional Lidarr mode with migration to the native library.
- **Existing & future monitoring, add-only bulk edit, and a preview of changes**: choose **Existing & future** to monitor every song you already own plus future releases. In Library → Artists bulk edit, turn on **Keep current monitors (add-only)** to monitor owned files without unmonitoring anything you monitored by hand or requested. Before you click Apply, you see exactly how many albums and tracks will change.
- **Navidrome users without passwords**: with a Navidrome admin account in Settings, TrackSeerr imports every Navidrome user and hands each person their playlists on their own account. They don't need to sign in to TrackSeerr or share their password.
- **Sync Targets by server**: users are listed in a section per media server, and an admin can link a person's accounts when their names differ (Settings → Users).
- **Share adopted playlists**: after adopting a server playlist, pick who else gets it, on the same server or another one. The original owner's playlist is never written over.
- **One Match fix for every server**: Match now pins the song to the file in your library, and every server uses it. Matching on one server only is still there for servers that see different files.
- **Your own Navidrome login** (Settings → Account → Media server logins): each user can save their login for a Navidrome or other Subsonic server, so their playlists go to their own account there. Logins are stored encrypted.
- **Jellyfin play history**: Jellyfin servers with **Read play history** on now send what people play to Last.fm and ListenBrainz. A play reported by two servers is counted once.
- **Adopt playlists from any server**: the Playlists page has a tab for each Navidrome, Jellyfin or second Plex server that lists its playlists. Adopt one to track its missing songs; the original on the server is never overwritten.
- **Match fixes per server**: when you fix a song with Match on the Missing tracks list, you pick the server, and each server keeps its own fixes.
- **Several media servers at once** (Settings → Media Management → Media Server): add Plex, Jellyfin and Subsonic servers such as Navidrome side by side. Each server has its own switches for refreshing after imports, pushing playlists, importing users and reading play history, and you pick which Plex server people sign in with. A server you saved before shows up in the list on its own.
- Playlists go to every server that has **Push playlists** on. Under **Servers** on a playlist you can keep it off a server and see how many songs each server matched.
- **Wrong files** in Library tools: checks every file's audio with AcoustID and lists files that hold a different song from the one they're filed as. Move each one to the song it really is, or delete it. The first check listens to every file (about 100 a minute) and can take several hours for a large library; you can close the window while it runs, and later checks only look at new or changed files. It works like Rename Files: the list is split into a different song and a different version (a remix or remaster AcoustID can't always tell apart), Select safe only picks the clear mix-ups, and you can relink or delete many files at once.
- **Name compilations by series or label** (Settings → Media Management): compilations kept under Various Artists get their series, film or game, or record label as album artist instead (UKF Drum & Bass, Rocky IV, OWSLA). Each song keeps its own artist and MusicBrainz IDs, and folders don't change. The Various Artists MusicBrainz ID is removed from these albums so players like Plex don't show them as Various Artists. Run Retag to apply.
- When a requested song downloads but isn't on any album in your library (a bonus track from a reissue, for example), TrackSeerr looks it up on MusicBrainz, adds it to the right album and imports it, instead of leaving it for a manual import. Songs already waiting for a manual import get one try after you update.
- **Sign in with Plex** under Settings → Media Management → Media Server. Sign in once as the Plex server owner and TrackSeerr uses that account for Plex Home users and other users' playlists. Your `PLEX_TOKEN` is then only used to talk to your own Plex server, so you don't need `PLEX_TOKEN_CONFIRMED`.
- Plex playlist sync matches songs by ID before guessing by name. Spotify songs (and Deezer songs when Deezer includes it) carry their ISRC, which leads straight to the exact file in your library and its Plex track, so a remaster or live copy is no longer picked by mistake. Songs that name matching can't find are looked up on MusicBrainz by artist, title and length, up to 40 per sync.
- **Find match** in Library tools → Not on MusicBrainz: suggests the MusicBrainz release for an album, with how sure it is and which of your files it found. Choosing one links the album, then shows the new file names and tags to approve.
- Library Self-Heal links albums to MusicBrainz on its own when the match is certain (every file found, no close second). The rest appear under **Suggested** in Not on MusicBrainz, where you can tick them and apply many at once.
- **Duplicates** in Library tools: when two copies of the same album or song stop a merge, choose to keep the existing copy, the incoming one, the better quality, or both. The copy you don't keep goes to the recycle bin.
- Library Self-Heal now looks up songs on MusicBrainz by artist and title when AcoustID can't identify them, so files with no fingerprint match still get linked.
- Songs from compilations (Now That's What I Call Music, Ministry of Sound and the like) are filed under Various Artists in that compilation's album, still credited to their own artist. Songs saved under "Unknown Album" or a chart name are filed under the release they really came from. This applies to Self-Heal and to new downloads and scans.
- A song request no longer downloads a whole album when the song is only on an album torrent: TrackSeerr picks the song's file and qBittorrent or rTorrent downloads just that file. When it can't tell which file is the song, the request now says the whole release is downloading.
- Every supported torrent client (qBittorrent, rTorrent, Transmission and Deluge) can download part of a torrent, so a song request takes just that song, and songs inside indexed packs work with all of them.
- Admins can open **Manual search** from a request on the Requests page to see every release and choose which one to grab.
- **Library Self-Heal** task (Tasks page, weekly by default): runs the MusicBrainz release match and then applies the renames Rename Files marks as safe. It never rewrites tags. Pause it to stop automatic renames.
- MusicBrainz Release Match fills in missing MusicBrainz recording IDs from AcoustID when you have an AcoustID API key, so more albums get linked and matched to an edition.
- **Search the whole library** from the Library search box: as you type, a list shows matching artists, albums and tracks from every tab, and suggests the right spelling when you're close ("Zac Brian" → Zach Bryan). The box still filters the page you're on.
- In the Tracks list, click a track's artist or album to open it. Albums and tracks now have an "Open on MusicBrainz" link, like artists already did.
- **Default permissions for new users** in Settings → Requests → Users → Account defaults: choose which permissions people get the first time they sign in with Plex or are added from your media server (the default is still Request music and Report issues). Existing users don't change, and admin can't be a default.
- Creating a user now shows every permission switch, not just a preset. The presets are still there as a starting point.
- **Approve all** on Requests → Pending approves every pending request in one go (only the selected source, if you picked one). Their searches run one after another in the background.
- **Remote path mappings** can be set on each download client (Settings → Media Management → Clients). Use them when the client sees a different folder than TrackSeerr, for example a seedbox whose downloads you copy home. Root Folders & Naming → Download folders now shows each client's folder next to the folder TrackSeerr uses, and warns when TrackSeerr can't see it.
- **rTorrent / ruTorrent** can be added as a torrent download client (Settings → Media Management → Clients). It connects through rTorrent's RPC address (usually ending in `/RPC2`), with an optional username and password, and sets a ruTorrent label. TrackSeerr sends the .torrent file itself, so a remote seedbox doesn't need to reach your indexers. For a seedbox, see "Torrent client on another machine" in the Acquisition guide.
- New **Media Management → Metadata Sources** page with a **MusicBrainz server** setting and a **Test** button, so you can use your own MusicBrainz mirror (for example `http://192.168.1.10:5000`; adding `/ws/2` is fine). AcoustID fingerprinting settings moved here from Root Folders & Naming. Both can be found from the navigation search.
- `{Album Type}` can be a folder of its own in the track formats (for example `Artist/EP/…`), and `{medium:00}` can be used in the Standard Track Format too. The naming token list offers both.
- Songs inside torrent packs and pools can now be found and downloaded on their own. Turn on **Index packs** for a torrent indexer and TrackSeerr reads the song lists inside its pack, pool, chart and "VA" torrents (only the small .torrent file is downloaded). Searches then find songs buried in those packs, Manual search marks them **In pack**, and qBittorrent downloads just that song instead of the whole pack. Needs qBittorrent. See "Songs inside packs and pools" in the Acquisition guide.
- Exclusions: exclude an artist, album or song and TrackSeerr will never request, add, monitor or automatically search for it again, including from playlists, import lists, user requests and new-release checks. Use **Exclude** in the artist, album, song, Wanted and playlist missing-song menus, with an optional reason. Excluding also unmonitors it. **Activity → Exclusions** lists everything excluded and lets you remove entries. Manual search still works, with a warning. See the Library guide.
- An indexer that keeps failing is paused for longer each time, from 1 minute up to a day, so it is not hammered or locked out. One failure never pauses it. TrackSeerr waits as long as the indexer asks when it says to slow down, and at least an hour when it reports its daily API limit. A paused indexer shows on the Health card and in admin alerts, and searches resume on their own when the pause ends.
- Wanted songs and albums that keep coming up empty are searched less often by the scheduled search: after 8 searches in two weeks at most every 6 hours, after 16 every 12 hours, and after 24 once a day. This cuts repeated Soulseek searches sharply. "Search now", searching again after a failed download, and new-release checks are not affected. System events show how many items each search round skipped.
- Health checks: every 5 minutes TrackSeerr tests your indexers, download clients, media server and free disk space, and watches for stalled downloads and downloads waiting for a manual import. Settings → System → Status has a Health card with each check's state, a Check now button, and the alert thresholds (how long something must fail before you are told, the free-space limit, the stall time and how often to repeat an unresolved problem). You get one alert when something breaks and one when it recovers.
- Admin alerts in the bell inbox and browser push, switched on or off per event in Settings → Account. New alerts: service problem and recovery, download stalled, import needs attention, task failed (at most once an hour per task), update available, new user, request limit reached and Soulseek chat request. Existing notification channels need the new events turned on in Settings → Notifications, where events are now grouped.
- When a song or album has been searched 5 times and the only copies found are in formats your quality profile doesn't allow (for example only MP3 320 on a FLAC-only profile), TrackSeerr tells you once: in the item's history, in System events, and through any notification channel with "Only lower quality found" ticked. It never downloads the lower quality or changes your profile on its own. Keep waiting, or allow those formats in the profile. Existing notification channels need the new event ticked in Settings → Notifications.
- Soulseek searches now get past the network's banned search words. The Soulseek server silently returns nothing for some artist names and titles (for example Franz Ferdinand, Depeche Mode, The Beatles). When a search gets no replies at all, TrackSeerr tries again with the song or album title alone, then with a wildcard on the artist or title word, and keeps only files whose folder or file name matches the artist and title. Artists found to be banned go straight to these searches for the next 7 days.
- Activity → Needs review has a "Sharers asking for a reply" list. Some Soulseek users only share after you answer a chat message ("Human check… reply only with this word"). TrackSeerr shows the message there and notifies admins, so you can type the answer and send it. TrackSeerr never answers on its own. It tries another source straight away, and skips that user in searches until you reply or 7 days pass.
- Activity → Needs review has a "Still seeding" list: torrents you removed from the Queue that keep seeding until their seed goal is met, with their ratio and seed time against the goal, the client, the indexer and whether an indexer rule or your global limits apply.
- Activity → Queue has checkboxes: select several downloads and remove them (optionally blocklisting them and removing them from the download client) or search for all of them again in one go.
- An album's track list shows "On <album>" instead of "Missing" for a song you already own on another release. Tap it to open that album.
- Media Management → Monitoring has a "Keep the same song from more than one release" switch. It is off by default, so a song you own on one release isn't downloaded again for another; turn it on to collect every release's copy.
- Library Health has a "Shorten name" button on each "Names too long" finding. It gives a library track its normal Rename name, or shortens any other file or folder in place, without deleting anything. Rename also marks these files with a "Name too long" reason and selects them by default.
- Library Health lists file and folder names that are too long (over 200 bytes) under "Names too long". These names can make the Unraid mover and renames fail. Run Rename to shorten them. This check works even without a media server.
- System → Status shows how many MusicBrainz requests went to the mirror and to musicbrainz.org in the last hour, the request limit, and whether TrackSeerr is pausing either one.
- New page, External services, lists every outside server TrackSeerr talks to, when, and how much.
- Add YouTube Music playlists by pasting their link, just like Spotify and Deezer. No account or API key is needed. The playlist must be Public or Unlisted; private playlists and Liked Music are rejected with a message saying so. Playlists up to 10,000 tracks are read, and music-video titles like "Artist - Song (Official Video)" are cleaned up before matching.
- Compilation files are named after each track's own artist: `Various Artists/Saturday Night Fever (1977)/03 - Yvonne Elliman - If I Can't Have You.flac`. Media Management adds the compilation artist folder name, who a remix is credited to (original artist, remixer, or as MusicBrainz credits it) and where featured artists go; every naming preset sets them, and a new "beets / Picard" preset files compilations under Compilations.
- The Requests page and the Activity Blocklist, Searches and Queue tabs have the fast-scroll rail used in the Library. Date rails for events (requests, history, blocklist, searches, date added) read Today, Yesterday, the last few weekdays, then months and years, in your own timezone; release-date rails group by year, month or day depending on the spread, Blocklist sorted by artist jumps by letter, and lists with nothing to group by (the Queue) are labelled by position.
- "Library Retag" and "MusicBrainz Release Match" show how far along they are on the Tasks page.
- Contribute to AcoustID: add your AcoustID user key in Media Management, then run "AcoustID Contribution" from the Tasks page to submit fingerprints of your files that have MusicBrainz recording IDs, credited to you. Files AcoustID already knows, files that fingerprint as a different recording, and files whose length doesn't match the track are skipped. Media Management shows how many were submitted, imported and skipped.
- Contribute to MusicBrainz: "Not on MusicBrainz…" in the Library ⋯ menu lists albums you own that MusicBrainz lacks (or lacks this edition of). "Submit to MusicBrainz" opens MusicBrainz's Add Release form prefilled with the tracklist, track lengths, label, barcode and Deezer link; log in there, check it and submit, and you come back with the album linked to the new release. You can also paste a MusicBrainz release link to link an album by hand.
- Admins can add and monitor an artist directly: "Add artist…" in the Library ⋯ menu, an "Add as artist" button when a library search finds little or nothing, and an "Add / monitor" button on a Discover artist page for artists not yet in the library (it becomes "Open in Library" once added).
- Each request shows how it was made (manual, playlist with its name, mix, Wanted, discography…), and the Requests page can be filtered by that source.
- "Retag entire library" (retag dialog, or the "Library Retag" task) rewrites tags in the background on every file whose tags differ from the catalog, now including the MusicBrainz album-artist ID, so Plex, Jellyfin and Picard match reliably.
- "MusicBrainz Release Match" task (Tasks page) picks the MusicBrainz release for each album from its release group, so files can carry release and recording IDs. Resumable; runs at MusicBrainz's ~1 request per second.
- The rename dialog can relink all selected audio-mismatch files to their suggested tracks in one go ("Relink suggested"), reporting any it skipped because the right track already has a file.
- The rename preview labels tracks that would move between a Various Artists compilation folder and an artist folder ("Compilation link") and leaves them unticked.
- The rename dialog warns when Plex's "Empty trash automatically after every scan" is on, since a scan during the rename could delete play counts and ratings for moved tracks.
- Scheduled tasks (playlist sync, Wanted sweep, RSS sync, artist refresh, art backfill, mixes, seed cleanup, recycle bin, backups, update check) can be paused and resumed from the Tasks page without changing their schedule.
- Manual runs of the track credits backfill, artwork backfill and artist refresh can be cancelled from the Tasks page; they stop after the current item. Shutting down also stops manual runs instead of waiting for them.
- Wanted lists show when each item was added and can be sorted by it, newest first (not available when Lidarr manages the library).
- Missing tracks from Spotify and Deezer playlists set to "track" monitoring are now requested automatically as the playlist's owner, so they show up as request cards you can follow (quota and approval rules apply). Each sync logs how many were requested, already owned or waiting.
- The library Tracks tab has an "Owned only" switch, on by default, listing just the tracks you have files for; turn it off to include missing catalog tracks.
- Rename preview: a file whose audio AcoustID identifies as a different track in your library gets a "Relink to this track" button. If that track already has a file, you choose which to keep (or switch on "Keep the higher-quality file"); the other goes to the recycle bin.
- The rename preview can check risky moves with AcoustID: "Verify risky" fingerprints those files (about 3 per second, in the background) and compares the audio with the track each file is linked to. Confirmed files are marked "Audio verified" and pre-selected; files whose audio is a different track show what it really is and can't be renamed until relinked. Results are cached, so re-checking is instant. Needs an AcoustID API key in Media Management.
- Renames keep each artist's existing folder, as Lidarr does, and new downloads for that artist go into it too; only album folders and file names are tidied. A new "Rename artist folders" switch in the naming settings renames artist folders as well when you want them consistent.
- The rename preview says why each file would move (artist folder, loose file, format only, album year or title changed, disc layout, track number or title changed, name collision), lets you filter by reason, and pre-selects only the safe, format-only moves. It shows up to 5,000 moves.
- Tracks now record their own artists (performer, featured artists, remixers) from MusicBrainz, file tags and remix titles, so a compilation track knows it is by the Bee Gees rather than "Various Artists". Run "Track Artist Credits Backfill" on the Tasks page once to fill this in for an existing library; scans and refreshes keep it up to date.
- Media Management has a "Replace illegal characters" switch, as in Lidarr: on, "?" becomes "!" and "*" becomes "-"; off, they are removed. The switch sits in the naming settings and is applied by presets.
- Activity has a Searches tab listing every indexer and Soulseek search Trackseerr ran: the query, how many results came back, how long it took, and what triggered it (request, wanted sweep, manual search, retry...). Kept for 30 days.
- Soulseek downloads in the Activity queue show the peer, whether it is a whole folder, and slskd's own state (e.g. "Queued, Remotely"). A new "Blocklist and search again" action drops the current release and looks for another.
- The slskd download client has a Soulseek tuning section: peer queue and speed limits, ignored users, search timeout and spacing, and how long a stuck transfer may wait before Trackseerr tries another peer.
- Indexer priority (1–50): breaks ties between otherwise equal releases, so a preferred indexer's copy wins; a better release from a lower-priority indexer still wins. Soulseek results use their slskd client's priority.
- Download client priority (1–50) and an Enabled switch: grabs go to the highest-priority enabled client for their protocol, clients with equal priority take turns, and if a client can't take a grab the next one is tried (the failed client is skipped for 5 minutes).
- Reject current release: from an album's or track's history, or from Manual Search, blocklist the release behind the current files and search for another; the current files stay until the replacement imports.
- Manual Search has a History tab for the album or track, shows when the automatic search last ran and what it found, and flags releases that are blocklisted (with the reason and date), already downloading, or held by a delay profile.
- Album and track history shows each release's name and quality, says what an upgrade replaced, and has a Releases filter for the download, import, replacement and blocklist trail.
- Manual search: search every indexer for an album or track from the album view or the Missing and Cutoff Unmet pages, see each release's quality, size, seeders, age and score with the reasons it would be rejected, and download the one you want.
- Download clients can be edited.
- Fix unmatched playlist songs from the tracklist: users search the catalog for the right song and suggest it (an admin approves it from the Issue in one click), request it if it's not in the library, or report it. Admins can also mark a song unmatchable so it stops counting as missing. Approved fixes apply to every playlist on the next sync, for the TrackSeerr library, Plex and Jellyfin.
- Backup and restore: scheduled and on-demand backups of the database and settings, with restore from the System page.
- Changelog: a "What's new" section on the System page and a one-time notice for admins after an upgrade.
- Lidarr-compatible API, so Prowlarr can sync its indexers to TrackSeerr.
- Transmission, Deluge and NZBGet download clients.
- Per-user notifications: an in-app inbox and browser push notifications, with per-user preferences.
- Release calendar for monitored artists, with a private iCal feed for calendar apps.
- Bulk retag: preview tag changes across many albums, then apply them in one step.
- Update check: the System page shows when a newer TrackSeerr release is available, and the check can be turned off.
- Library filters: narrow artists, albums and tracks by genre (include or exclude), decade or year range, country, release type, solo or group, band size, year formed, popularity and tags, with new Formed, Year and Popularity sorts.
- Artist facts: band type, current member count, years active and Deezer fan count are fetched for library artists on refresh.
- Smart collections: playlists built from library filters, previewed live and pushed to your media server, either auto-updated on every sync or one-time; build them from Playlists, from a filtered Library view, or under Library → Collections.
- Lidarr import report: every import saves a report comparing Lidarr's counts with what was imported, per artist, and listing anything skipped; download it from Settings → Library manager.

### Changed

- Playlist sync is much faster with several servers: songs that aren't in your library get one quick search per server instead of a full search.
- A person with no account on a server is now skipped there instead of marked as failed, and a saved Navidrome login always wins over a matching name.
- Library health checks every server that refreshes after imports, each with its own path mapping, and shows which servers are missing a file. A server that's offline during a check keeps its earlier findings.
- Tailored mixes (Daily Blend, Discover Weekly, Artist Radio) go to every server that takes playlists, and the Mixes tab shows whichever media server you use.
- Navidrome and Jellyfin now find songs as well as Plex does: by ISRC and MusicBrainz first, then across "$"/"s" and "The" spellings, every credited artist, censored titles and common song titles, without picking a remix or live version by mistake.
- `MEDIA_SERVER` is no longer used. Every complete `PLEX_*`, `SUBSONIC_*` or `JELLYFIN_*` block in your environment adds a server, and you can add more in Settings.
- A second server of the same kind gets a numbered name ("Plex 2"), and two servers can't share a name.
- Task names and messages no longer say Plex when they work with any media server: the playlist task is now **Playlist Sync**, and "ready in Plex" notifications now say "ready in your library".
- Plex can now be added in Settings as well as with `PLEX_URL` and `PLEX_TOKEN`.
- **Suggested** in Not on MusicBrainz only lists matches that are at least 60% sure, and no longer suggests a Various Artists compilation or DJ mix unless the album's title matches it, so applying suggestions doesn't move songs back under Various Artists. Select sure only and the boxes ticked when the list opens now start at 70%. Find match still shows every option.
- **Duplicates** and **Not on MusicBrainz** in Library tools now look and work like Rename Files: filter chips, Select all / Select safe only (sure matches for MusicBrainz), a selected count, and the action buttons at the bottom. Duplicates can now keep the better quality copy, or both copies, for many albums at once.
- On phones, the lists in Library tools (Rename Files, Retag, Wrong files, Duplicates, Not on MusicBrainz) now fill the screen instead of stopping halfway. **Find match** shows each possible match on one short line with how sure it is, how many of your songs it found, and how many tracks the release has; the reasons and track list are under **Show details**.
- Songs from compilations are now filed under their own artist's single or album, so Plexamp shows far fewer "Various Artists" albums. This covers compilations from your Lidarr import, song requests, playlists and new downloads. A compilation stays together only when you monitor that album yourself, or when you switch on **Keep compilations together** in Settings → Media Management (off by default). Library Self-Heal does the moving; run Rename Files and Retag afterwards. Songs MusicBrainz only knows from compilations stay where they are.
- Library Self-Heal shows which step it is on ("Step 4 of 11 · Linking albums") instead of a counter that keeps restarting, and scheduled runs now show progress too.
- Switching on one song in an album now also monitors its album and artist, so the song is really searched for. The album's other songs stay as they were.
- TrackSeerr no longer contacts plex.tv with your Plex token unless it can tell the token is your own sign-in token. If your Plex server doesn't say, Settings → System → Status explains why, home users come from your Plex server only, and other users' playlists aren't changed. To fix it, use **Sign in with Plex** (see Added).
- Rename Files now pre-selects renames that only remove a copy number like " (1)" or stray spaces from a name, even when AcoustID flags the audio, because the name still names the same song. If the name without the copy number is already taken by another file, the rename is marked as a name collision and left unselected.
- After this update, TrackSeerr tidies your artists once in the background (it backs up the database first, and you can see it on the Tasks page): artists listed twice under different spellings ("Jay Z" and "JAY-Z") become one, artists that were matched to the wrong MusicBrainz artist are fixed, and combined names like "2Pac; Dr. Dre" are filed under the main artist. Files are not moved; run Rename Files afterwards if you want the folders to follow. The MusicBrainz release match task runs the same tidy-up.
- Backups no longer pile up. Every backup older than 28 days is deleted automatically, including manual and pre-restore backups, and the newest scheduled backup is always kept so you always have one to restore. Change the number of days in Settings → System → Backups → Settings ("Keep Backups For"). Cleanup runs after each backup and as soon as you save a new value. This replaces the old "keep the last 7 scheduled backups" setting.
- The web app loads much faster, especially on phones. Pages load only the code they need (the first download is about a quarter of its old size), responses are compressed, and the app's files are cached by the browser between visits.
- Artist pages open instantly. The nightly artist refresh now prepares each library artist's page (Deezer link, discography and top songs), and an artist page that isn't ready yet fetches its details and top songs at the same time instead of one after the other.
- Pages no longer wait for background work. Browsing the library, artist pages, settings, requests and activity read the database alongside downloads, imports and scheduled tasks instead of queueing behind them.
- The Albums list's A–Z and year scrubbers and the first page of the Tracks and Albums lists load several times faster on large libraries.
- The Library page's totals load in a fraction of a second on large libraries instead of several seconds, and no longer hold up the rest of the app while they load. TrackSeerr also keeps more of its database in memory, so browsing large libraries is quicker.
- Manual search for a song also searches its album when the album name is different, and when Soulseek returns nothing it tries again around Soulseek's banned search words, the same way automatic searches do.
- Manual search is easier to find: an album's **⋯** menu on the artist page has **Manual search…**, and each song in an open album has a search button, like in the album details window.
- TrackSeerr is gentler on the MusicBrainz mirror: at most 3 requests per second and 2 at a time (set with `MUSICBRAINZ_MIRROR_RPS` and `MUSICBRAINZ_MIRROR_CONCURRENCY`). When the mirror asks it to slow down, it waits as long as asked, and it stops asking a mirror that keeps refusing it.
- On phones, task rows on the Tasks page show icon-only Run and Cancel buttons and drop the Running badge while the progress bar shows, so task names have room (they wrap to two lines instead of being cut off).
- The Requests page loads in pages and scrolls smoothly with thousands of requests, instead of loading every request at once.
- Approved requests (manual, automatic, playlist and discography) now add the artist to the library and monitor exactly what was requested, so they appear under Wanted → Missing and in the library's missing counts before anything downloads. Existing approved requests are picked up by the next Wanted sweep.
- Relinking, verifying or applying in the rename dialog now refreshes only the affected rows instead of rescanning the whole library.
- With "Rename artist folders" off, renames and imports keep an artist in the folder where most of their files already are, instead of a folder rendered from a differently spelled artist name.
- Disc folders follow the discs you actually own: a single-disc rip of a multi-disc release no longer gets a "Disc 01" folder, in renames and new imports.
- The library-wide rename preview says how many files need a rename in total when it shows only the first 5,000.
- Every remaining browser checkbox, radio button and slider (permissions, rename/retag, profiles, notifications, logs, calendar, mixes, user presets) now uses the app's own switches, selection boxes and sliders.
- Activity (Queue, Searches, History, Blocklist, Needs Review), Wanted and album cards use one compact layout on every screen: details get the full width, all actions sit in one ⋯ menu, extra details open with a chevron, and items needing attention get a tappable badge and an amber dot on the menu.
- Lists, panels and modals show the tape-deck loader with rotating messages while loading, instead of a plain spinner.
- The Tasks page groups tasks by purpose (Library, Acquisition, Metadata & art, Maintenance, Playlists & listening) in collapsible sections, pins running tasks at the top, adds a filter box, and shows one compact row per task with details and run history a tap away.
- Artist discographies follow the artist's metadata profile: releases outside it are hidden by default (the toolbox toggle still shows them), empty tabs disappear, and remixes get their own tab instead of landing in Studio.
- Opening a section in the navigation menu now closes the others and scrolls it into view, so its pages are visible on a phone.
- Playlist cards fold their sync-target users behind a "N of M users" toggle, flag playlists that have no users assigned (so they are not pushed to the media server), and explain what each monitor mode does with missing songs.
- Playlist sync skips playlists whose source list, users and your library haven't changed since the last sync, so big lists no longer rematch every 10 minutes. Newly imported music still triggers a rematch, and every playlist is fully resynced once a day; "Sync now" always syncs everything.
- Sorting and searching the library Tracks list is now near-instant on large libraries (hundreds of thousands of catalog tracks), and no longer stalls other pages while it runs. The first start after updating builds a new search index, which can take a minute on a big library.
- New installs use the Trackseerr naming preset: artist and album names exactly as written (accents and & kept), Lidarr's handling of characters a filesystem can't store (? → !, * → -, / → +), a "?" at the end of a track title dropped as Lidarr does, and "..." in titles kept. "Lidarr Standard" is now "Lidarr Default" with Lidarr's real out-of-the-box naming, every preset explains who it is for, and the unused "clean artist names" setting is gone.
- A failed download (torrent, Usenet or Soulseek) now searches for the track again right away instead of waiting for the next wanted sweep; a failed album download re-searches its tracks.
- A torrent that has downloaded nothing after 2 hours (no seeders) is removed, blocklisted and searched again. Torrents with any progress, or seeding, are never touched. Set `TORRENT_DEAD_MINUTES` or a client's `dead_torrent_minutes` to change the wait.
- A Soulseek download still queued by the peer is given up after 15 minutes (was 30) and another source is searched at once.
- Soulseek album requests now grab a whole folder from one peer instead of a single file. The folder must have the album's track count (up to 2 bonus tracks), at least 80% of its track titles, and a matching total length when the album's tracks are known. Multi-disc albums are not grabbed from Soulseek yet.
- Soulseek: among files of the same quality, peers with a free upload slot, then a shorter queue, then a faster connection are preferred; peers with a queue over 50 are skipped; files whose length is far from the track's known length are skipped (catches the wrong mix or edit); searches to slskd are spaced at least 5 seconds apart.
- Automatic searches that find nothing retry with simpler queries: the main artist only, without "feat." credits, then the bare title with any remix name kept. Results from these retries must match the artist, title and remixer, so a remix request never grabs the original mix. Every indexer and Soulseek search is now logged with its query, result count and time.
- Download clients must pass a connection test before they can be saved, and the add/edit form has its own Test button.
- The Lidarr library import is much faster: it asks Lidarr for each artist's tracks in one go instead of album by album, and database writes are quicker everywhere.
- Adding a Spotify or Deezer playlist loads its tracks right away. Each playlist on the Sync tab shows its track count and a Tracks button listing every song, with missing tracks highlighted after a sync.
- The Lidarr library import now shows as a running task in the task drawer, with progress and a cancel button, and the logo animates while it runs.
- The "Smart collection" button is greyed out in Lidarr mode, since smart collections need TrackSeerr as the library manager.
- Phone navigation is tidier: the header shows only the essential shortcuts and no longer scrolls, the Calendar now lives under Wanted, and the notification bell is in the menu drawer (desktop keeps its header bell too).
- Issues now live under Requests → Issues for admins as well as users; Activity no longer has an Issues tab and notification links open the new page.
- Library and artist-page tools (select, manual import, rename, retag, scan, refresh, monitored and profile filters) are grouped in a single ⋯ tools menu on every screen size.
- Databases and backups from before this release can no longer be upgraded or restored: TrackSeerr now starts from a single v71 schema. Start with a fresh database.
- The app now runs as `python -m trackseerr` (was `python -m plex_playlist_sync`), including the `init-dmz` command.
- Artist and album metadata from MusicBrainz and Deezer is now stored locally and refreshed on a schedule, so artist refreshes make far fewer requests to those services. Refreshing an artist by hand always fetches fresh data.
- When the MusicBrainz mirror is down, TrackSeerr switches to musicbrainz.org without waiting on the mirror for every request. When both are down, scheduled refreshes pause and retry the skipped artists on the next run.
- Deezer requests are paced to stay under Deezer's rate limit, and a "quota exceeded" reply is retried instead of being treated as missing data.

### Fixed

- Playlist track requests without an album name (and requests whose album title includes remaster or deluxe suffixes) now resolve and monitor the right song in your library instead of leaving the artist added with nothing monitored.
- Library health no longer flags your whole library for Navidrome. When Navidrome gives full file paths, TrackSeerr maps them on its own, and when it gives made-up paths, the check tells you to turn on **Report Real Path** instead. A message from one server now shows even when the other servers checked fine.
- A scheduled or one-shot sync that pushes to several media servers now reports a failure on any of them, naming the server, instead of only the first server's result.
- When a playlist starts syncing to a different Navidrome account (for example after you save your own login), the old copy TrackSeerr made is removed instead of left behind as a duplicate.
- A scheduled sync keeps going to your other media servers when one of them fails.
- Sync now on the Playlists page shows in the TrackSeerr logo menu, with which playlist is syncing to which server.
- After an update, the app no longer keeps showing the old version until you force a refresh.
- Songs a playlist sync found through their ISRC or MusicBrainz are no longer listed as missing right after the same sync, and each sync searches your media server half as often.
- Songs you fixed with Match are no longer listed as missing again right after a playlist sync.
- Library refreshes after imports, renames and scans now happen even when your main server is offline or isn't Plex.
- Play history is read from every Plex server with **Read play history** on, not just the one people sign in with, and a second Plex server no longer uses the sign-in owner's Plex account.
- User refresh, the rename safety check, and one-off (`RUN_ONCE`) syncs now cover every server, and one-off syncs also use servers saved in Settings.
- With Navidrome or Jellyfin as your main server, the playlist user pickers, the Mixes tab and the play history setting no longer disappear.
- Find match showed confidence a hundred times too high ("5000% sure").
- Wrong files and Rename Files' audio check no longer flag a song as wrong when AcoustID's main match agrees with the song title (even if a lower AcoustID result matches another song in your library), and treat spellings like "Thirty Days" vs "30 Days", "B4" vs "Before", censored words and spacing differences as the same song. Relinking a duplicate unlinked track row on an album now removes the emptied row instead of leaving a missing track behind.
- Library Self-Heal no longer creates empty artist entries for compilation songs that stay under Various Artists, merges duplicate artists with the same name (including names written with `&` like "Blatta&Inesha"), moves single-artist albums stuck under Various Artists to their artist, and fills in compilation series and soundtrack names on Various Artists albums automatically.
- Wrong files: Select safe only now leaves out songs that two files both claim (at least one of them is wrong) and tracks on DJ mixes, where AcoustID is unreliable. Those rows are marked Shared song or DJ mix. Relinking several files that point at the same song is refused, so neither is sent to the recycle bin.
- The Wrong files check and Rename Files' audio check show by name in Activity and the task list, instead of "rename_verify".
- Relinking many files at once (Wrong files, or Relink suggested in Rename Files) now handles albums where every song is shifted by one. Files swapping places in the same batch no longer count as a clash, so neither copy is sent to the recycle bin.
- Downloads are no longer thrown away as "already own this song" when AcoustID lists a different song first for the same audio (Kendrick Lamar's "Black Boy Fly" kept being discarded as "Bitch, Don't Kill My Vibe – Remix"). TrackSeerr now checks every song AcoustID suggests and keeps a file whose own title matches the song you asked for.
- When Self-Heal removes a wanted song, the request it came from is searched again instead of disappearing from Wanted. This brings back playlist songs removed from "Unknown Album" folders by the previous update. Removing a song with download history no longer fails, and an "Unknown Album" stuck under Various Artists goes back to the artist its folder is named after.
- Library Self-Heal no longer links an "Unknown Album" (songs from a playlist with no known album) to a single compilation. That could move the album to Various Artists and add the compilation's whole track list as wanted songs. Self-Heal now files each song under its own release, and repairs albums it already linked this way: the link and the compilation's wanted songs are removed, and the album is deleted once it's empty.
- **Name compilations by series or label** now uses the film title for soundtracks even when your library doesn't know the album is a soundtrack ("The Harder They Come" was named after its label, Island). Run Self-Heal, then Retag.
- Retag writes release dates as plain dates (2020-01-24) instead of a full timestamp, so MP3 dates stop showing as changed on every preview. FLAC and Ogg files now also update their older track and disc total tags, so a wrong total no longer comes back after a retag. Run Retag once to clean up files that already have the timestamp.
- **Name compilations by series or label** no longer picks a "best of" list or award as the album artist (Saturday Night Fever was showing as "Absolute Radio's The 100 Collection"). Soundtracks now use the film or game title first. Run Retag again after you update.
- Songs downloaded from a compilation are moved to their artist's own single or album right after import, instead of waiting for the weekly Library Self-Heal.
- Library Self-Heal finds more artist releases for compilation songs: it searches Deezer for the song directly, treats "Instrumental", "Original Mix", "Radio Edit" and similar as the same song, prefers the original release over deluxe editions, and accepts the artist's own soundtrack album as a last resort.
- TrackSeerr no longer downloads the whole Various Artists "discography" into your library, and Library Self-Heal removes the empty Various Artists albums it added before (only albums with no files, downloads or requests).
- Library Self-Heal moves far more compilation songs to their own artist. When a song on a compilation only exists on that compilation, Self-Heal now checks several MusicBrainz matches for the same song instead of just one, skips live versions that don't match, and finds the studio album. If the artist has no studio release of the song, it uses their own best-of. The Self-Heal log now says why each song was left under Various Artists.
- When MusicBrainz only knows a song from a compilation, Library Self-Heal now looks for the artist's own single, EP or album on Deezer and files the song there (for example Julian Convex's "Impro" single instead of The Jazz Hop Conspiracy). These albums show in Library tools → Not on MusicBrainz with the add-to-MusicBrainz form already filled in from Deezer.
- Compilation files no longer get moved into another artist's folder (some had ended up under "Carl Douglas"). Run Rename Files once to put them back under Various Artists.
- A download that was waiting for a manual import and gets retried now imports from the file on disk, instead of failing because Soulseek had already forgotten the transfer.
- When adding a missing song from MusicBrainz, a title like "I Miss My Baby - 1972 Version" is also looked up as "I Miss My Baby", and the match is only used when its length is within 3 seconds of your file. Live, remix and other versions are never swapped for the plain song.
- When two requests want the same file, a delay profile now holds it once instead of starting a second wait for the copy.
- A song that already waited its full delay no longer waits again when that download fails; the next copy found within a day (or twice the delay, if longer) is grabbed straight away.
- Downloads that finish but need a manual import now show in History as **Needs import**, instead of stopping at "grabbed".
- Files titled like "Song (Jack Mix; 2006 Remaster)" now match the library's "Song (Jack Mix)" instead of waiting for a manual import.
- A song grab from an album torrent now finds the song's file when the file name credits a different artist (for example "Silkroad Ensemble - Green" on a Yo-Yo Ma album), so only that file downloads. It only does this when exactly one file matches.
- Manual search now warns you when a song grab will download the whole torrent because TrackSeerr can't find the song's file in it or the download client can't download single files.
- Manual search on a song from an artist's page now searches under that artist instead of "Unknown Artist".
- Manual and automatic song searches no longer reject a full-album torrent for too high a bitrate. The album torrent's size is now checked against the album's length, since only the song's file is downloaded from it.
- Opening an album in the Library loads its track list even when the album isn't monitored and only Deezer knows it, so you can use Manual search on one song without monitoring anything.
- TrackSeerr now shows up in your Plex devices as "TrackSeerr" for every request, not just for Sign in with Plex.
- The System Status page shows the Plex token warning and what to do about it, instead of a plain green "Connected".
- Playlist sync pushes your playlists to your own Plex account again. Since this morning's update it could fail with "Unable to find user" when your Plex server reported your account under a different name than plex.tv.
- Requested songs whose title differs slightly from the album's track list, such as "(feat. …)" versus "(ft. …)" or an added "Edit" or "Original Mix", now link to that song. They are monitored and show on Wanted → Missing. Requests that couldn't be linked are tried again every day.
- In an artist's album list, a song's status badge and its Monitored label now change as soon as you flip its switch. On phones the song rows fit the screen and the title stays readable.
- A manual grab of an album torrent for one song downloads only that song when the torrent client can download part of a torrent, as automatic grabs already did.
- MusicBrainz matching ignores edition words such as "Deluxe Edition", "25th Anniversary", "Remastered" or "Hi-Res Version", so a remastered album now matches the original release and links on its own.
- Deluxe and remastered albums with bonus tracks now link to MusicBrainz on their own: matching checks every edition of the album, not just the first one, so bonus tracks are found.
- Suggested matches prefer the artist's own album or single over a Various Artists compilation, and guesses with no matching tracks are no longer listed.
- Duplicates no longer lists an album several times when singles or live albums share its title: the studio album is picked.
- **Keep better quality** no longer throws away a file just because its sample rate or bitrate was never read. It compares only what both files report, then their size.
- On phones, long names in the Suggested list and in Duplicates stay inside the screen. Duplicates shows its buttons first and folds the track list behind **Show tracks**.
- Plex playlist sync finds songs with common titles ("Harvest", "Songbird") that it used to list as missing: when the first search misses, it searches within that artist in your Plex music library.
- Plex: TrackSeerr no longer makes your Plex server disappear from Plex apps when `PLEX_TOKEN` is the server's own token. It reads the admin's name from your Plex server instead of plex.tv, warns under **Settings > System > Status** when it sees the server's own token, and shows up in your Plex devices as TrackSeerr.
- Song downloads from a remote client (for example a seedbox with Syncthing) now wait for the song to arrive, like whole albums do, instead of stopping at "Selected file not found". Downloads already stuck on that message are retried.
- rTorrent: seeding time now counts for torrents where only some files were downloaded, so time-based seed rules can finish them.
- Library Self-Heal no longer starts a second copy of itself when its schedule comes due while you are already running it by hand.
- With rTorrent, a download of selected files now shows as complete when those files are done, instead of staying at a low percentage because the rest of the torrent was skipped.
- Library Self-Heal folds an album that isn't linked to MusicBrainz into your same-titled album that is ("Hunky Dory  (2015 Remaster)" into "Hunky Dory", "Violator (2006 Remaster)" into "Violator"), whatever its size, as long as only one album matches and the songs don't already have files there.
- More albums link to MusicBrainz: album titles now match even with a year, "- Single"/"- EP", a disc number or a remaster note at the end ("The E•N•D (2009)", "In the Dark [2013 Remaster]"), and an album whose songs all belong to the same MusicBrainz album links even when the titles differ. New albums no longer get the year or "- Single" added to their title.
- AcoustID matches are accepted for the same song with a small title difference ("Tonite"/"Tonight", "Sister Morphine (2009 Mix)"), when the artist matches. Different versions (remixes, dub edits, live, instrumental) are still kept apart.
- New downloads and scans no longer create the duplicates the weekly repair has to clean up: "JAY‐Z" files under "JAY-Z", "Simon and Garfunkel" under "Simon & Garfunkel", "2Pac; Dr. Dre" under 2Pac (when 2Pac is matched on MusicBrainz), "Hunky Dory (2015 Remaster)" under "Hunky Dory", and a playlist song tagged with its single's title goes onto the album you already have that contains it.
- One-song albums created by playlist imports (like "Something - Remastered 2009") are folded into the real album you already have ("Abbey Road") by MusicBrainz Release Match and Library Self-Heal. The song keeps its file, history and requests; only the extra album disappears. Run Rename Files afterwards to move the files into the album's folder.
- The Requests page updates on its own while requests are in progress, so a finished request moves to Fulfilled without a refresh.
- On phones, the Library search results now span the whole toolbar instead of only the search box, so long names are no longer cut off.
- Rename Files no longer flags a file as "Audio is a different track" when AcoustID found the same song under another edition (a remaster, album or single version). These now show as "Same song, other edition" and can be renamed.
- Re-applying a rename no longer moves a file from "Song (1)" to "Song (2)" (and so on) when its proper name is taken by another file; it now stays where it is. Shorten name works the same way.
- MusicBrainz Release Match now finds the right edition for albums with many editions (Abbey Road, Rubber Soul and the like). It used to read only the first part of the edition list and give up. Run it again after updating.
- Many fewer albums show as "Not on MusicBrainz": single tracks from playlists are now matched through the song itself, and names like "Hotel California - 2013 Remaster" match the original album.
- Artists are only matched to a MusicBrainz artist with the same name (so "FELIX" is no longer matched to Felix Mendelssohn).
- Opening an album from "Not on MusicBrainz" no longer closes the list, so you keep your place. The list is also in the artist page's tools menu.
- Downloads synced from a remote seedbox are no longer failed and blocklisted when the folder appears before the music does; TrackSeerr waits until the files finish syncing, and the request shows why it is waiting or why a download failed.
- Downloads that your client moves after finishing (for example ruTorrent's AutoMove into a seeding folder) now import, as long as a remote path mapping covers the folder they move to. Before, they were refused as "outside every download folder".
- Approving a request is now instant: the row leaves the Pending list straight away with an "Approved" message, and the search for it runs in the background instead of holding up the page. Approving many requests no longer starts many searches at once.
- On desktop, the scroll bar's date labels (for example "Yesterday" or "Fri 13" in Activity) no longer spill out of the bar; the bar widens to fit them. Mobile is unchanged.
- A finished download whose files haven't reached TrackSeerr yet (for example while a seedbox sync is still copying them) now waits with "Waiting for files to appear" and is tried again, instead of being marked failed and blocklisted.
- If `ADMIN_PASSWORD` is turned down (for example because it is too common), the sign-in page now says why no admin account was created, instead of only "Invalid username or password".
- Adding an artist whose name contains characters that aren't allowed in folder names (for example AC/DC) no longer creates a folder inside a folder; the name is cleaned the same way the naming settings clean it.
- The `MUSICBRAINZ_URL` and `MUSICBRAINZ_MIRROR_URL` environment variables now work: when set, they choose the MusicBrainz server and lock the setting on the Metadata Sources page.
- Adding a Spotify playlist works again. Spotify stopped sending cover art for some playlists, which made adding them fail.
- Database backups no longer freeze the app while they run.
- A scheduled backup no longer runs every time TrackSeerr restarts; it waits until the backup interval has passed since the last one. Temporary files left by an interrupted backup are cleaned up and no longer listed as backups.
- The Pack Index now finds older packs too: besides reading the newest releases, its daily run searches the indexer for pack names ("Dj Pools Music Pack", pack, pool, megapack, chart, VA), so songs in last summer's pools can be found. Pressing **Run now** on the Pack Index task always does this full run instead of waiting a day.
- Songs imported from DJ pools no longer keep the BPM in their title ("Gotta Be Cool 124" becomes "Gotta Be Cool"), file names like "Coolio Feat. L.V. - Gangsta's Paradise" give the right song title, and a file with no album tag goes into "Unknown Album" instead of a folder named only by its year.
- When a song download contains several files and none of them is the wanted song, TrackSeerr now marks it failed, blocklists that release and searches again, instead of leaving it in the Queue waiting for a manual import. The files can still be imported by hand.
- Grabbing a second song from a pack that is already in qBittorrent now adds that song to the existing torrent instead of failing. Removing one of those songs from the Queue only stops that song's file, and seed cleanup waits until every song in the torrent has finished. Manual search no longer marks the other songs in a pack as "Already downloading".
- TrackSeerr never changes or removes a torrent that is in qBittorrent under another app's category.
- A bad .torrent file from an indexer now fails just that release instead of pausing all torrent downloads for 5 minutes. Magnet links that use the short (base32) hash format are now tracked correctly, and qBittorrent 5's "stopped" states are understood.
- Usenet downloads that SABnzbd can never finish (password-protected, over its size limit, or paused as a duplicate), or that were deleted in SABnzbd, are now marked failed and searched again instead of waiting in the Queue forever.
- Torrent grabs work when qBittorrent runs behind a VPN. TrackSeerr now downloads the .torrent file itself and hands the file to qBittorrent, the way Sonarr, Radarr and Lidarr do, instead of giving qBittorrent a Prowlarr link it might not be able to reach. Magnet links are passed on as before.
- Torrent downloads work again with newer qBittorrent versions. qBittorrent 5 replies "accepted, still fetching" when a torrent is added, and TrackSeerr treated that as a failure, so every torrent grab failed and a song grabbed from a pack left a stopped torrent behind.
- Automatic searches no longer download unrelated releases from usenet or torrent indexers. Some indexers return loose matches for short song titles (for example "17" or "U R"), and the first acceptable one was grabbed. A result now has to name the artist and the song or its album.
- Manual search no longer sends your Prowlarr API key to the browser inside download links. TrackSeerr adds it back when you grab, and only for links that point at that indexer's own address.
- After updating, the web interface could stay on its loading screen forever: a one-time rebuild of the pack song list locked the database. The rebuild is now fast and lets the app keep working while it runs.
- Songs found inside DJ pools match the right version: pool tags like "(Clean)", "(Dirty)", "Ft …", BPM and key are ignored when comparing, so a request for the original no longer picks a remix, intro or acapella. Pool MP3s get their quality from the file (for example MP3 320) instead of "Unknown".
- The Pack Index task shows its progress on the Tasks page and a summary when it finishes (packs read, songs indexed, skipped and failed).
- Torrent and Usenet searches no longer return music videos (720p/1080p, x264, DVDRip and similar releases or video categories).
- When a search for one song downloads a whole single or album, TrackSeerr now imports only that song, once, in the best format your quality profile allows, onto the song already in your library. Before, it could import every file in the download as new, wrongly named songs, and files that ended up with the same name could overwrite each other. Other files are left in the download folder, and a download with no matching file goes to manual import.
- An album download that has each song in two formats (for example FLAC and MP3) imports only the better copy of each song.
- Turning an album's monitoring on or off now updates its open track list straight away.
- Artists, albums and songs with names in Japanese, Korean, Chinese, Cyrillic and other non-Latin scripts can now be excluded. Before, excluding them silently failed.
- Excluded artists, albums and songs now look excluded: the monitor switch turns red with a ban sign and can't be switched on, and hovering it says why. Their menu offers **Remove exclusion** instead of **Exclude**. Monitoring an excluded item, including with bulk edit, is refused with a message instead of silently doing nothing.
- A qBittorrent category folder set as a plain name (like `music`) is now read as a folder inside qBittorrent's default save folder. Before, the Health card showed a false "folder not found" error for it.
- The container starts again. A new release of a library TrackSeerr uses (deezer-python 8) dropped a module TrackSeerr needs, and images built after it crashed on boot with "No module named 'httpx'". Images now include it directly, and a broken image can no longer be published.
- An indexer address ending in `/api`, like the one Prowlarr copies for an indexer, now works. Before, TrackSeerr added a second `/api` and every search failed. The Add indexer form now shows the right example and says how to sync all your Prowlarr indexers instead.
- Seeding rules now reach qBittorrent 5. qBittorrent 5 rejected the seed ratio and seed time TrackSeerr sets per torrent, so its own global seed settings applied instead. If you use per-indexer seeding rules with qBittorrent 5, torrents grabbed before this update still have the old limits.
- A wrong SABnzbd API key now fails the connection test. Before, the test passed and downloads failed later.
- Indexer errors are now shown as errors. Before, an indexer that answered "API limit reached", "wrong API key" or "slow down" looked like a search that found nothing, and nothing told you it was failing. Those searches now appear as failed in Activity → Searches and no longer count toward the "searched often with no luck" slowdown.
- Indexers that have no music search are now searched with a general search instead of returning nothing. TrackSeerr checks what each indexer supports once a day.
- The Unraid templates for the single container and the Core container now have a Timezone setting, like the Requests container.
- Songs missing from your synced playlists are now searched less often when they keep coming up empty, the same as other wanted songs, and the count carries over when a playlist re-syncs. Before, they were searched every hour.
- The search box in the navigation menu now finds every settings card, not just the older ones: Health and its alert thresholds, software updates and the changelog, backups, log settings, web push and delivery preferences, Soulseek tuning, fingerprinting, compilation naming and more. Each notification event can be found by name (for example "Only lower quality found"), and pages can be found by what's on them, such as "chat challenge" for Needs review. A few results that landed on the wrong spot now go to the right one.
- A wanted song you already own under a slightly different title is no longer downloaded over and over. Before, "Blue Dress - 2006 Remaster" kept being downloaded and thrown away because the library has it as "Blue Dress / Interlude #3", and "The Same Situation" because the library has "Same Situation". The song now counts as owned and stops being searched. This also works when one side has no length (MusicBrainz lists none for some tracks, and song requests have none), as long as the download was matched to the song you own.
- Songs requested from a playlist now import into the right album when the playlist names a special edition (for example "BEYONCÉ [Platinum Edition]" lands on "BEYONCÉ"). Before, these downloads waited in the Queue for a manual import. A file whose length is clearly different from the song (such as a live recording of a studio track) is no longer matched by title alone.
- When slskd loses its connection to the Soulseek network, searches no longer quietly report "0 results" for hours. TrackSeerr pauses searching, asks slskd to reconnect every 10 minutes, shows the failure in the search log, and tells you through System events and any notification channel with "Search source disconnected" ticked (existing channels need it ticked in Settings → Notifications). Failed searches no longer count toward the "Only lower quality found" notice.
- Playlist sync finds songs you already have in Plex when the artist is spelled or credited differently, such as "Ke$ha" for "Kesha", "The Black Eyed Peas" for "Black Eyed Peas", or "Argy;Alok;Adam Beyer" for "Argy". These no longer show as missing. When Plex has both the original and a remix, the playlist gets the version it asked for.
- Album and artist art no longer stops loading ("Authentication required") after the app or browser is closed and reopened. The sign-in cookie now lasts as long as your 7-day session and is restored automatically if the browser drops it.
- Soulseek downloads no longer leave empty artist and album folders behind. Folders are removed once their files are imported, and once an hour any empty folder over an hour old in the slskd downloads and incomplete folders is removed. Only empty folders are ever removed.
- Soulseek downloads that were cancelled are now removed from slskd's transfer list, the same way finished and failed ones already were.
- Deleting an artist, album, track or file from the Library with "delete files" now moves the files to the recycle bin (or deletes them if you turned on permanent delete) instead of erasing them, and removes every file of a track, not just the first. Files outside your music folder or inside a download folder are left alone.
- Removing a finished torrent from the Queue no longer deletes it and its files from the download client while it is still seeding. It disappears from the Queue but keeps seeding, and Seed cleanup still removes it (and, with "remove and delete", its download copy) once its own seed goal, including the indexer's seed rule, is met.
- Rename no longer skips a song as "the audio is …" when the only difference is a featured artist in the title, for example "Cinderella (feat. Ty Dolla $ign)" on a deluxe edition and "Cinderella" on the original album.
- Refreshing an artist no longer adds a second copy of a song you own when MusicBrainz numbers it differently (for example "Butterflies" as track 3 instead of 11). Albums that already have these extra copies are cleaned up on their next refresh.
- Recycle bin copies keep their file type when a name is already taken ("Song.1.flac", not "Song.flac.1"), and importing an older "Song.flac.1" file from the bin gives it a normal ".flac" name.
- A playlist song downloaded as a remaster now goes onto the matching song you already have in the library, even when the remaster is a few seconds shorter or longer. Before, it waited in the queue for a manual import.
- Soulseek downloads from a user's top shared folder are found and imported. Before, they failed with "No audio files found".
- A downloaded file no longer replaces a different song on the same album just because it has the same track number. For example, an instrumental no longer overwrites the vocal version, and "Grand" no longer overwrites "Butterflies". An existing file is only replaced by a better-quality copy of the same song.
- Songs from a playlist that you already own under a slightly different title (for example "Heart It Races - Cover Version") are no longer downloaded again every few hours.
- Download history shows why a download was thrown away (for example "Already in library — duplicate discarded") instead of just "Imported".
- A download that turns out to be a different song you already own is now blocklisted when it is cleared, so the same file isn't downloaded again. Titles marked "(Album Version)" count as the plain song.
- A song you already own under a related artist name (for example "Elvis Costello" when the request says "Elvis Costello & The Attractions") counts as owned everywhere: it isn't requested or downloaded again, a fresh copy is discarded instead of waiting for manual import, and the request is marked available.
- The Library fast-scroll rail no longer shows percentages for a moment before switching to letters; it appears once the letters are ready.
- A long playlist name on a request card is shortened with "…" (tap or hover to see it all) instead of pushing the status badge off the card.
- Add Artist finds artists again. Searching in the Library's Add Artist tool always came back empty.
- Retrying a held download no longer searches the whole download folder when the file is already gone (which could stall all downloads for minutes and blocklist a good release), and only one of two downloads of the same file is retried.
- A downloaded song that doesn't fit the album it was meant for is now imported onto the same song elsewhere in your library when there's exactly one match with the same title and length, including under a related artist name ("Elvis Costello & The Attractions" and "Elvis Costello"). Downloads already waiting for manual import get one automatic retry.
- Clearing duplicate downloads now checks the song you asked for. A wrong-song file that happens to be another song you own is discarded, but the song you wanted stays monitored and requested. A download whose file has disappeared is marked failed so it is searched again.
- Playlist and list syncs no longer request a song again while its earlier request is still in progress, so the same song is no longer downloaded twice. They also skip songs you already own on another release.
- Downloads of a song you already own are cleared on their own, as Lidarr or Sonarr would: the extra file is deleted, the transfer is removed from slskd, and the empty copy of the song is unmonitored so it leaves Missing. Downloads already stuck in the queue for this reason are cleared too. Files from torrents that are still seeding are never deleted.
- Soulseek downloads for a song must be that song. A search for "Time" no longer grabs "All of the Time", and a file from an album named like the song (Logic's "Under Pressure" album giving "Bounce") is no longer taken.
- Songs you already own on another release ("Play in the Sunshine" when a playlist asks for "Play In The Sunshine - 2020 Remaster") count as owned, so TrackSeerr no longer searches for and downloads them again.
- When a download replaces a track whose old file has a very long name, the old file now goes to the recycle bin under a shortened name instead of being left behind in your library.
- TrackSeerr no longer asks your media server to rescan its whole library after every import. Like Sonarr, Radarr and Lidarr, it now asks Plex or Jellyfin to rescan only the album folders that changed, about a minute after imports, renames and retags. When it can't match a folder to the server's path, it falls back to one full music rescan at most every 10 minutes (set `MEDIA_SERVER_REFRESH_MINUTES`; `0` turns rescans off). Jellyfin full rescans now cover only music libraries. This stops large memory spikes in Plex and Jellyfin during big download batches.
- Very long track or album titles no longer make file and folder names too long to save or move. Names are shortened to 200 bytes, extension included, so imports, renames and the Unraid mover stop failing on them. Run the rename preview once to shorten files already in your library.
- Adding a playlist that fails (bad link, unreadable playlist) now shows an error message instead of doing nothing.
- Installs still set to the old BrainzMash address (api.brainzmash.org) move to api.brainzmash.cc automatically, and entering the old address saves the new one.
- Retag and import wrote the album artist into every track's ARTIST tag, so compilation tracks were tagged "Various Artists" and featured credits were lost. ARTIST now holds the track's credited artist and ALBUMARTIST the album artist; run a retag to repair files already tagged.
- History and Missing (sorted by date added) showed no fast-scroll rail when all their dates fell in the same month.
- The "Add / monitor" button on a Discover artist page now switches to "Open in Library" as soon as the artist is added, instead of staying until the next day.
- Albums no longer show a year of 1 (Lidarr's placeholder for "no date"); existing placeholder dates are cleared on upgrade.
- Downloads that don't match a catalog album now land in the artist's existing folder (matched by MusicBrainz ID or name) instead of a second, differently named folder.
- Editing an administrator no longer shows permission toggles that look editable but don't save; they show as held and locked.
- The Wanted sweep, RSS sync and manual Wanted searches no longer run when no indexer has a matching download client (or no Soulseek client is set up); the Tasks page shows why they were skipped.
- Playlist "find in library" on Plex now finds tracks by artist name (and "artist title" searches), and returns results faster.
- Library scans no longer merge two tracks that share a title on the same album (such as repeated "[silence]" bonus tracks); each keeps its own file.
- Playlists with no users assigned are still matched against your library, so their missing tracks are recorded and can be requested; they just aren't pushed to Plex until you assign someone.
- Requesting a track that's already in your library is refused ("Already in your library"), and search results now show the In library badge for tracks deep in a large artist's catalog, on another edition, or on a compilation credited to the artist. Playlists, mixes and import lists skip such tracks instead of requesting them.
- The retag preview scrolls long file paths and tag values sideways instead of cutting them off.
- Album folders keep the album's original release year. An artist refresh no longer replaces it with a reissue or remaster date, and impossible years (such as 1884) are ignored, so new downloads no longer land in a second, wrongly dated album folder. Re-run the Lidarr import once to restore original years on albums that were already changed.
- The Lidarr import no longer merges different tracks that share a title (a dub on disc 2, dozens of "[silence]" tracks), which made renames propose wrong numbers and collisions. Re-run the Lidarr import once to repair an existing library; no wipe needed.
- Checkboxes in the rename and retag previews use the amber accent like the rest of the library instead of the browser's blue.
- Clean naming tokens ({Artist CleanName}, {Album CleanTitle}, ...) now produce exactly what Lidarr does: "&" becomes "and", "/" becomes a space (AC DC), accents are removed (Husker Du), and the punctuation Lidarr drops is dropped (Lightnin Luke). A leading "." is removed from folder and file names.
- Importing from Lidarr or refreshing an artist no longer merges a single into an album with the same title (e.g. "R.A.M.O.N.E.S." into "Ramones", the "Wild Ones" single into the album), which had renamed the album, changed its year and moved its tracks. Albums imported from Lidarr also keep their type (single, EP, live, compilation). Wipe and re-import an affected library.
- A library scan files tracks under the album matching their MusicBrainz release group tag before trying the album title, so a single is no longer filed onto an album with the same name.
- File names now treat characters that aren't allowed in them the way Lidarr does: "*" becomes "-" (D*Minds → D-Minds), "?" becomes "!", "\" becomes "+", and a colon without a space after it becomes "-" (45:33 → 45-33), so renaming a Lidarr library no longer moves these files.
- A library-wide rename preview no longer times out on large libraries: it checks only tracks that have files and no longer touches the disk to compare paths.
- The rename preview shows full paths (scroll sideways on narrow screens) and highlights the part that changes.
- Naming tokens {Artist CleanName}, {Album CleanTitle}, {Track CleanTitle} and {Track ArtistCleanName} now work like Lidarr's: they remove characters that aren't allowed in file names and keep a leading "The" (The Offspring stays The Offspring; AC/DC becomes ACDC). The CleanNameThe/CleanTitleThe variants clean the name and move the article to the end. Elsewhere a "/" becomes "+" as in Lidarr.
- A library-wide rename preview now goes artist by artist and album by album, so a capped preview shows whole albums instead of scattered tracks from across the library.
- Downloads that match a library track are filed under that track's artist, album and year, even when the file is tagged as part of a compilation (they no longer land in "Various Artists").
- Album folders no longer end in empty brackets like "Closer ()" when the release year is unknown.
- Library → Rename files now checks the whole library (not just the first 500 tracks), lists only files that need moving, and carries album artwork along so emptied folders are removed.
- The ⋯ menus (e.g. Library tools on mobile) no longer open behind the page content.
- Artist and album art imported from Lidarr no longer shows as broken images. Imports now keep each image's original web address, and existing Lidarr paths are cleared on upgrade; run the artist metadata refresh from Tasks to fill the art back in.
- The wanted sweep no longer re-searches the same alphabetical first 100 tracks every hour; it works through the whole list, least recently searched first.
- Soulseek no longer grabs the wrong song from a folder named after the album (e.g. a track called "AKUMA" from an "AKUMA" album folder); the file name itself must match the track title.
- Soulseek searches that are still collecting results are no longer cut off early, so fewer searches come back empty.
- Soulseek results now show their real quality (FLAC 16/24-bit, MP3 320/V0/V2, AAC, ALAC, OGG, Opus) instead of Unknown, so quality profiles rank and accept them properly.
- Soulseek downloads that a peer never starts ("Queued, Remotely") for 30 minutes, that stop moving for 15 minutes, or that vanish from slskd for 10 minutes are now cancelled and blocklisted, so the next search tries another peer (adjustable per slskd client in Settings, or with `SLSKD_QUEUE_TIMEOUT_MINUTES`, `SLSKD_STALL_MINUTES`, `SLSKD_MISSING_MINUTES`). Failed Soulseek transfers (errored, rejected, timed out) are no longer treated as finished downloads, and cancelling a Soulseek download works again.
- Soulseek searches now wait for peers to answer before reading results (they almost always came back empty), and each finished search is removed from slskd instead of piling up in its Searches list.
- Editing a download client or indexer no longer resets its priority or re-enables it.
- Editing a download client no longer drops settings the form does not show (such as a custom download folder or remote path mappings).
- Removing a Soulseek download from the queue with "blocklist" now actually blocklists that peer's file, so it is not grabbed again.
- slskd connection tests failed with HTTP 404 even with a valid API key; slskd now connects with its URL and API key only.
- qBittorrent 5 logins were reported as invalid credentials; a rejected login now also mentions the URL port, which must match qBittorrent's own WebUI port.
- Download client tests say when the client could not be reached at all, instead of blaming the credentials, and failed tests are written to the TrackSeerr log.
- Testing a saved download client used the masked password, so qBittorrent, Transmission, Deluge and NZBGet reported invalid credentials; SABnzbd's test now actually checks the API key, and qBittorrent says when it has banned the IP after failed logins.
- Users can delete playlists they added themselves.
- Copy buttons (API key, feed and webhook links, recovery codes) work over plain HTTP, and the revealed API key can be selected on phones.
- Lidarr import: tracks are only monitored when their album and artist are monitored in Lidarr, so unmonitored albums no longer show up as missing after switching.
- Missing-track counts skip unmonitored artists and match Lidarr's numbers, and artists with files on unmonitored albums no longer look complete when monitored tracks are missing.
- Artist refresh no longer adds duplicate tracks when MusicBrainz spells a title differently from an imported track.
- Tracks without a file on unmonitored albums show "Unmonitored" instead of "Missing".
- Importing from Lidarr now links the music files you already have, so owned tracks no longer show as missing.
- Importing from Lidarr keeps Lidarr's monitoring: only the albums you monitored there are monitored, the back catalog stays unmonitored, and re-running the import unmonitors albums Lidarr doesn't have.
- Adding a playlist that another user already added now adds it to your playlists instead of failing.
- Without Spotify API keys, playlists longer than 100 tracks are now read in full (up to 10,000 tracks); before, only the first 100 came through.
- Signing in to the Requests site with an admin account now says to use TrackSeerr Core instead of letting you in to a page where nothing loads.
- Keyless Spotify playlists match more songs: tracks with several artists match on the main artist, and titles Spotify censors with asterisks ("F**k You") still match the uncensored song in your library or Plex.
- Scheduled syncs pick up tracks added to or removed from public Spotify playlists when no Spotify API keys are set; before, the first fetched list was reused until restart.
- Admins can connect Last.fm from the Core admin interface; the connection no longer bounces to the public Requests site and fails with "Authentication required".
- The request quota badge in the header and menu drawer now reads "N left of M", so an unused quota no longer looks used up.
- The download queue table is readable on desktop: artist, album and title no longer break letter by letter.
- Plex sign-in now works through TrackSeerr Requests in the two-container setup; it gets your Plex server's identity from Core instead of failing with "No Plex machine identifier configured".
- Unraid two-container setup: the templates, install guide and `init-dmz` now list both networks in Extra Parameters (Unraid ignores the Network Type dropdown once a `--network` flag is there), so Requests can reach your tunnel/proxy and Core can reach Plex. The docs now explain which network Core should join: your app network when Cloudflare Tunnel runs on the host, or its own `trackseerr-core-lan` network when a reverse proxy or tunnel runs as a container. The internal network is created with `--internal`.
- Import from Lidarr is back: switching the library manager from Lidarr to TrackSeerr offers to copy your Lidarr library first, and the Library page shows live progress with a Stop button.
- Import from Lidarr now works on large libraries: it copies albums, tracks and files artist by artist, so your Wanted list carries over, and if Lidarr fails partway it stops without switching the library manager.
- Featured Charts and .m3u upload are back in Add Playlist.
- With Spotify API keys set, Spotify's own playlists (such as Today's Top Hits) now sync instead of coming back empty.
- Tapping a tab on a phone no longer lands on a different tab because the row jumped back while you were scrolling it.
- Artists with more than 100 releases now show their complete discography.
- Albums and artists whose MusicBrainz IDs were merged or changed are relinked automatically.
- The MusicBrainz mirror setting is now used everywhere; some background tasks ignored it.
- The artist page now shows how many of the artist's tracks are actually in your library (it read 0 for local libraries), and artist status lights show complete or missing tracks for local libraries.
