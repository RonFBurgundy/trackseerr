import type { Schema } from '@/types/apiSchema';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';
import { ApiError, apiRequest, getAuthToken } from './apiClient';

export const TOO_BIG_MESSAGE =
  'This file is too big to upload through the internet-facing site. Upload the individual JSON files from the zip one at a time, or ask your admin to import it on your home network.';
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
    if (response.status === 413) {
      throw new ApiError(TOO_BIG_MESSAGE, 413);
    }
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
