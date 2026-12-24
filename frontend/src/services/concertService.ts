import { ApiError, apiRequest, getAuthToken } from './apiClient';
import type { ArtistShowsTarget, ConcertSavedResult, ConcertShowList } from '@/types/concerts';

export function getNearbyShows(
  days = 90,
  limit = 60,
  signal?: AbortSignal,
  sort: 'for_you' | 'date' = 'date',
): Promise<ConcertShowList> {
  return apiRequest<ConcertShowList>(`/api/concerts/near-me?days=${days}&limit=${limit}&sort=${sort}`, { signal });
}

export function getArtistShows(target: ArtistShowsTarget, signal?: AbortSignal): Promise<ConcertShowList> {
  const params = new URLSearchParams();
  if ('name' in target) params.set('name', target.name);
  else params.set('artist_id', String(target.artistId));
  return apiRequest<ConcertShowList>(`/api/concerts/artist?${params.toString()}`, { signal });
}

export function getSavedShows(signal?: AbortSignal): Promise<ConcertShowList> {
  return apiRequest<ConcertShowList>('/api/concerts/saved', { signal });
}

export function saveShow(eventId: string): Promise<ConcertSavedResult> {
  return apiRequest<ConcertSavedResult>(`/api/concerts/saved/${encodeURIComponent(eventId)}`, { method: 'PUT' });
}

export function unsaveShow(eventId: string): Promise<ConcertSavedResult> {
  return apiRequest<ConcertSavedResult>(`/api/concerts/saved/${encodeURIComponent(eventId)}`, { method: 'DELETE' });
}

/** Downloads the single-show .ics file. Sent with the session token, so it goes through fetch rather than a bare link. */
export async function downloadShowCalendar(eventId: string): Promise<void> {
  const headers: Record<string, string> = {};
  const token = getAuthToken();
  if (token) headers['Authorization'] = `Bearer ${token}`;
  const response = await fetch(`/api/concerts/${encodeURIComponent(eventId)}/calendar.ics`, {
    headers,
    credentials: 'same-origin',
  });
  if (!response.ok) {
    throw new ApiError(`HTTP Error ${response.status}: ${response.statusText}`, response.status);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = 'show.ics';
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
