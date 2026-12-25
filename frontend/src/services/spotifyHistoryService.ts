import type { Schema } from '@/types/apiSchema';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';
import { ApiError, apiRequest, getAuthToken } from './apiClient';

const BASE = '/api/account/spotify-history';

/** Uploads the raw Spotify history file (JSON or the ZIP Spotify sends) as the request body; the job runs server-side. */
export async function uploadSpotifyHistory(
  file: File,
  sendToListenBrainz: boolean
): Promise<Schema<'SpotifyHistoryJob'>> {
  const headers: Record<string, string> = {
    Accept: 'application/json',
    'Content-Type': file.name.toLowerCase().endsWith('.zip') ? 'application/zip' : 'application/json',
  };
  const token = getAuthToken();
  if (token) headers['Authorization'] = `Bearer ${token}`;
  const response = await fetch(`${BASE}?send_to_listenbrainz=${sendToListenBrainz ? 'true' : 'false'}`, { method: 'POST', headers, body: file, credentials: 'same-origin' });
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = (data as { detail?: unknown } | null)?.detail;
    throw new ApiError(
      typeof detail === 'string' ? detail : `HTTP Error ${response.status}: ${response.statusText}`,
      response.status
    );
  }
  return data as Schema<'SpotifyHistoryJob'>;
}

export async function getSpotifyHistoryJob(jobId: string): Promise<SpotifyHistoryProgress> {
  return apiRequest<SpotifyHistoryProgress>(`${BASE}/${encodeURIComponent(jobId)}`);
}
