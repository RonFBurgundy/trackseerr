import type { Schema } from '@/types/apiSchema';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';
import { ApiError, apiRequest } from './apiClient';
import type { CompactPlay, HistoryService } from '@/lib/spotifyHistoryParse';

export const TOO_BIG_MESSAGE =
  'The server refused that batch as too large. Try again, or ask your admin to import the file on your home network.';
const BASE = '/api/account/spotify-history';

/** Starts an import whose plays this device parsed and will send in small batches. */
export async function createSpotifyHistoryJob(
  sendToListenBrainz: boolean,
  totalPlays: number,
  service: HistoryService = 'spotify'
): Promise<Schema<'SpotifyHistoryJob'>> {
  return apiRequest<Schema<'SpotifyHistoryJob'>>(`${BASE}/jobs`, {
    method: 'POST',
    body: { send_to_listenbrainz: sendToListenBrainz, total_plays: totalPlays, service },
  });
}

/** Sends one batch of plays (the JSON body must stay well under 1 MiB). */
export async function sendSpotifyPlays(
  jobId: string,
  plays: CompactPlay[],
  batchNo: number
): Promise<Schema<'SpotifyPlaysResult'>> {
  try {
    return await apiRequest<Schema<'SpotifyPlaysResult'>>(`${BASE}/jobs/${encodeURIComponent(jobId)}/plays`, {
      method: 'POST',
      body: { plays, batch_no: batchNo },
    });
  } catch (err: unknown) {
    if (err instanceof ApiError && err.status === 413) throw new ApiError(TOO_BIG_MESSAGE, 413);
    throw err;
  }
}

/** Tells the server every batch is in so it can refresh Discover and finish. */
export async function finishSpotifyHistoryJob(jobId: string): Promise<SpotifyHistoryProgress> {
  return apiRequest<SpotifyHistoryProgress>(`${BASE}/jobs/${encodeURIComponent(jobId)}/finish`, { method: 'POST' });
}

export async function getSpotifyHistoryJob(jobId: string): Promise<SpotifyHistoryProgress> {
  return apiRequest<SpotifyHistoryProgress>(`${BASE}/${encodeURIComponent(jobId)}`);
}

/** Best-effort cancel of an import that will not finish (the page may be closing, so the call outlives it). */
export async function abortSpotifyHistoryJob(jobId: string): Promise<void> {
  try {
    await apiRequest<SpotifyHistoryProgress>(`${BASE}/jobs/${encodeURIComponent(jobId)}/abort`, {
      method: 'POST',
      keepalive: true,
    });
  } catch {
    // Nothing more to do: a job that is never cancelled is replaced by the next import.
  }
}
