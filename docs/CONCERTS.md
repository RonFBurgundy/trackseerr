# Upcoming shows near you

TrackSeerr can tell you when artists in your library play near you. Pick your city once and Discover gets an **Upcoming shows near you** row. Artist pages show when that artist is on tour, and any show can go on your calendar.

Each person picks their own city. Other users can't see the city you pick.

## Turn it on

1. Open **Account** and find **Concerts near you**.
2. Start typing your city and press **Choose** next to the right one.
3. Set how far you'll travel with the slider, from 5 to 500 km. It starts at 80 km.
4. Press **Save**. The card then says "Showing concerts within 80 km of Toronto" (or wherever you picked).

Shows appear after the next **Concert Refresh**, which runs once a day. An admin can run it straight away from the Tasks page.

To stop seeing shows, press **Remove** under **Concerts near you**.

## Where shows appear

- **Discover:** the **Upcoming shows near you** row lists shows for the next six months, soonest first. Each card shows the date down the left edge, the act, the venue, and a pink **Tickets** button. Pink always means the link leaves TrackSeerr. If nothing is on near you yet, the row says so. To hide the row or move it, use the **Customize rows** button at the top of Discover.
- **Artist pages:** an **On tour** section lists that artist's shows near you.
- **Show details:** tap a card for the time, venue, city, how far away it is, and the full lineup, with **Add to calendar**, **Download .ics** and **Tickets**.

A show is only matched to an artist when the listing names that act exactly. A venue called "The Common" won't show up for an artist called Common.

## Add shows to your calendar

**Add to calendar** saves the show to TrackSeerr's **Calendar** page, next to your release dates. A saved show stays there even if the listing changes later.

**Download .ics** gives you a calendar file for that one show, which any calendar app can open.

To see the shows you save in your phone's calendar, use the calendar link under **Concerts near you** in Account:

1. Copy the link.
2. Add it to your calendar as a calendar you subscribe to.
   - On an iPhone: **Settings → Calendar → Accounts → Add Account → Other → Add Subscribed Calendar**.
   - In Google Calendar on the web: **Other calendars → From URL**.
3. Shows you save now appear there on their own.

The link is private to you. Anyone who has it can see your saved shows, so treat it like a password. **New link** makes a fresh one and the old one stops working. **Turn off** stops the link altogether.

## Where the listings come from (admins)

Concert Refresh asks these services for music events near each saved city, then keeps the ones by artists in your library:

| Service | Key | Good for |
|---|---|---|
| Ticketmaster | Free key from [developer.ticketmaster.com](https://developer.ticketmaster.com) | Most big venues in North America and Europe, plus TicketWeb and Universe shows |
| SeatGeek | Client ID from SeatGeek's developer site. SeatGeek approves each one by hand. | More concert listings |
| Edmtrain | Key you ask Edmtrain for | Electronic and dance events |
| Showpass | None | Independent venues, mostly in Canada |
| MusicBrainz | None | Shows the MusicBrainz community has added for your artists (up to 200 artists) |

Enter the keys in **Settings → Metadata Sources**, under **Concert listings**. They're masked after you save them, like the AcoustID key. A service with no key is skipped, and nothing goes wrong. Showpass and MusicBrainz always run, so shows still appear with no keys at all, just fewer of them.

When two services list the same show, you see it once.

### What TrackSeerr sends

Ticketmaster, SeatGeek and Edmtrain get the location of each saved city and its search distance (Edmtrain also gets the state or province). They don't get your artist list or anything about your users. Showpass gets no location: TrackSeerr downloads its music listings and filters them by distance itself. MusicBrainz is asked about up to 200 of your artists by their MusicBrainz ID, monitored artists and those with the most songs first. The city search in Account uses Open-Meteo, a free service that turns place names into map positions. See [External services](EXTERNAL_SERVICES.md) for the full list.

Nothing is sent until someone saves a city. Concert Refresh runs once a day. Admins can change that on the Tasks page, but not to more often than every 6 hours, so TrackSeerr never asks these services too often.

## If no shows appear

- Check that you saved a city. **Concerts near you** in Account should say "Showing concerts within …".
- Make sure Concert Refresh has run since you saved it. The Tasks page shows when it last ran and what it found from each service.
- Try a larger distance. Smaller cities may have few listings, especially with no keys set.
- The artist has to be in your library, and the listing has to name them exactly.
