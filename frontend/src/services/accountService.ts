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
