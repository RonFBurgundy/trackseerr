import { apiRequest } from './apiClient';
import type { Schema } from '@/types/apiSchema';
import type {
  AccountInfo,
  AccountMediaServer,
  AccountMediaServerDeletedResponse,
  ChangePasswordPayload,
  MfaConfirmResponse,
  MfaCredentialPayload,
  MfaSetupResponse,
} from '@/types/account';

export type FavoriteArtistsResponse = Schema<'FavoriteArtistsResponse'>;
export type FavoriteArtistsUpdate = Schema<'FavoriteArtistsUpdate'>;
export type ArtistSuggestion = Schema<'ArtistSuggestion'>;
export type FavoriteRatingStatus = Schema<'FavoriteRatingStatus'>;
export type TasteSettings = Schema<'TasteSettings'>;
export type TasteFeedbackResponse = Schema<'TasteFeedbackResponse'>;
export type TasteFeedbackEffect = Schema<'TasteFeedbackEffect'>;

export async function getAccount(): Promise<AccountInfo> {
  return apiRequest<AccountInfo>('/api/account');
}

// Wrong credentials on these calls return 400 (shown inline); a 401 means the session was
// revoked, so it takes the normal global sign-out path.
export async function changePassword(payload: ChangePasswordPayload): Promise<void> {
  await apiRequest<unknown>('/api/account/password', {
    method: 'POST',
    body: payload,
  });
}

export async function startMfaSetup(password: string): Promise<MfaSetupResponse> {
  return apiRequest<MfaSetupResponse>('/api/account/mfa/setup', {
    method: 'POST',
    body: { password },
  });
}

export async function confirmMfa(code: string): Promise<MfaConfirmResponse> {
  return apiRequest<MfaConfirmResponse>('/api/account/mfa/confirm', {
    method: 'POST',
    body: { code },
  });
}

export async function disableMfa(payload: MfaCredentialPayload): Promise<void> {
  await apiRequest<unknown>('/api/account/mfa/disable', {
    method: 'POST',
    body: payload,
  });
}

export async function regenerateRecoveryCodes(
  payload: MfaCredentialPayload
): Promise<MfaConfirmResponse> {
  return apiRequest<MfaConfirmResponse>('/api/account/mfa/recovery-codes', {
    method: 'POST',
    body: payload,
  });
}

export async function listServerLogins(): Promise<AccountMediaServer[]> {
  return apiRequest<AccountMediaServer[]>('/api/account/media-servers');
}

export async function saveServerLogin(
  serverId: string,
  username: string,
  password: string
): Promise<AccountMediaServer> {
  return apiRequest<AccountMediaServer>(`/api/account/media-servers/${encodeURIComponent(serverId)}`, {
    method: 'PUT',
    body: { username, password },
  });
}

export async function removeServerLogin(serverId: string): Promise<AccountMediaServerDeletedResponse> {
  return apiRequest<AccountMediaServerDeletedResponse>(
    `/api/account/media-servers/${encodeURIComponent(serverId)}`,
    { method: 'DELETE' }
  );
}

export type ConcertLocationResponse = Schema<'ConcertLocationResponse'>;
export type ConcertLocationUpdate = Schema<'ConcertLocationUpdate'>;
export type PlaceSearchResponse = Schema<'PlaceSearchResponse'>;
export type CalendarFeedStatus = Schema<'CalendarFeedStatus'>;
export type CalendarFeedCreated = Schema<'CalendarFeedCreated'>;

export function getConcertLocation(): Promise<ConcertLocationResponse> {
  return apiRequest<ConcertLocationResponse>('/api/account/location');
}

export function saveConcertLocation(payload: ConcertLocationUpdate): Promise<ConcertLocationResponse> {
  return apiRequest<ConcertLocationResponse>('/api/account/location', { method: 'PUT', body: payload });
}

