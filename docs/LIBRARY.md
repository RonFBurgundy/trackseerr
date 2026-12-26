# Library management

This page covers TrackSeerr's own library manager. If Lidarr manages your library, Lidarr does most of this instead. See [Downloading music](ACQUISITION.md#choose-a-library-manager).

- [The Library page](#the-library-page)
- [Scanning](#scanning)
- [Adding artists](#adding-artists)
- [Monitoring](#monitoring)
- [Excluding artists, albums and songs](#excluding-artists-albums-and-songs)
- [Wanted](#wanted)
- [Calendar](#calendar)
- [Importing files by hand](#importing-files-by-hand)
- [File naming](#file-naming)
- [Retagging files](#retagging-files)
- [Deleted and rejected files](#deleted-and-rejected-files)
- [History](#history)
- [Library health](#library-health)

## The Library page

**Library** is for admins. It has four tabs:

| Tab | Shows |
|---|---|
| Artists | Every artist, with album and track counts. Filter by tag or genre. |
| Albums | Every album, with cover art and how many tracks you have. |
| Tracks | Your whole library as a list you open up: artists, then their albums, then the songs. |
| Collections | Your own groups of albums, such as box sets or themes. |

Open an artist to see their whole discography, including releases you do not have. From there you can change monitoring, profiles, and tags, refresh the discography, or search for a release.

Select several artists to change their monitoring, profiles, or tags at once.

The search box does two things. It filters the tab you are on, and it shows a list of matching artists, albums and tracks from the whole library, so you can jump to a track while you are on Artists. If nothing matches, it suggests the closest name, for example Zach Bryan when you type "Zac Brian". In the Tracks list, click an artist or album name to open its page.

### The Tracks list

<p>
  <a href="screenshots/desktop-tracks.png"><img src="screenshots/desktop-tracks.png" width="520" alt="The Tracks list with an artist open"></a>
  <a href="screenshots/mobile-tracks.png"><img src="screenshots/mobile-tracks.png" width="150" alt="Tracks on a phone"></a>
</p>

Tracks shows your library the way iTunes did. Artists are listed A to Z. Open an artist to see their albums, oldest first, and open an album to see its songs in album order. Only one artist is open at a time, so the list stays short, but you can open as many of their albums as you like. While Select is on, or while you search, everything you open stays open.

- **Columns.** The Columns button picks which columns show, such as time, year, genre, format, bitrate, size and date added. It also turns artist photos and album covers on or off. Your choices are remembered in this browser.
- **Sorting.** Click a column title to sort. Each column sorts its own level: Artist sorts artists, Year sorts the albums inside each artist, and Time or Format sorts the songs inside each album.
- **Artist photo.** With artist photos on, an open artist's photo grows into a large picture with the name on it, and stays at the top while you scroll through their albums.
- **Search.** Typing in the search box opens every matching artist and album, so you see the matching songs right away. It shows the first 1,000 matching songs.
- **Select.** Turn on Select with the box at the left of the column titles, or from the ⋯ menu. Ticking an artist or album selects all of its songs.
- **Owned elsewhere.** A song you own on a different release shows an Elsewhere badge and a link to that album.

On a phone, opening an artist turns its row into a large photo with its albums below. As you scroll, the photo shrinks into a slim bar at the top. Sorting is in the ⋯ menu, and the Columns button picks which details show under each song.

### Albums not on MusicBrainz

**Not on MusicBrainz…** in the Library tools menu (and on an artist page) lists albums TrackSeerr could not link to a MusicBrainz release. Open one to link it by hand or to submit it to MusicBrainz with the details filled in. Closing the album takes you back to the same place in the list.

TrackSeerr links albums in two ways: by the artist's discography, and through the songs themselves when your files carry MusicBrainz recording IDs. The **MusicBrainz release match** task on the Tasks page runs both. It also tidies your artists first: it backs up the database, joins artists listed twice under different spellings ("Jay Z" and "JAY-Z"), fixes artists matched to the wrong MusicBrainz artist, and files combined names such as "2Pac; Dr. Dre" under the main artist. If you set an AcoustID API key, it also fingerprints songs that have no MusicBrainz recording ID and fills one in when the match is good: a recording on one of the album's editions, or a strong match with the same song title. It also folds one-song albums that playlist imports created ("Something - Remastered 2009") into the real album you already have ("Abbey Road"), when MusicBrainz shows the song belongs to it. If the real album already has its own copy of that song, both are left alone for you to decide. It never moves files. Run **Rename Files** afterwards if you want folders to follow.

### Artist genres and popularity

Artist genres come from MusicBrainz's official genre list, most-voted first, so an artist's first genre is the one most listeners agree on. Free-form tags (places, decades, jokes) are left out. When MusicBrainz has no genres for an artist, TrackSeerr keeps only tags that are real genres. Artist tags you add yourself are separate and never changed.

To clean up genres stored before this, open **Tasks > Rebuild artist genres** and press **Dry run**. **Results** shows how many artists would change, a few before and after examples, and any smart collection that uses a genre no artist would have afterwards. Then press **Run now**. It is safe to run twice. The weekly Self-Heal fills in genres for artists that have none.

Popularity is a score from 0 to 100 built from how many ListenBrainz listeners play an artist and how many languages of Wikipedia write about them. It fills in during Self-Heal, shows in the Tracks list, and drives the Popularity filter: Hidden gems (30 or less), Known (40 and up), Popular (60 and up) and Famous (80 and up).

### Library Self-Heal

The **Library Self-Heal** task on the Tasks page does this for you once a week. It runs the MusicBrainz release match (including the artist tidy-up and the AcoustID step), then applies the renames that **Rename Files** marks as safe. Before renaming, it also removes library records for song files that are gone from disk, so those songs show as missing again. It changes nothing if the music folder is missing or empty, or if more than 2% of files (at least 25) look missing at once, which usually means the drive is offline. Each removal shows in that song's history. It skips renames it would not pre-select for you: audio that AcoustID says is a different song, and names already taken by another file.

Self-Heal also fixes tags it is sure about. It writes a tag change by itself only when every change is safe and the song is confirmed:

- **Safe changes:** adding a missing tag (such as the original release date, a track number, or a MusicBrainz ID), the featured-artist style, genre and sort tags, and capital letters or apostrophes in titles.
- **Confirmed:** AcoustID has matched the audio to the song, or the file already carries the song's MusicBrainz recording ID.

When a file's track number, total tracks, year, or MusicBrainz IDs differ from the catalog, the file probably comes from a different edition of the album. Self-Heal leaves those files alone and lists the album in **Activity > Needs review** under **Files don't match the album's edition**. Open the album, use **Change edition** to pick the edition you own, and Self-Heal fixes the tags on its next run. Files with any other kind of change are left for you to retag yourself. Turn this off with **Let Self-Heal fix tags** in **Settings > Media Management > Root Folders & Naming**. Change how often it runs on the Tasks page, start it by hand, or pause it to stop automatic renames. After a restart it waits until the next run is due.

Compilations stay together under Various Artists only when you monitor the compilation album yourself or switch on **Keep compilations together** (Settings → Media Management). Otherwise, Library Self-Heal and new downloads file each song under its own artist's single or album, and songs MusicBrainz only knows from compilations stay on the compilation.

Switch on **Name compilations by series or label** (Settings → Media Management) to write a compilation's series, film or game (for soundtracks), or record label as its album artist tag instead of Various Artists, falling back to Various Artists if none is available. Each song keeps its own track artist, and folder paths do not change. Run **Retag** to apply the setting to existing files.

## Scanning

A scan reads every audio file in the music folder and adds it to the library. Run the first scan after you set the music folder. Click **Scan library** on the **Library** page.

- Files that have not changed since the last scan are skipped, so later scans are fast.
- Files are matched to artists, albums, and tracks by their tags.
- System trash folders such as `.Trash` and `@Recycle` are skipped.
- You can cancel a scan at any time.

## Adding artists

An artist joins the library when:

- a scan finds their files
- someone requests their music
- an import list adds them

TrackSeerr loads the artist's discography from MusicBrainz. Monitored tracks you do not have yet show up in **Wanted**.

On an artist's page, **Rest of discography** lists the releases you do not have. Select some and click **Add & monitor** to start looking for them. **Refresh discography** checks for new releases; they are monitored according to the artist's monitor option.

Each artist has a monitor option, a quality profile, a metadata profile, and tags. The metadata profile decides which release types count: albums, EPs, singles, and so on. Change these on the artist's page, or select several artists to change them at once.

## Monitoring

Monitored means TrackSeerr will search for it. You can monitor an artist, an album, or a single track. Changing an artist or album changes everything under it.

When you add an artist, you pick one of these options:

| Option | What it monitors |
|---|---|
| All albums | Every album and track. |
| Albums only | Studio albums only. |
| Singles & EPs only | Singles and EPs only. |
| Existing tracks | Only the tracks you already have files for. |
| Future releases only | Only releases dated after the artist was added. |
| None | Nothing. |

The defaults are set in **Settings > Media Management > Root Folders & Naming**. There are two: one for artists found by a library scan, and one for artists you add by hand. Both start at **Existing tracks**, so a first scan never starts a flood of downloads.

## Excluding artists, albums and songs

Unmonitoring stops TrackSeerr from searching for something today, but a playlist sync, an import list, a user request or a new-release check can bring it back. To stop something for good, exclude it.

An excluded artist, album or song is never:

- requested, by you, your users, playlists or import lists
- added or monitored by a discography refresh or a new-release check
- searched for or grabbed automatically, by the Wanted search, RSS sync or a delayed release

To exclude something, open its menu and choose **Exclude**:

- an artist: **Artist tools > Exclude artist…** on the artist page
- an album: the album's **⋯** menu
- a song: open the song's history from the album's track list, then **Exclude track…**
- a wanted item: its **⋯** menu on the Wanted page
- a playlist song TrackSeerr could not find: **Exclude song…** in the playlist's missing songs

You can add a reason. Excluding something also unmonitors it in your library. Excluding an artist also covers songs credited to them together with other artists, such as "A & B" or "A feat. B".

Excluded songs and albums are matched by their MusicBrainz ID when TrackSeerr knows it, and otherwise by artist and title, ignoring case, accents and a leading "The".

**Activity > Exclusions** lists everything you excluded. Remove an entry there to allow it again. Removing an exclusion does not monitor anything again; monitor the item yourself if you want it.

You can still search for and grab an excluded item by hand with **Manual search**. TrackSeerr shows a warning first.

## Wanted

**Wanted** lists what TrackSeerr is looking for.

| Tab | Shows |
|---|---|
| Missing | Monitored tracks with no file. |
| Cutoff Unmet | Tracks you have, but below the cutoff in their quality profile. TrackSeerr keeps looking for a better copy. |

You can search for any item by hand from here. TrackSeerr also searches on a schedule. See [How searching works](ACQUISITION.md#how-searching-works).

## Calendar

The **Calendar** page shows album releases across the month for monitored artists. On desktop, it displays a standard month grid. On mobile, it displays a chronological agenda list.

Each release displays a status chip:
- **Downloaded**: Every track file is present.
- **Partial**: Some track files are present, but not all.
- **Missing**: The album is released, but no track files are present.
- **Upcoming**: The release date is in the future.

Use the unmonitored toggle to show or hide releases from artists that are not monitored.

### Subscribing to the iCal feed

Click **Subscribe** on the Calendar page to get an RFC 5545 iCal feed URL. You can paste this feed URL into Apple Calendar, Google Calendar, Outlook, or Thunderbird to view your music releases alongside your personal schedule. The feed uses your TrackSeerr feed token or API key for secure read-only access.

## Importing files by hand

Use this for files TrackSeerr did not import on its own: a CD rip, a download from somewhere else, or files it could not match.

- From an album, click **Import files for this album**.
- Files that failed to match during a download wait in **Activity > Needs review**.

TrackSeerr reads the tags, suggests a match for each file, and shows how confident it is. Fix any wrong matches, then import. Files are tagged, renamed, and moved like any other import.

To import from a folder outside your download clients' folders, set **Extra import folder** in **Root Folders & Naming**.

## File naming

Set the naming in **Settings > Media Management > Root Folders & Naming**. There are three formats:

| Format | Example result |
|---|---|
| Artist Folder Format | `Beatles` |
| Standard Track Format | `The White Album (1968)/01 - Back in the U.S.S.R..flac` |
| Multi Disc Track Format | `The White Album (1968)/Disc 02/01 - Revolution 1.flac` |

The track formats include the album folder. Use `/` to make folders. The file extension is added for you. An optional **Compilation File Name** overrides the file name for various-artists releases.

The page shows a live preview. Click **Naming Tokens** for the full list of tokens.

Syntax:

| You type | You get |
|---|---|
| `{Album Title}` | The value, or nothing if it is unknown. |
| `{ (Release Year)}` | ` (1968)`. The text around the token is dropped if the token is empty. |
| `{ - [{Album Type}]}` | ` - [EP]`. Same rule, with the brackets kept. |
| `{track:00}` | Track number with two digits: `01`. |

Presets:

| Preset | Layout |
|---|---|
| Trackseerr | Artist names as written, `Album - [Type] (Year)` folders, `Disc NN` subfolders. The default. |
| TRaSH Guides | Artist and album repeated in every file name, as the Lidarr community recommends. |
| Plex | Plex's layout: `Artist/Album/NN - Title`. Multi-disc albums stay in one folder with `101`, `201` numbering. |
| Lidarr Default | Lidarr's out-of-the-box naming; zero renames for a library Lidarr built with its defaults. |
| Clean Minimal | Drops a leading The, A, or An from names. |
| Audiophile / Detailed | Adds codec, bit depth, and sample rate to every file name. |

**Featured artists** decides where "feat." credits go in file names:

| Choice | File name |
|---|---|
| Leave the title as MusicBrainz has it | `Song`. MusicBrainz keeps featured artists in the artist credit, not the title, so this usually leaves them out. |
| Add to the title | `Song (feat. B)` |
| Add to the artist | Artist `A feat. B`, title `Song` |
| Leave out | `Song` |

New imports use the current format. To rename files already in the library, click **Rename files** on the **Library** page, an artist page, or an album. TrackSeerr shows each current path next to its new path. Pick the files to rename and apply.

Renames that only tidy a name are ticked for you, such as removing a copy number like " (1)" or stray spaces. If AcoustID has checked a file, the result shows next to it. **Audio is a different track** means the file is linked to the wrong song: fix the link before renaming it. **Same song, other edition** means AcoustID found the same song under another edition, such as a remaster or single version; the link is fine.

## Retagging files

Admins can write catalog metadata to existing audio files. Click **Retag files** on the **Library** page, an artist page, or an album.

TrackSeerr compares tags on each file with catalog metadata. The preview lists each differing field with its current value and proposed value. Files that already match are omitted.

Select the files you want to update and apply the changes. You can also embed album artwork.

TrackSeerr protects seeding torrents. If a library file shares data with a seeding torrent through a hardlink, TrackSeerr checks your media management settings:

- With **Copy and tag**, TrackSeerr makes a private copy of the file before writing tags. The original seeding file remains untouched.
- With **Keep hardlink**, TrackSeerr skips tagging the file so the torrent stays intact.

### What goes in the tags

These settings are in **Settings > Media Management > Root Folders & Naming**, under **Audio Tagging**. They apply to new imports, files you import by hand, and Retag. To update files you already have, run **Retag files** after changing them.

| Setting | What it does |
|---|---|
| Year tag | **First release year** (default) puts the album's original release date in the year tag. **Year of the edition you have** uses the date of the edition you own instead, such as a 2011 remaster. The original release date is always saved as well (the ORIGINALDATE tag), so players that read it can show both. If MusicBrainz can't be reached, the year tag is left as it is. Files you import by hand always get the first release year; run Retag afterwards to switch them to the edition year. |
| Featured artists in tags | **Same as file names** (default) follows the Featured artists naming setting. **Add to the artist** writes `A feat. B` as the artist. **Add to the title** writes artist `A` and title `Song (feat. B)`, which keeps one clean artist per song on iPods and car stereos. **Main artist only** leaves featured artists out. |
| Genre tag | **Don't write a genre** (default) leaves whatever genre a file already has. **Main genre** or **Up to three genres** writes the artist's genres from MusicBrainz. Only names on MusicBrainz's official genre list are used, so free-form tags such as a city or a country are skipped. Songs on compilations get their own artist's genres. |
| Write sort tags | Writes sort tags so The Smiths sorts under S. Only names starting with The, A, or An get one. Sort tags you set yourself in other names are left alone. |
| MP3 tag version | Advanced. **ID3v2.4** (default) or **ID3v2.3**. Pick v2.3 if an older iPod, car stereo, or Windows shows blank or garbled MP3 tags. ID3v2.3 can only hold the year of the original release, not the full date. It only affects MP3 files. |

For an older iPod or car stereo, a good setup is **Add to the title**, **First release year**, **Write sort tags** on, and **ID3v2.3**.

The Retag preview shows each change, including a switch of MP3 tag version. With **Year of the edition you have**, the preview looks up each album's edition on MusicBrainz, so a large preview takes longer the first time.

## Deleted and rejected files

TrackSeerr does not delete files right away.

| Folder | What goes there | Setting |
|---|---|---|
| Recycle bin | Files you delete and files replaced by an upgrade. Emptied after a set number of days. | **Recycle bin folder**, **Delete recycled files after (days)**, **Delete replaced files permanently** |
| Quarantine | Downloaded files that failed the safety checks, for example a file that is not really audio. | **Quarantine folder** |

All of these are in **Root Folders & Naming**. Files stay in these folders until you deal with them or the recycle bin empties.

To delete some or all of an album's files and keep the album, open the album (or its **⋯** menu on the artist page) and choose **Delete files…**. Untick any songs you want to keep, then press **Delete**. The files go to the recycle bin, and files a download client is still seeding are kept. If the album is monitored, the deleted songs go back to **Wanted**. Tick **Also unmonitor these songs** if you don't want them downloaded again.

## History

Every artist, album, and track has a history: when it was grabbed, imported, upgraded, renamed, or deleted, and why. Open it with the history button on the item's page.

## Library health

The library health check compares your files with what your media server sees, and lists files the server skipped. See [Media servers: library health](MEDIA_SERVERS.md#library-health).
