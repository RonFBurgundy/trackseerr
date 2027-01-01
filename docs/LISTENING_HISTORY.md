# Bring your listening history

Years of listening on Spotify or YouTube Music don't have to go to waste. Import that history and TrackSeerr uses it straight away: your Discover picks, your mixes and the taste map all start from what you have really played. The **Lifetime** and **Timeline** maps go back as far as your history does.

Each person imports their own history. Nobody else sees it.

## Spotify

1. On Spotify's privacy page, ask for your **Account data** or your **Extended streaming history**. The extended history goes back further and is the better choice. Spotify emails you when it's ready, which can take a few days for account data and up to 30 days for the extended history.
2. Download the ZIP from Spotify's email.
3. In TrackSeerr, open **Account** and find **Bring your Spotify or YouTube Music history** in the Music Identity card.
4. Press **Choose history file** and pick the ZIP. One of the JSON files from inside it works too.

You don't log in to Spotify, and TrackSeerr never sees your Spotify password.

## YouTube Music

1. Go to [takeout.google.com](https://takeout.google.com).
2. Press **Deselect all**, then tick only **YouTube and YouTube Music**.
3. Press **All YouTube data included** and keep only **history**.
4. Press **Multiple formats** and set **History** to **JSON**. The default is HTML, which TrackSeerr can't read.
5. Create the export and download the ZIP Google emails you.
6. In TrackSeerr, open **Account**, press **Choose history file** in the same card, and pick the ZIP.

TrackSeerr tells Spotify and YouTube Music files apart on its own. The YouTube history also holds the videos you watched on plain YouTube; only YouTube Music plays are imported.

YouTube Music doesn't record how long a song played, so a song you skipped still counts as a listen.

## What happens to the plays

- The file is read on your own phone or computer. Only the plays are sent to TrackSeerr, in small batches, so a large history works even through the internet-facing site. A progress bar shows how far it has got.
- Spotify plays under 30 seconds and podcasts are left out.
- Plays you already have are skipped. That covers importing the same file twice, and plays your media server already recorded at the same time.
- Your Discover page and taste map refresh when the import finishes.
- You can import up to three times a day.

## ListenBrainz

If you have saved your ListenBrainz token (see [Connect ListenBrainz](USERS_AND_REQUESTS.md#connect-listenbrainz)), a checkbox lets you also add the imported plays to your own ListenBrainz account. It's off by default, it only uses your own token, and only plays that weren't already imported are sent. Imported plays are never sent to Last.fm.

ListenBrainz can also keep recording your Spotify listening from now on: connect Spotify in your ListenBrainz settings.

## Plays from Navidrome and other players

If your player sends plays to ListenBrainz (Navidrome, a phone app, the ListenBrainz app), TrackSeerr copies them in every 15 minutes, so they count toward your map and Discover the same as Plex plays. The first time, it copies your whole ListenBrainz history, which can take a few runs for a big one.

- It needs your ListenBrainz token saved under **Account** (see [Connect ListenBrainz](USERS_AND_REQUESTS.md#connect-listenbrainz)). It's on by default; turn off **Count my ListenBrainz plays** in the Music Identity card to stop it. Plays already copied stay.
- A play TrackSeerr already has isn't counted twice. That covers Plex plays TrackSeerr sent to ListenBrainz for you, and Spotify or YouTube Music history you imported and also added to ListenBrainz. The same song played again within 10 minutes counts once.
- Copied plays are never sent back to ListenBrainz or to Last.fm.
- The card shows how many plays were copied and when it last checked. If ListenBrainz is down, it says so and tries again next time without losing its place.
- Admins can run it now, change how often it runs or pause it in **Settings > System > Tasks** (**ListenBrainz History**).
- Linking a different ListenBrainz account starts the copy again from the beginning for that account.

## During setup

The **Make Discover yours** steps on Discover offer the same import, so a new user can bring their history before their first Discover page is built.
