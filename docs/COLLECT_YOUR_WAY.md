# Buy it, rip it, or download it

TrackSeerr can download music, but it doesn't have to be the only way music gets into your library. You can buy albums from the artist and rip your own CDs. TrackSeerr imports those files the same way it imports downloads: matched to MusicBrainz, tagged, renamed, and filed. Requests and playlists count them like any other file.

Where you can, buy from the artist. Bandcamp sends most of each sale to the artist or label, and many stores sell lossless files.

## Listen & buy

Open an album and use the pink **Listen & buy** key next to **View on MusicBrainz**. Pink always means the link leaves TrackSeerr. Album previews on Discover have the same key. It lists the stores MusicBrainz knows for that album. Stores that sell direct from the artist or sell lossless files (Bandcamp, Qobuz, HDtracks, 7digital, Beatport, Juno Download, Boomkat) come first. Apple Music and Amazon come last. A headphones icon marks stores that play previews. For any main store MusicBrainz has no link for (Bandcamp, Qobuz, Apple Music, Beatport, 7digital, Juno Download, Amazon Music), the list adds a **Search** link that opens that store's search for the album.

An artist page's tools menu (**⋯**) has the artist's own store links, such as their Bandcamp page.

These are plain links. TrackSeerr doesn't sign in to any store, doesn't read store pages, and doesn't add tracking or affiliate codes.

If a link is missing, add it to the album or artist on MusicBrainz. Everyone who uses MusicBrainz gets it then, not only you.

## Getting it myself

If you plan to buy or rip an album, turn on **Getting it myself** in the album's **⋯** menu (on the artist page or in the album window). While it's on:

- TrackSeerr doesn't search for the album or download it automatically. This covers the wanted search, requests, RSS, playlists, and grabs that are waiting out a delay.
- The album stays on **Wanted > Missing** with a **Getting it myself** badge, so you don't lose track of it.
- You can still pick a release by hand with **Manual search** if you change your mind.

Turning it on also monitors the album. The album and its missing songs get a steady **violet** status light, and the library legend lists it. Use the eye filter (**Getting it myself**) on the Artists, Albums and Tracks tabs or on an artist page to see everything you've promised yourself to buy or rip.

It turns itself off once every monitored song on the album has a file. You can also turn it off yourself, and unmonitoring the album turns it off too.

On **Discover**, albums you're getting yourself show a violet **GETTING IT** strip. Admins can switch it on from an album preview even if the album isn't in the library yet: TrackSeerr adds it without searching for it.

## At home: CDs, vinyl and tapes

Open an album's **⋯** menu and choose **At home…**. Tick the copies you own (CD, Vinyl, Cassette, Other) and pick what to do about a digital copy:

- **I'll rip it**: the album becomes **Getting it myself** (violet light, no downloads) until your rip arrives through the inbox.
- **Download one too**: the album is monitored as usual and TrackSeerr downloads it.
- **No digital copy**: the album is unmonitored. It just shows that you own it.

Album cards show a small chip such as **CD · VINYL**. To mark many albums at once, use **Select albums** and **Add CD** (or another format) in the selection bar. That adds the format and keeps the ones already there.

A copy on your shelf doesn't count as "in the library" for requests and playlists. Only files do.

## Where it came from

Every import records where the file came from: **Downloaded**, **Bought** (with the store when the inbox folder names it), **Ripped**, **From inbox** or **Imported by hand**. Files TrackSeerr downloaded before this was added are marked **Downloaded**. Files that were already in your library show no source.

The album window shows it in the header, for example **Bought · Bandcamp** or **Mixed sources**. In the library filters, **At home** and **Got it from** narrow any list, and smart collections can save them: a "My vinyl" or "Bought on Bandcamp" collection is one filter away.

## The inbox folder

The inbox is a folder you put new music into: store downloads, CD rips, anything you got yourself. TrackSeerr checks it every 15 minutes.

Set it up:

1. Make a folder outside your music library, for example `/mnt/user/inbox`. It can't be the library folder, or inside it.
2. Mount it into the TrackSeerr container (for example `-v /mnt/user/inbox:/inbox`).
3. In **Settings > Media Management > Root Folders & Naming**, set **Inbox folder** to `/inbox`.

