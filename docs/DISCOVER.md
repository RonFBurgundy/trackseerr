# Discover

Discover has two views. **Feed** is one scrolling page of music you don't have yet. **Map** draws your taste as a city at night (see [The taste map](#the-taste-map)).

The feed is built from what you listen to, the artists you like and the genres you pick. Each card says why it is there. You can open anything, request it, or tell TrackSeerr to show you more or less of it.

## The rows

- **Out soon / New from your artists.** Albums that just came out, or are coming soon, from artists you follow.
- **What's hot** and **Hot songs.** Apple Music's charts for the country of the city you set for concerts. If you haven't set a city, they use the United States. The first time, they can take a minute to appear.
- **Top on ListenBrainz.** What people on ListenBrainz are playing. There are also **Top songs**, **Top albums** and **Top artists** rows. They are put in order for your library and genres, with at most two picks per artist.
- **New releases.** Everything released in the past two weeks, with compilation filler left out.
- **Picked by listeners like you.** Artists played by ListenBrainz listeners whose taste is like yours. It leaves out artists and genres you hid.
- **ListenBrainz picks.** ListenBrainz's own recommendations for you.
- **Because you listen to…** Rows built from an artist or a genre you play, such as "Because you listen to post-punk".
- **You like… check these out.** More from artists and genres you liked.
- **Genre rows.** These also include close genres. A row can read "nu disco · near deep house".
- **Similar to your library.** Artists that sound like what you own.
- **Further out.** Artists similar to your best picks, a step further from what you know but still close to your genres.
- **Hidden gems.** Lesser-known artists that fit your taste. See below.
- **Upcoming shows.** Concerts near you. See [Upcoming shows near you](CONCERTS.md).

Press **Customize rows** at the top of Discover to move rows around or hide them.

## How picks are chosen

TrackSeerr looks at your listening: the plays it records (including plays your other players sent to ListenBrainz), your ListenBrainz listening, and any Spotify or YouTube Music history you imported. It also looks at your favourite artists and every time you press **More like this**.

- Artists that several of your favourites point to rank higher.
- Picks stay in your genres or close ones. TrackSeerr knows which genres are close from a genre family tree on Wikidata.
- Famous artists are judged by how many ListenBrainz listeners they have and how many languages of Wikipedia write about them. Very famous names don't crowd out smaller ones.
- Rows start close to your taste and drift further out as you scroll.
- Artists you keep scrolling past rest for two weeks.
- Brand-new picks get a small boost.
- Soundtrack and TV-show artists don't bring in voice actors or cast. Fictional characters are left out.

## Hidden gems

A gem is a lesser-known artist that fits you. TrackSeerr:

- Starts from your own least-known favourite artists.
- Never shows an artist you already know.
- Only shows real artists with real releases.
- Keeps a few places for new artists.
- Adds one wildcard from a neighbouring genre.
- Adds artists loved by ListenBrainz listeners with taste like yours.

It learns from what you do. Gems you open or request mean more like them. Gems you hide mean fewer.

## More like this and Not for me

Tap the ⋯ on a card.

- **More like this** adds the artist to your favourites in Account. If you share your ratings, it also rates the artist on your media server. Similar artists move up.
- **Not for me** takes the artist off your favourites. Similar artists move down. The artist leaves your Discover and your mixes, but you can still search for and request them.
- **Hide genre** does the same for a whole genre.

A short message after each tap says how many picks moved. To undo any of these, open **Customize rows**. A rating already sent to your media server is never cleared.

## The taste map

Press **Map** at the top of Discover to see your taste drawn as a city at night. Press **Feed** to go back to the rows. Each genre is an island, and bigger islands are genres you play more.

<p>
  <a href="screenshots/desktop-discover-map.png"><img src="screenshots/desktop-discover-map.png" width="420" alt="The taste map on Timeline: one island per genre, with the rail on the right to move through time"></a>
  <a href="screenshots/desktop-discover-map-zoom.png"><img src="screenshots/desktop-discover-map-zoom.png" width="420" alt="The taste map for the last 30 days, zoomed in: artist names appear"></a>
</p>

- Amber lights are artists you listen to.
- Gold lights are artists and genres you liked.
- White points are artists to discover.

Pick a view at the top of the map:

- **30 days** and **This year** show your recent taste, with artists to discover.
- **Lifetime** shows every play you've ever recorded, each counted once. Bigger islands are where you've spent the most listening, and the brightest lights are your most played artists.
- **Timeline** has a scrubber on the right edge. Drag it to go back in time: each step shows the three months ending that month, so genres from years ago rise and fade. Islands keep their places while you scrub.

Lifetime and Timeline need recorded plays (see [Your listening](#your-listening)). Tap a light, a name or a genre to open it, like it or hide it. Pinch or scroll to zoom. Zoomed out you see genre names; zoom in and the artist names appear as the lights spread apart. The legend under the map shows which color is which. Labels follow the **Text size** setting in Account. The first build can take a few minutes. After that the map opens ready.

## Artist and album pages

An artist or album page is the same wherever you open it from: Discover, the map or your library. Top tracks show the songs you already own instead of offering to request them. Artist photos come from Wikimedia Commons, with album covers when there is no photo.

## Listen and buy

Open an album and use **Listen & buy**. It has a link to listen on YouTube Music, store links MusicBrainz knows about, and searches on Bandcamp, Qobuz, Apple Music, Beatport, 7digital, Juno and Amazon. A headphones icon means that store's page plays samples. TrackSeerr has no previews of its own.

## Your listening

Discover works best when it knows what you play.

- **ListenBrainz.** It unlocks the picks made for you. See [Connect ListenBrainz](USERS_AND_REQUESTS.md#connect-listenbrainz).
- **Spotify or YouTube Music history.** Import years of listening from Spotify (its privacy page) or YouTube Music (Google Takeout) under **Account**, in the Music Identity card. It works on a phone, and you can also add the plays to your own ListenBrainz. See [Bring your listening history](LISTENING_HISTORY.md).
- **Media server.** Plays are recorded from your linked media server account. If you see "TrackSeerr isn't seeing your plays yet" on Account, ask an admin to link your account, or connect ListenBrainz. Until then, Discover uses your ListenBrainz listening, or the shared library (the page says so).

## Search

Artist, album and song search starts with MusicBrainz and answers within about two seconds. Deezer and iTunes only fill in when MusicBrainz has no good match.

## For admins

- **Discover Warm-up** (Tasks) builds each user's Discover page and taste map ahead of time. It runs every 6 hours.
- **Relink Deezer/iTunes ids** (Tasks) moves old requests, issues and fixes to MusicBrainz when the match is certain. Run the dry run first. It is safe to run twice.
- **Settings > Metadata Sources** has switches for the Deezer and iTunes fallbacks.
- **Settings > System > Status** warns when no ListenBrainz token is saved.
- After Deezer's January 2027 change, Deezer playlist import says plainly when Deezer no longer allows it.

See [External services](EXTERNAL_SERVICES.md) for every outside source.
