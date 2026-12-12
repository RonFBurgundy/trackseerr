import type { ConcertShow } from '@/types/concerts';

const PROVIDER_LABELS: Record<string, string> = {
  ticketmaster: 'Ticketmaster',
  showpass: 'Showpass',
  musicbrainz: 'MusicBrainz',
};

export function providerLabel(provider: string): string {
  return PROVIDER_LABELS[provider] ?? provider;
}

/** "Sat 14 Feb", with the year added only when it is not this year. */
export function formatShowDate(localDate: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(localDate);
  if (!match) return localDate;
  const date = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  if (Number.isNaN(date.getTime())) return localDate;
  const weekday = date.toLocaleDateString(undefined, { weekday: 'short' });
  const month = date.toLocaleDateString(undefined, { month: 'short' });
  const base = `${weekday} ${date.getDate()} ${month}`;
  return date.getFullYear() === new Date().getFullYear() ? base : `${base} ${date.getFullYear()}`;
}

export function showHeadliner(show: ConcertShow): string {
  const headliner = show.artists.find((a) => a.role === 'headliner') ?? show.artists[0];
  return headliner?.artist_name ?? show.name;
}

/** Card line: the venue, or the city when the venue is unknown. */
export function showPlace(show: ConcertShow): string {
  return show.venue_name || show.city || '';
}

export function formatDistance(distanceKm: number | null | undefined): string | null {
  if (distanceKm === null || distanceKm === undefined) return null;
  return `${Math.round(distanceKm)} km`;
}

/** MusicBrainz-only shows link to an event page, not a ticket seller. */
export function showLinkLabel(show: ConcertShow): string {
  return show.provider === 'musicbrainz' ? 'Details' : 'Tickets';
}

export const OUT_LINK_CLASS =
  'inline-flex items-center justify-center gap-1.5 h-9 sm:h-8 px-3 rounded-[3px] border border-[#ba478f]/40 bg-[#ba478f]/20 text-[#e599cf] hover:bg-[#ba478f]/30 text-xs font-semibold uppercase tracking-wider select-none';

/** Local start time ("7:30 PM") from `starts_at`, or null when absent or unparseable. */
export function showStartTime(show: ConcertShow): string | null {
  if (!show.starts_at) return null;
  const date = new Date(show.starts_at);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
}