Put each album in its own folder. TrackSeerr waits until nothing in a folder has changed for two minutes, so a rip or copy that is still running is left alone.

When every file in a folder clearly matches one album in your library, and none of those songs has a file yet, TrackSeerr imports the folder on its own. Everything else stays in the inbox for you:

- the album isn't in your library yet (add the artist or album first)
- the files match more than one album
- you already have some of the songs (to choose between copies, use **Manual import**)

To import those, open **Manual import** and choose the inbox folder. If you'd rather review every folder yourself, turn off **Import the inbox automatically** in the same settings.

After an import, TrackSeerr removes the album folder only if it's empty. Rip logs, CUE sheets and cover scans stay in the inbox. Delete them yourself when you're done with them.

### Say where it came from

Subfolders tell TrackSeerr where the music came from. This shows in each song's **History**:

| Put it in | History says |
|---|---|
| `rips/` (or `rip/`, `cd/`) | rip |
| `purchases/bandcamp/` | purchase: bandcamp |
| `purchases/` with another store name, such as `qobuz`, `hdtracks`, `7digital` | purchase: that store |
| anywhere else in the inbox | inbox |

### Scan the inbox right away

To import straight after a rip finishes instead of waiting for the next check, call this from a script or a ripper's "when done" hook:

```
curl -X POST -H "X-Api-Key: YOUR_API_KEY" http://trackseerr:5250/api/inbox/scan
```

Find your API key in **Settings > General > Security**. You can also run **Inbox Import** from the **Tasks** page.

## Ripping CDs

TrackSeerr doesn't rip CDs itself. Use any ripper you like and save its output to the inbox folder. Rip to FLAC so the files count as lossless.

- **Automatic Ripping Machine (ARM)** runs in Docker and rips a CD as soon as you put it in. It finds the album on MusicBrainz and tags the files. It needs an optical drive in the server, passed through to the container. Set ARM's music folder to your TrackSeerr inbox.
- **whipper** (Linux, command line) makes very accurate rips and checks them against AccurateRip. Save to a `rips/` folder in the inbox.
- **Exact Audio Copy** (Windows), **XLD** (Mac) and **dBpoweramp** (Windows/Mac) are desktop rippers. Point their output at the inbox over a network share.

For an accurate rip, set the drive's read offset in the ripper and turn on AccurateRip checks. Every ripper above supports both.

## YouTube downloads

TrackSeerr doesn't download from YouTube, and it isn't planned. YouTube audio is lossy and fairly low quality (usually around 128 to 160 kbps AAC or Opus), and the videos carry no MusicBrainz or release information. Imports from it are often messy and fail to match albums far more than Soulseek, Usenet or torrent downloads do.

If you want YouTube anyway, there are two ways to add it yourself.

**With the inbox (TrackSeerr's own library).** Use yt-dlp, or any tool built on it, and save the audio into the inbox folder, one album per folder. TrackSeerr imports it like a CD rip: a folder that clearly matches one album in your library is imported on its own, and anything else waits for **Manual import**. To keep the audio as YouTube sent it rather than converting it again, use yt-dlp's `-x` option without `--audio-format`.

**With Lidarr.** If you use Lidarr as the library manager, TrackSeerr hands requests to Lidarr, and a community Lidarr plugin or companion app can fetch missing albums from YouTube there. Tubifarry (a Lidarr plugin) and LidaTube are two that people use.

Either way, YouTube files count as lossy. They show as below your quality cutoff, so TrackSeerr keeps looking for a better copy and replaces them when one turns up.

The tools above are made by other people. We haven't tested them with TrackSeerr, so check their own instructions and expect to set them up yourself. Some yt-dlp projects present themselves to other apps as a qBittorrent download client. We haven't verified any of them with TrackSeerr either.

## What's next

Planned for later: reading rip logs to show whether a rip checked out against AccurateRip, picking the exact CD release from the disc's table of contents, and importing your Discogs collection and wantlist.