export function deleteConcertLocation(): Promise<ConcertLocationResponse> {
  return apiRequest<ConcertLocationResponse>('/api/account/location', { method: 'DELETE' });
}

export function searchConcertPlaces(query: string, signal?: AbortSignal): Promise<PlaceSearchResponse> {
  return apiRequest<PlaceSearchResponse>(
    `/api/account/location/search?q=${encodeURIComponent(query)}`,
    { signal }
  );
}

export function getCalendarFeedStatus(): Promise<CalendarFeedStatus> {
  return apiRequest<CalendarFeedStatus>('/api/account/calendar-feed');
}

/** Creates the private feed link, or rotates it (the old link stops working). The path is returned only once. */
export function createCalendarFeed(): Promise<CalendarFeedCreated> {
  return apiRequest<CalendarFeedCreated>('/api/account/calendar-feed', { method: 'POST' });
}

export function disableCalendarFeed(): Promise<CalendarFeedStatus> {
  return apiRequest<CalendarFeedStatus>('/api/account/calendar-feed', { method: 'DELETE' });
}

const FAVORITE_ARTISTS = '/api/account/favorite-artists';

export async function getFavoriteArtists(): Promise<FavoriteArtistsResponse> {
  return apiRequest<FavoriteArtistsResponse>(FAVORITE_ARTISTS);
}

export async function saveFavoriteArtists(payload: FavoriteArtistsUpdate): Promise<FavoriteArtistsResponse> {
  return apiRequest<FavoriteArtistsResponse>(FAVORITE_ARTISTS, { method: 'PUT', body: payload });
}

export async function getTasteSettings(): Promise<TasteSettings> {
  return apiRequest<TasteSettings>('/api/account/taste');
}

export async function saveTasteGenres(liked: string[], hidden: string[]): Promise<TasteSettings> {
  return apiRequest<TasteSettings>('/api/account/taste/genres', { method: 'PUT', body: { liked, hidden } });
}

export type TasteFeedbackKind = Schema<'TasteFeedbackCreate'>['kind'];

export async function addTasteFeedback(kind: TasteFeedbackKind, name: string): Promise<TasteFeedbackResponse> {
  return apiRequest<TasteFeedbackResponse>('/api/account/taste/feedback', { method: 'POST', body: { kind, name } });
}

export type DiscoverEventKind = Schema<'DiscoverEventCreate'>['event'];

/** Reports a view or tap on an artist card in any Discover row (the server also feeds the Hidden gems log for the `gems` row). */
export async function postDiscoverEvent(row: string, artist: string, event: DiscoverEventKind): Promise<void> {
  await apiRequest<Schema<'DiscoverEventResponse'>>('/api/account/discovery/events', { method: 'POST', body: { row, artist, event } });
}

export async function removeTasteFeedback(kind: TasteFeedbackKind, key: string): Promise<TasteSettings> {
  return apiRequest<TasteSettings>(`/api/account/taste/feedback/${kind}/${encodeURIComponent(key)}`, { method: 'DELETE' });
}

export async function skipOnboarding(): Promise<FavoriteArtistsResponse> {
  return apiRequest<FavoriteArtistsResponse>('/api/account/onboarding/skip', { method: 'POST' });
}

/** `q` searches; with no `q`, returns artists related to the saved picks or the given `seeds`. */
export async function getFavoriteArtistSuggestions(
  query: string,
  seeds: readonly string[] = []
): Promise<ArtistSuggestion[]> {
  const params = new URLSearchParams();
  if (query) params.set('q', query);
  else seeds.forEach((seed) => params.append('seed', seed));
  const qs = params.toString();
  return apiRequest<ArtistSuggestion[]>(`${FAVORITE_ARTISTS}/suggestions${qs ? `?${qs}` : ''}`);
}

export async function getFavoriteArtistRatings(): Promise<FavoriteRatingStatus[]> {
  return apiRequest<FavoriteRatingStatus[]>(`${FAVORITE_ARTISTS}/ratings`);
}
