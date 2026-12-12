# Upcoming shows near you

TrackSeerr can tell you when artists in your library play near you. Pick your city once and Discover gets an **Upcoming shows near you** row. Artist pages show when that artist is on tour, and any show can go on your calendar.

Each person picks their own city. Nobody else can see where you are.

## Turn it on

1. Open **Account** and find the concerts card.
2. Start typing your city and press **Choose** next to the right one.
3. Set how far you'll travel with the slider, from 5 to 500 km. It starts at 80 km.
4. Press **Save**. The card then says "Showing concerts within 80 km of Toronto" (or wherever you picked).

Shows appear after the next **Concert Refresh**, which runs once a day. An admin can run it straight away from **Settings → Tasks**.

To stop seeing shows, press **Remove** on the concerts card.

## Where shows appear

- **Discover:** the **Upcoming shows near you** row lists shows for the next six months, soonest first. Each card has the date down the left edge, the act and the venue, and a pink **Tickets** button. Pink always means the link leaves TrackSeerr. If nothing is on near you yet, the row says so. Like any Discover row, you can hide it or move it with the **Customize rows** button at the top of Discover.
- **Artist pages:** an **On tour** section lists that artist's shows near you.
- **Show details:** tap a card for the time, venue, city, how far away it is, and the full lineup, with **Add to calendar**, **Download .ics** and **Tickets**.

A show is only matched to an artist when the listing names that act exactly. A venue called "The Common" won't show up for an artist called Common.

## Add shows to your calendar

**Add to calendar** saves the show to TrackSeerr's **Calendar** page, next to your release dates. A saved show stays there even if the listing changes later.

**Download .ics** gives you a calendar file for that one show, which any calendar app can open.

To see every show you save on your phone, use the calendar link on the Account concerts card:

1. Copy the link.
2. In your phone's calendar app, add a calendar by URL (on an iPhone: **Settings → Calendar → Accounts → Add Account → Other → Add Subscribed Calendar**; in Google Calendar on the web: **Other calendars → From URL**).
3. Shows you save appear there on their own.

The link is private to you. Anyone who has it can see your saved shows, so treat it like a password. **New link** makes a fresh one and the old one stops working. **Turn off** stops the link altogether.

## Where the listings come from (admins)

Concert Refresh asks these services for music events near each saved city, then keeps the ones by artists in your library:

| Service | Key | Good for |
|---|---|---|
| Ticketmaster | Free key from [developer.ticketmaster.com](https://developer.ticketmaster.com) | Most big venues in North America and Europe, plus TicketWeb and Universe shows |
| SeatGeek | Client ID from SeatGeek's developer platform (they approve each app) | More North American shows and resale tickets |
| Edmtrain | Key you request from Edmtrain | Electronic and dance events |
| Showpass | None | Independent venues, mostly in Canada |
| MusicBrainz | None | Shows the MusicBrainz community has added for your artists (up to 200 artists) |

Enter the keys in **Settings → Metadata Sources**, under **Concert listings**. They're masked after you save them, like the AcoustID key. A service with no key is skipped quietly. Showpass and MusicBrainz always run, so shows still appear with no keys at all, just fewer of them.

When two services list the same show, you see it once.

### What TrackSeerr sends

Ticketmaster, SeatGeek and Edmtrain get the location of each saved city and its search distance (Edmtrain also gets the state or province). They don't get your artist list or anything about your users. Showpass gets no location: TrackSeerr downloads its music listings and filters them by distance itself. MusicBrainz is asked about up to 200 of your artists by their MusicBrainz ID, monitored artists and those with the most songs first. The city search in Account uses Open-Meteo's free geocoding. See [External services](EXTERNAL_SERVICES.md) for the full list.

Nothing is sent until someone saves a city. Concert Refresh runs once a day. Admins can change that on the Tasks page, but not to more often than every 6 hours, which keeps TrackSeerr well inside each service's limits.

## If no shows appear

- Check that you saved a city: the Account card should say "Showing concerts within …".
- Make sure Concert Refresh has run since you saved it. The Tasks page shows when it last ran and what it found from each service.
- Try a larger distance. Smaller cities may have few listings, especially with no keys set.
- The artist has to be in your library, and the listing has to name them exactly.
