# Downloading music

TrackSeerr can find and download music on its own, or pass the work to Lidarr. This guide covers both.

- [Choose a library manager](#choose-a-library-manager)
- [Before you start](#before-you-start)
- [Download clients](#download-clients)
- [Indexers](#indexers)
- [Sync indexers from Prowlarr](#sync-indexers-from-prowlarr)
- [Songs inside packs and pools](#songs-inside-packs-and-pools)
- [Quality and profiles](#quality-and-profiles)
- [How searching works](#how-searching-works)
- [How importing works](#how-importing-works)
- [Seeding](#seeding)
- [The Activity page](#the-activity-page)
- [Use Lidarr](#use-lidarr)
- [Move from Lidarr to TrackSeerr](#move-from-lidarr-to-trackseerr)

## Choose a library manager

Open **Settings > General > Library manager** and pick one:

| Manager | Who does the work |
|---|---|
| TrackSeerr (default) | TrackSeerr searches indexers, sends releases to your download clients, and imports the files. |
| Lidarr | TrackSeerr sends requests to Lidarr. Lidarr downloads and imports. |

Only one manager runs at a time. Two managers working on one music folder would grab the same releases twice and rename each other's files.

When you switch, the settings of the other side are kept, so switching back loses nothing. TrackSeerr refuses to switch while downloads are in progress.

TrackSeerr's own manager can do everything below. It also works at the track level: you can request and monitor a single song, not just a whole album.

## Before you start

- Mount your music and downloads under one `/data` folder. See [Install guide: folders](INSTALL.md#folders).
- Set the music folder in **Settings > Media Management > Root Folders & Naming**, for example `/data/media/music`.
- Your download clients must save to a path TrackSeerr can see under the same name.

## Download clients

Add clients in **Settings > Media Management > Clients**.

| Client | Network | What you need |
|---|---|---|
| qBittorrent | BitTorrent | Web UI address, username, password |
| Transmission | BitTorrent | RPC address, RPC path, username (optional), password (optional) |
| Deluge | BitTorrent | Web UI address, password |
| rTorrent / ruTorrent | BitTorrent | XML-RPC address, RPC path, username (optional), password (optional) |
| SABnzbd | Usenet | Address, API key |
| NZBGet | Usenet | Address, username, password |
| slskd | Soulseek | Address, API key |

Use the client's LAN IP or container name in the address, never `localhost`. Click test before you save.

TrackSeerr asks each client where it saves files. If TrackSeerr cannot see that folder, **Root Folders & Naming** shows a warning under **Download folders**.

### Client setup notes

- **Transmission:** Enable RPC in Transmission preferences. The default RPC path is `/transmission/rpc`. Basic authentication is optional. TrackSeerr passes its category as torrent labels.
- **Deluge:** Enable the Deluge Web UI. TrackSeerr connects with the Web UI password and attaches to the Deluge daemon. Enable the Label plugin in Deluge preferences if you want category labels.
- **rTorrent / ruTorrent:** TrackSeerr connects to rTorrent's RPC address. On most seedboxes this is `https://your-server/RPC2`, behind the same username and password as ruTorrent. Enter the server address, keep the RPC path as `/RPC2` unless your provider gives another one, and add the username and password if it asks for them. The label appears in ruTorrent's Label column. TrackSeerr downloads the .torrent file itself and sends it to rTorrent, so rTorrent does not need to reach your indexers. rTorrent can't delete files through this connection, so removing a torrent from TrackSeerr leaves its files on the server, and seed limits are not sent to it (TrackSeerr's own seeding rules still apply).
- **Remote seedbox:** see [Torrent client on another machine](#torrent-client-on-another-machine).
- **NZBGet:** Enter the NZBGet web address and your ControlUsername and ControlPassword. Category defaults to `music`. NZBGet leaves files on disk (TrackSeerr's import step moves them).
- **qBittorrent:** Enable the Web UI. Enter the address, username, and password. Category defaults to `trackseerr`.
- **SABnzbd:** Enter the address and API key from SABnzbd General settings.
- **slskd:** slskd is good for single tracks, rare releases, and B-sides. It does not use indexers.

### Torrent client on another machine

Use this when your torrent client runs somewhere TrackSeerr can't see its files directly, for example a rented seedbox or a VPS. It works with any torrent client; rTorrent / ruTorrent is the usual one on seedboxes.

TrackSeerr does not copy files from the seedbox. Something else has to bring finished downloads home, for example Syncthing, rclone or a network mount. TrackSeerr then imports the copies.

1. **Bring finished files home.** Set up your sync tool so finished downloads land in a folder on the machine that runs TrackSeerr. Keep the folder layout the same as on the seedbox, including the label or category folder (for example `trackseerr/<release>`).
2. **Let TrackSeerr see that folder.** If TrackSeerr runs in Docker, mount the folder into the container, for example `/mnt/seedbox` on the host as `/downloads/completed` in the container.
3. **Add the client.** Settings → Media Management → Clients. Use an address TrackSeerr can reach: the seedbox's own address, or a local address if you reach the client through a VPN or SSH tunnel. If the tunnel already protects the connection, the username and password can stay blank.
4. **Add a remote path mapping** on that client. Client path is the folder on the seedbox where finished downloads end up. TrackSeerr path is where the copies appear for TrackSeerr. Example: client path `/downloads/seed`, TrackSeerr path `/downloads/completed`.

What to expect:

- **Clients that move finished downloads.** Some clients move a torrent when it finishes, for example ruTorrent's AutoMove from `/downloads/incomplete` to `/downloads/seed/<label>`. TrackSeerr asks the client where each torrent is now, so it follows the move. Map the folder downloads are moved to, not the one they start in.
- **Waiting for the copy.** When a download is finished on the seedbox but the copy hasn't arrived yet, the download shows "Waiting for files to appear" and TrackSeerr tries again on its next check. It doesn't fail the download.
- **Download folders warning.** Root Folders & Naming → Download folders shows each client folder next to the folder TrackSeerr uses, and warns when TrackSeerr can't see one. A warning for the client's unfinished-downloads folder (for example `/downloads/incomplete`) is expected, because that folder is never copied home.
- **Files on the seedbox stay put.** TrackSeerr imports from the copy at home and never deletes files on the seedbox. If seed cleanup is on, it can remove a torrent from the client once its seeding goals are met; the torrent then stops seeding, but its files are left in place.

## Indexers

Add indexers in **Settings > Media Management > Indexers**. TrackSeerr supports Torznab (torrents) and Newznab (Usenet). Prowlarr, Jackett, and NZBHydra2 all provide these.

Adding by hand is only for indexers you don't manage in Prowlarr. Paste the indexer's Torznab or Newznab address without the trailing `/api`. If you use Prowlarr, don't add indexers here: set TrackSeerr up as a Lidarr app in Prowlarr and it sends them for you. See [Sync indexers from Prowlarr](#sync-indexers-from-prowlarr).

Torrent indexers have seeding rules. Leave a field empty to use the global value.

| Field | Meaning |
|---|---|
| Seed ratio | Seed until this upload ratio. |
| Seed time (minutes) | Seed for at least this long. |
| Discography seed time (minutes) | Seed time for grabs that contain more than one album. Many trackers set this separately. |
| Minimum seeders | Skip releases with fewer seeders. |

A torrent has met its goal when it reaches either the ratio or the seed time. The rules are also sent to qBittorrent, so they hold even while TrackSeerr is stopped. Changing a rule later does not affect torrents already seeding.

## Sync indexers from Prowlarr

You can sync indexers from Prowlarr automatically. TrackSeerr provides a Lidarr-compatible API for this sync.

1. In Prowlarr, open **Settings > Apps** and click **Add**.
2. Choose **Lidarr**.
3. Set **Prowlarr Server** to the address TrackSeerr uses to reach Prowlarr, such as `http://prowlarr:9696`.
4. Set **Lidarr Server** to your TrackSeerr core address: `http://trackseerr:5250` for the single container, or `http://trackseerr-core:5251` for the two-container setup. You must use the core. The public Requests container does not allow indexer sync.
5. Set **API Key** to your TrackSeerr API key. You can find it in **Settings > General > Security**.
6. Leave **Sync Level** on **Full Sync**. Prowlarr only sends indexers that have music categories (3000 and up).
7. Test the connection and save, then click **Sync App Indexers** on the Apps page.

Prowlarr will now add, update, and remove indexers in TrackSeerr. Any seed rules set on indexers in Prowlarr land as per-indexer seed rules in TrackSeerr.

## Songs inside packs and pools

Some torrent sites carry most singles inside large packs: DJ pools, chart packs, "VA" collections. The pack's name never mentions the song, so a normal search can't find it. TrackSeerr can look inside these packs for you.

Turn it on per indexer: open the indexer in **Settings > Media Management > Indexers** and set **Index packs**:

- **Off**: the default.
- **Packs only**: recommended. TrackSeerr looks inside releases whose name looks like a pack, pool, chart, compilation or "VA" release.
- **Every torrent**: looks inside every torrent from that indexer. Use this only for an indexer that is mostly packs.

How it works:

1. When TrackSeerr checks the indexer's newest releases (every 15 minutes) it notes the packs. The **Pack Index** task (Settings > System > Tasks) then downloads each pack's small .torrent file and reads its list of songs. Once a day it also looks back through older releases. Only the .torrent file is downloaded, never the music.
2. Searches, automatic and manual, also look in this list. A song found inside a pack shows **In pack** in Manual search, with the pack's name.
3. When TrackSeerr grabs a song from a pack, your torrent client downloads only that song, not the whole pack. Your indexer's seeding rules still apply to what was downloaded.

Every supported torrent client (qBittorrent, rTorrent, Transmission and Deluge) can download part of a torrent. Packs whose torrent link is only a magnet link can't be read in advance and are skipped. TrackSeerr keeps the list for 90 days.

## Quality and profiles

These work like they do in Lidarr. You can import custom formats from Lidarr or TRaSH Guides JSON.

| Setting | Where | What it does |
|---|---|---|
| Quality definitions | **Media Management > Quality** | Allowed bitrate range for each quality, for example FLAC 16bit or MP3 320. Releases outside the range are rejected. |
| Quality profiles | **Media Management > Profiles** | Which qualities you accept, in order of preference, and the cutoff. Below the cutoff, TrackSeerr keeps looking for a better release. |
| Metadata profiles | **Media Management > Profiles** | Which release types to monitor for an artist: albums, EPs, singles, live, compilations. |
| Delay profiles | **Media Management > Profiles** | Wait a set time before grabbing, so a better release has time to show up. You can prefer Usenet, torrents, or Soulseek. |
| Release profiles | **Media Management > Profiles** | Words a release title must contain or must not contain. Wrap a term in `/slashes/` to use a regular expression. |
| Custom formats | **Media Management > Custom Formats** | Score releases by title, group, size, and other rules. For example, prefer certain groups or avoid vinyl rips. |
| Tags | **Media Management > Profiles** | Link profiles, indexers, and artists to each other. |

How a release is chosen:

1. Releases that break a rule are rejected: wrong quality, wrong size, a blocked word, too few seeders, or a custom format score below the profile minimum.
2. Of the rest, the highest quality in your profile wins.
3. Within the same quality, the higher custom format score wins.

Use the **Release tester** in **Profiles** to paste a release title and see how it scores.

### After you change a profile

Files you already have keep the quality status they had when they were added. A green quality badge means the file meets its profile's cutoff. Orange means it is below the cutoff and an upgrade is wanted. After you change a profile's cutoff or allowed qualities, or after a Lidarr import, run **Recheck Quality Cutoff** on the **Tasks** page. It checks every file against its profile again and only changes the ones that are wrong. Files that turn orange are picked up by the upgrade search, a hundred at a time, so turn off upgrades on the profile first if you don't want that yet.

## How searching works

TrackSeerr searches in three ways:

- **On request.** When a request is approved, TrackSeerr searches at once.
- **RSS.** Every 15 minutes it reads the newest releases from each indexer and grabs anything you want.
- **Backlog.** Every 60 minutes it searches for monitored music that is still missing or below the cutoff.

**Whole albums first.** When every monitored song on an album is missing, TrackSeerr searches for the album as one release first, so all the songs come from one download, and one Soulseek user, instead of many. **Search selected** and **Search all** on **Wanted** do the same for any album whose missing songs are all included. If no whole album turns up there, they search the songs one by one straight away, because you asked. If no whole album turns up after two tries, or after three days, it also searches the album song by song (alongside the whole-album search until that backs off) so the album still gets filled. Albums you already have some songs of are searched song by song, so nothing you own is downloaded again.

**One song from an album torrent.** When a song request's best result is a whole-album torrent, TrackSeerr reads the album's file list from the .torrent and has your torrent client (qBittorrent, rTorrent, Transmission or Deluge) download only that song. If it can't tell which file is the song, the whole album downloads, only the requested song is imported, and the request says so. The other files stay where the client put them, so the torrent can keep seeding.

**Choosing the release yourself (admins).** TrackSeerr picks the best release on its own. To see the alternatives and pick one, open **Manual search** from a request on the Requests page, from **Wanted**, or from an album. It lists every result with its source (Usenet, torrent or Soulseek), indexer, size and seeders, and why any were rejected. Soulseek results show the user's upload speed and either **Free slot** or how many files wait in their queue. Sort by **Speed** to see the best sources first. Grabbing from a request links the download to it. People you invite only see the simple request button.

A release you pick by hand replaces the files you already have, even at the same quality, for example one FLAC for another. So does **Reject current release** in an album's or song's history. On a song, it blocklists the release that song came from and fetches another copy of the song. On an album, it blocklists every release the album's files came from and looks for the whole album as one release; if none turns up, it fetches the songs one by one. Your old files stay until the new ones import, then go to the recycle bin. Automatic searches still only replace a file with a better one.

You can change the intervals with [environment variables](CONFIGURATION.md#background-jobs) and run each job by hand in **Settings > System > Tasks**.

A release that fails (corrupt, password protected, no audio, stalled) is added to the blocklist and is not grabbed again. Manage the blocklist in **Activity > Blocklist**.

Soulseek works differently, because a failed transfer usually means the other user was busy or offline, not that the file is bad. TrackSeerr never blocks a Soulseek user or file for that. It cancels the transfer, tries the next source straight away, and puts that copy in a timeout that grows each time it fails: 1 hour, 6 hours, 1 day, then 1 week. When a user is offline or does not answer, all of that user's files get the same timeout. A successful download from a user clears that user's own timeout and the timeout on the file that worked. Their other files keep any timeout they already have. Users who almost never deliver (fewer than 1 in 10 downloads over a month, after at least 10 tries) are tried last rather than blocked.

If only one user has a song, TrackSeerr remembers that user and file and waits up to 6 hours in their upload queue. It keeps trying them on the same timeouts, even when they are offline and no longer show up in searches. If slskd can report whether a user is online, TrackSeerr tries again soon after they come back. Normal searches keep running, and any other source that turns up is used instead.

Some users ask for a chat reply before they share. TrackSeerr never answers for you. If another source exists, it uses that one and doesn't bother you. If nothing else turns up within 30 minutes, or that user is the only source, the message appears in **Activity > Needs review** for you to answer, and it clears itself once the song arrives.

You can change the timings with environment variables: `SLSKD_LADDER_MINUTES` (60,360,1440,10080), `SLSKD_STRIKE_WINDOW_DAYS` (30) and `SLSKD_RARE_QUEUE_MINUTES` (360), or per Soulseek client with `ladder_minutes` and `rare_queue_minutes` in its extra settings.

Blocks made by older versions also stopped other users' copies. Run **Unblock Other Soulseek Users** on the Tasks page once to turn them into short timeouts.

## How importing works

When a download finishes, TrackSeerr:

1. Unpacks archives, if any.
2. Checks every file. Files that are not real audio, or that do not match their extension, go to the quarantine folder. Archives with too many files, files that are too large, or unsafe paths are refused.
3. Reads the tags and matches the files to the album and tracks.
4. If the match is weak and you set an AcoustID key, it identifies the files by their audio fingerprint.
5. Writes tags and cover art, if turned on.
6. Renames the files with your naming template and moves them into the music folder.
7. Asks the media server to rescan and adds the tracks to any playlists waiting for them.

Files TrackSeerr cannot match with confidence wait in **Activity > Needs review**. You can import them by hand there.

The import settings are in **Settings > Media Management > Root Folders & Naming**:

| Setting | Options |
|---|---|
| Import mode (torrents) | **Move** (default), **Hardlink**, or **Copy**. Use Hardlink to keep seeding without using extra space. Usenet and Soulseek downloads are always moved. |
| Tagging hardlinked torrent files | **Write tags** makes a temporary copy while the torrent seeds. **Keep hardlink** leaves the tags as they came. Writing tags to a hardlink would change the file the torrent is seeding. |
| Write Tags, Embed Artwork, Normalize Audio Tags | Turn tag writing on or off. |
| Year tag, Featured artists in tags, Genre tag, Write sort tags, MP3 tag version | What goes in the tags. See [What goes in the tags](LIBRARY.md#what-goes-in-the-tags). |

**Move** breaks seeding. If a torrent indexer has seeding rules, TrackSeerr warns you when Move is selected.

Fingerprint matching is set up in **Settings > Media Management > Metadata Sources**: add an AcoustID API key (free at [acoustid.org](https://acoustid.org/new-application)) to turn it on.

## Seeding

**When seeding is done** in **Root Folders & Naming** decides what happens once a torrent meets its seed goal:

| Option | Effect |
|---|---|
| Keep seeding | Leave the torrent alone. |
| Remove torrent (keep files) | Remove it from qBittorrent. Files on disk stay. |
| Remove torrent and its files | Remove it and delete its download files. |

**Remove torrent and its files** only deletes files when it is safe: the import used Hardlink or Copy, every imported file is in the library, nothing is waiting for review, and the download is inside the client's download folder. Otherwise it only removes the torrent and logs why.

A daily task also finds torrents in TrackSeerr's category that it no longer tracks, for example after a restart, and applies the same rule. Results show in **Activity > Needs review**.

## The Activity page

| Tab | Shows |
|---|---|
| Queue | Downloads in progress and torrents seeding. |
| History | Every grab, import, upgrade, and failure. |
| Blocklist | Releases that will not be grabbed again. |
| Needs review | Imports that need a decision, library health results, and cleanup problems. |
| Issues | Problems reported by users. |

## Use Lidarr

1. In Lidarr, copy the API key from **Settings > General > Security**.
2. In TrackSeerr, open **Settings > Lidarr** and enter the Lidarr address and API key. Test and save.
3. Pick a root folder.
4. In **Settings > General > Library manager**, choose Lidarr.

How TrackSeerr uses Lidarr:

- For each request, TrackSeerr adds the artist to Lidarr without monitoring the whole discography, then monitors only the album it needs.
- With **Search on Add**, Lidarr searches as soon as the album is added.
- With **Prefer singles for song requests**, a request for one song looks for the single before the full album.
- Missing playlist tracks are sent to Lidarr in small batches, a few seconds apart, so Lidarr and MusicBrainz are not flooded. Turn on **Auto Trickle** to do this on a schedule. Set the batch size and delay on the same page.

Lidarr handles downloading, importing, and renaming. TrackSeerr still handles discovery, requests, users, and playlists.

To update playlists as soon as Lidarr imports something, add a webhook in Lidarr under **Settings > Connect**. Use `http://<trackseerr>:5250/api/sync/webhook` with method POST, on download and on upgrade. If `FEED_TOKEN` is set, add `?token=<FEED_TOKEN>` to the URL.

## Move from Lidarr to TrackSeerr

TrackSeerr can copy your Lidarr library: artists, albums, tracks, files, monitoring, and MusicBrainz IDs. Your files are not moved.

1. Connect Lidarr in **Settings > Lidarr** as above.
2. In **Settings**, switch the library manager to TrackSeerr, then click **Import from Lidarr and switch**. **Switch without importing** skips the copy.
3. Wait for the import to finish. Progress shows on the **Library** page, where **Stop** cancels it.

When it finishes, TrackSeerr becomes the library manager. You can then stop Lidarr. Do not let both manage the same folder.
