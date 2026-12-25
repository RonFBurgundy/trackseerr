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
2. Open the album or artist page. Play previews if you want.
3. Click request on a track, an album, or the whole discography.

### Discover and the taste map

Discover and the taste map are built ahead of time, so they open ready instead of making you wait. The **Discover Warm-up** task rebuilds them every 6 hours, and your map is redrawn right after you tap "more like this" or "not for me". An admin can run the task from the Tasks page. Opening an artist or album page always goes to the front of the line, even while TrackSeerr is busy in the background.

Older requests, issues and alias suggestions may still point at a Deezer or iTunes id. An admin can run **Relink Deezer/iTunes ids** from the Tasks page to switch them to MusicBrainz ids. It only changes an item when your library already has it with a MusicBrainz id, or when MusicBrainz has exactly one match for the artist and title. Anything unclear is left as it is. It never runs by itself, looks at up to 2,000 items a time and carries on where it stopped, so run it again until it reports nothing left to do. Running it twice is safe.

On the taste map, amber lights are artists you listen to, white points are artists to discover, and gold lights are artists and genres you liked. Artists you mark "not for me" leave the map. Pinch or scroll to zoom in; names appear as the lights spread apart. Map labels follow the **Text size** setting in Account.

What's hot (and Hot songs) comes from Apple Music's public charts for the country of the city you set for concerts, or the United States if you haven't set one. The charts load in the background the first time, so the rows can take a minute to appear.

Tapping "more like this" on an artist also adds them to your favourite artists in Account, so likes and favourites are one list. If you share your ratings, the artist is rated on your media server too (stars on Plex and Navidrome, a favourite on Jellyfin), so the server can use it for its own picks. A toast tells you how many similar artists moved up. Tapping "not for me" takes the artist off your favourites. Removing a favourite in Account also removes its "more like this". A rating already sent to your media server is never cleared.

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

**What you get from your own token.** "Picked by listeners like you", hidden gems from listeners with taste like yours, ListenBrainz's own picks and recommendations for you, and scrobbling of what you play.

**What one saved token does for everyone.** TrackSeerr looks up similar artists, top tracks and how popular an artist is from ListenBrainz. ListenBrainz limits anonymous requests and can refuse them. When any user has saved a token, TrackSeerr uses one (an admin's first) to make those shared, public lookups reliable for every user. It only identifies TrackSeerr for those lookups. It never reads or writes anyone's listens. Your scrobbles and personal picks always use your own token, and nobody sees anyone else's listening. If no token is saved at all, admins see a warning in **Settings > System > Status**.

**How to get a token.** Sign in at listenbrainz.org, open **Settings**, and copy your **User token**. Paste it in **Account > ListenBrainz**, or in the step that appears when you tap **Make Discover yours**.

**Bring your Spotify history.** If you have listened on Spotify for years, you do not have to start from nothing. On Spotify's privacy page, ask for your account data or your extended streaming history, and download it when Spotify emails you. Then upload the ZIP (or one of the JSON files inside it) under **Account > Music Identity**, or in the **Make Discover yours** step. You do not log in to Spotify. TrackSeerr adds your plays to your listening history, skips plays under 30 seconds and podcasts, and refreshes your Discover page and taste map. Uploading the same file twice adds nothing new. These imported plays are never sent to Last.fm or ListenBrainz on their own. If you have saved your ListenBrainz token, a checkbox lets you also add them to your own ListenBrainz account (off by default, and it only uses your token). Large histories are sent in batches and can take a while. If you sign in through the internet-facing site, very large files may be refused as too big; upload the individual JSON files from the zip one at a time, or ask your admin to import it on your home network. ListenBrainz can also record new Spotify listening for you: connect Spotify in your ListenBrainz settings.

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
- other

Users follow their reports in **Requests > My issues**. Admins handle them in **Activity > Issues**. From an issue an admin can comment, resolve it, or blocklist the release and search for a new one. Users get a notice when their issue has new activity.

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
