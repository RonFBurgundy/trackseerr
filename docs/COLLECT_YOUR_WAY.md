# Buy it, rip it, or download it

TrackSeerr can download music, but it doesn't have to be the only way music gets into your library. You can buy albums from the artist and rip your own CDs. TrackSeerr imports those files the same way it imports downloads: matched to MusicBrainz, tagged, renamed, and filed. Requests and playlists count them like any other file.

Where you can, buy from the artist. Bandcamp sends most of each sale to the artist or label, and many stores sell lossless files.

## Where to buy

Open an album and use **Where to buy** next to the MusicBrainz link. It lists the stores MusicBrainz knows for that album. Stores that sell direct from the artist or sell lossless files (Bandcamp, Qobuz, HDtracks, 7digital, Beatport, Juno Download, Boomkat) come first. Apple Music and Amazon come last. When MusicBrainz has no Bandcamp link, the list ends with **Search Bandcamp**.

An artist page's tools menu (**⋯**) has the artist's own store links, such as their Bandcamp page.

These are plain links. TrackSeerr doesn't sign in to any store, doesn't read store pages, and doesn't add tracking or affiliate codes.

If a link is missing, add it to the album or artist on MusicBrainz. Everyone who uses MusicBrainz gets it then, not only you.

## Getting it myself

If you plan to buy or rip an album, turn on **Getting it myself** in the album's **⋯** menu or in its **Where to buy** menu. While it's on:

- TrackSeerr doesn't search for the album or download it automatically. This covers the wanted search, requests, RSS, playlists, and grabs that are waiting out a delay.
- The album stays on **Wanted > Missing** with a **Getting it myself** badge, so you don't lose track of it.
- You can still pick a release by hand with **Manual search** if you change your mind.

It turns itself off once every monitored song on the album has a file. You can also turn it off yourself.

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

## What's next

Planned for later: reading rip logs to show whether a rip checked out against AccurateRip, picking the exact CD release from the disc's table of contents, and importing your Discogs collection and wantlist.
