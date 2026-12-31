# Users and requests

- [Signing in](#signing-in)
- [Adding users](#adding-users)
- [Permissions](#permissions)
- [Quotas](#quotas)
- [Making a request](#making-a-request)
- [Approving requests](#approving-requests)
- [Issues](#issues)
- [Account security](#account-security)
- [User notifications](#user-notifications)
- [Admin alerts](#admin-alerts)

## Signing in

There are two kinds of accounts.

| Account | How it signs in | Who creates it |
|---|---|---|
| Plex | **Sign in with Plex** | Created the first time a Plex user signs in. Only users with access to your Plex server are let in. |
| Local | Username and password | An admin creates it and sends an invite link. There is no public sign-up. |

The first admin is either the Plex server owner or the local admin created from `ADMIN_PASSWORD`. See [Install guide: first sign-in](INSTALL.md#first-sign-in).

If your media server is Jellyfin, its users are imported as playlist targets, but they sign in to TrackSeerr with local accounts.

In the [two-container setup](INSTALL.md#two-containers), users sign in on the gateway and admins sign in on the core. Admin pages are not available on the gateway.

## Adding users

Open **Settings > Requests > Users**.

To add a local user:

1. Click **Create local user**.
2. Enter a username. Email is optional.
3. Copy the invite link and send it to the user. The link works once and expires after 48 hours.
4. The user opens the link and sets a password of at least 12 characters.

Plex users appear on this page after their first sign-in. Jellyfin and Plex Home users also appear here when TrackSeerr imports them from the media server.

From the user list you can:

- change permissions and quotas
- send a new password reset link
- reset two-factor authentication
- sign the user out everywhere
- disable or delete the user

You cannot remove your own admin permission or delete the last admin.

## Permissions

| Permission | What it allows |
|---|---|
| Admin | Everything. Only granted on the core or a single container. |
| Request music | Submit requests. |
| Auto-approve tracks | Track requests skip approval. |
| Auto-approve albums | Album requests skip approval. |
| Auto-approve discographies | Discography requests skip approval. |
| Report issues | Report problems with music in the library. |
| Auto-request playlist tracks | Missing tracks from this user's playlists are requested on their behalf. |
| Manage requests | See every user's requests and approve or reject them. Works on the core or a single container only, never through the gateway. |

New users get **Request music** and **Report issues**. Set different defaults in **Settings > Requests > Users > Account defaults**.

To approve every request from every user, set `AUTO_APPROVE_REQUESTS=1`.

## Quotas

A quota limits how many requests a user can make in a rolling window. There is one limit per request type.

| Setting | Default |
|---|---|
| Tracks per window | 25 |
| Albums per window | 10 |
| Discographies per window | 1 |
| Window | 7 days |

Set the defaults in **Settings > Requests > Users**. Override them for one user in that user's settings. Rejected and cancelled requests do not count. Admins have no quota.

Users see what they have left in **Settings > Account**.

## Making a request

1. Open **Discover** and search for an artist, album, or track.
2. Open the album or artist page. Use **Listen & buy** to hear it elsewhere.
3. Click request on a track, an album, or the whole discography.

### Discover and the taste map

Discover is built ahead of time, so it opens ready. It shows music you don't have yet, picked from your listening, favourites and genres, with a taste map you can explore. "More like this" and "Not for me" tune your picks. See the [Discover guide](DISCOVER.md) for every row and how picks are chosen.

Admins: the **Discover Warm-up** task rebuilds Discover every 6 hours, and **Relink Deezer/iTunes ids** (never automatic, safe to run twice) moves old Deezer or iTunes links to MusicBrainz. Both are on the Tasks page.

Follow requests in **Requests**. Each request moves through these states:

| State | Meaning |
|---|---|
| Pending | Waiting for an admin. |
| Approved | Approved and waiting to be searched for. |
| Processing | Found and downloading. |
| Available | In the library and on the media server. |
| Rejected | Turned down by an admin. |

## Connect ListenBrainz

[ListenBrainz](https://listenbrainz.org) is a free, open service that keeps your listening history. Connecting it is the single biggest thing you can do to make TrackSeerr's recommendations better.

**What you get from your own token.** "Picked by listeners like you", hidden gems from listeners with taste like yours, ListenBrainz's own picks and recommendations for you, scrobbling of what you play, and plays you send to ListenBrainz from other players (like Navidrome) counting toward your map and Discover (see [Plays from Navidrome and other players](LISTENING_HISTORY.md#plays-from-navidrome-and-other-players)).

**What one saved token does for everyone.** TrackSeerr looks up similar artists, top tracks and how popular an artist is from ListenBrainz. ListenBrainz limits anonymous requests and can refuse them. When any user has saved a token, TrackSeerr uses one (an admin's first) to make those shared, public lookups reliable for every user. It only identifies TrackSeerr for those lookups. It never reads or writes anyone's listens. Your scrobbles, the copy of your own ListenBrainz plays, and your personal picks always use your own token, and nobody sees anyone else's listening. If no token is saved at all, admins see a warning in **Settings > System > Status**.

**How to get a token.** Sign in at listenbrainz.org, open **Settings**, and copy your **User token**. Paste it in **Account > ListenBrainz**, or in the step that appears when you tap **Make Discover yours**.

**Bring your Spotify or YouTube Music history.** If you have listened on Spotify or YouTube Music for years, you do not have to start from nothing: import that history under **Account** (the Music Identity card) or in the **Make Discover yours** step. See [Bring your listening history](LISTENING_HISTORY.md) for how to download it and what TrackSeerr does with it.

## Approving requests

Admins, and users with **Manage requests**, see pending requests in **Requests > Pending**. Approve or reject each one. In the two-container setup this only works on the core. When you approve a request, TrackSeerr sends it to the library manager: its own downloader, or Lidarr.

Set up notifications in **Settings > Requests > Notifications** to hear about new requests. Supported channels are Discord, Telegram, Pushover, email, and webhooks.

## Issues

Users with **Report issues** can flag a problem with an album or track from its page in **Discover**. Issue types:

- audio quality
- corrupted file
- wrong release
- missing tracks
- incorrect tags
- request stuck
- rated low (made for you from a low star rating, see below)
- other

Users follow their reports in **Requests > My issues**. Admins handle them in **Activity > Issues**. From an issue an admin can comment, resolve it, or blocklist the release and search for a new one. Users get a notice when their issue has new activity.

### Report a song by rating it low

With Plex or a Subsonic server such as Navidrome, users can report a bad song without opening TrackSeerr: rate it low in Plexamp, Plex or their Subsonic app. An admin turns this on per server under **Settings > Media Management > Media Server > Turn low star ratings into issues** and picks the limit (1 to 5 stars; 1 star by default). Every hour the **Low Rating Check** task reads each user's star ratings and opens a **Rated low** issue in that user's name for every song at or under the limit, linked to the song in your library. If two people rate the same song low, the second one is added to the first issue as a comment.

- **Include songs already rated** (on by default) also picks up songs rated before you turned it on. Turn it off to flag only new ratings.
- **Include album ratings** (off by default): an album rated at or under the limit opens one issue for the whole album. While that issue is open, a low rating on one of its songs is added to it as a comment instead of opening a new issue. It is off by default because people often rate an album low for taste, not because the files are bad. Turning it on also picks up albums rated before, even when **Include songs already rated** is off. Resolving an album issue counts as fixing the whole album: with **Clear the star when the issue is fixed** on, the album star and the low song stars added to that issue are all cleared.
- A song is reported once. Closing its issue never brings it back while the rating stays the same. If someone raises the rating and lowers it again later, that is a new report.
- **Clear the star when the issue is fixed** (on by default): once the issue is resolved, TrackSeerr removes the low rating from that person's account on the server, so the replaced song starts fresh. If they have rated the song higher since, their rating is left alone.
- On Plex, only users linked to a Plex account on that server are checked (see [Users on each server](MEDIA_SERVERS.md#users-on-each-server)); people who sign in with Plex are linked already. On Subsonic servers, only people who saved their own login under **Settings > Account > Media server logins** are checked. Disabled users are skipped.
- With Plex Pass, the Plex webhook (see [Media servers](MEDIA_SERVERS.md#plex)) reports a low rating the moment it is made. The hourly check still runs and catches anything the webhook missed.

### Issues close themselves

- When a new file replaces a song's file (a download or a manual import), that song's open issues about the file are resolved with a note: audio quality, corrupted file, wrong release, incorrect tags and rated low. An issue about the whole album gets a note and moves to In progress instead, since one new song doesn't fix an album.
- Blocklisting a release or searching for a replacement from the album or song window updates the issues linked to it, the same as doing it from the issue: a note, and In progress.
- After **Retag** or **Rename** on a song or album with open issues, TrackSeerr asks whether to close them, with an optional comment. Fixed tags can't be checked automatically, so it never closes these on its own.

## Account security

Each user manages their own account in **Settings > Account**.

- **Password.** Local accounts only. 12 to 128 characters. It cannot contain the username or be a common password.
- **Two-factor authentication.** Local accounts can turn on codes from an authenticator app. Setup also gives 10 single-use recovery codes. An admin can require two-factor authentication for all local accounts in **Settings > Requests > Users**.
- **Lockout.** Five failed sign-ins in 15 minutes lock the account for 15 minutes. Twenty failures from one IP in 15 minutes block that IP for a while.

Plex accounts use Plex's own sign-in and security.

## User notifications

Every user can receive updates for their requests and issues.

Users get notifications when:

- a request is approved or rejected
- a download starts or finishes
- an item becomes available in the library
- an issue report receives an update or is resolved

Users access these updates through:

- **In-app inbox.** The bell icon in the header shows unread updates and opens the notification inbox.
- **Web Push.** Browser push alerts delivered to your phone or desktop. Web Push requires a secure HTTPS connection.
- **Personal channels.** Forward updates to up to 5 personal Discord, Telegram, Pushover, or webhook endpoints.

Configure notifications in **Settings > Account**.

In the two-container setup, user notifications work through the gateway. Requests and settings forward to the core automatically.

## Admin alerts

Admins can also get alerts about the server itself. Each alert can go to the bell inbox, to browser push, and to any channel in **Settings > Requests > Notifications**. Turn each one on or off per channel, and for yourself in **Settings > Account**.

Alerts you can turn on:

- an indexer, download client or media server stops working, and when it works again
- free disk space on the library or download folder drops below your limit
- a download stops making progress
- a finished download needs a manual import
- a scheduled task fails (at most once an hour per task)
- a new version of TrackSeerr is out
- a new user signs in for the first time
- a user reaches their request limit
- a Soulseek sharer asks for a chat reply
- new requests and issue reports

TrackSeerr checks its services every 5 minutes. **Settings > System > Status** shows each check under **Health**, with a **Check now** button. Under **Alert thresholds** you set how long a service must be down before you are told, the free-space limit, when a download counts as stalled, and how often an unresolved problem is repeated. You get one alert when something breaks and one when it recovers, not one every 5 minutes.

New alerts start off on existing channels. Open each channel and turn on the ones you want. Busy alerts such as "download started" start off in the admin inbox too.
