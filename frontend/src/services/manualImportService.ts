import { apiRequest } from './apiClient';
import type {
  CandidateTrack,
  FingerprintResponse,
  ManualImportCommitResponse,
  ManualImportEditionsResponse,
  ManualImportEnsureTrackRequest,
  ManualImportEnsureTrackResponse,
  ManualImportItem,
  ManualImportScanItem,
  ManualImportScanRequest,
  ManualImportSearchResponse,
} from '@/types/manualImport';

const BASE = '/api/library/manual-import';

export async function scanManualImport(
  body: ManualImportScanRequest,
  signal?: AbortSignal
): Promise<ManualImportScanItem[]> {
  const res = await apiRequest<ManualImportScanItem[] | null>(`${BASE}/scan`, { method: 'POST', body, signal });
  return res ?? [];
}

export async function getManualImportAlbumTracks(albumId: string, signal?: AbortSignal): Promise<CandidateTrack[]> {
  const res = await apiRequest<CandidateTrack[] | null>(
    `${BASE}/album-tracks?album_id=${encodeURIComponent(albumId)}`,
    { signal }
  );
  return res ?? [];
}

/** Search library albums, MusicBrainz albums, and MusicBrainz songs for the row target picker. */
export async function searchManualImportTargets(
  q: string,
  artist: string | null,
  signal?: AbortSignal
): Promise<ManualImportSearchResponse> {
  const params = new URLSearchParams({ q });
  if (artist && artist.trim()) params.set('artist', artist.trim());
  const res = await apiRequest<ManualImportSearchResponse | null>(`${BASE}/search?${params.toString()}`, { signal });
  return res ?? { hits: [], musicbrainz_unavailable: false };
}

export async function getManualImportEditions(
  releaseGroupId: string,
  albumId: string | null,
  signal?: AbortSignal
): Promise<ManualImportEditionsResponse> {
  const params = new URLSearchParams({ release_group_id: releaseGroupId });
  if (albumId) params.set('album_id', albumId);
  const res = await apiRequest<ManualImportEditionsResponse | null>(`${BASE}/editions?${params.toString()}`, { signal });
  return res ?? { current_release_id: null, editions: [] };
}

export async function getManualImportEditionTracks(
  releaseGroupId: string,
  releaseId: string,
  albumId: string | null,
  signal?: AbortSignal
): Promise<CandidateTrack[]> {
  const params = new URLSearchParams({ release_group_id: releaseGroupId, release_id: releaseId });
  if (albumId) params.set('album_id', albumId);
  const res = await apiRequest<CandidateTrack[] | null>(`${BASE}/edition-tracks?${params.toString()}`, { signal });
  return res ?? [];
}

export async function ensureManualImportTrack(
  body: ManualImportEnsureTrackRequest
): Promise<ManualImportEnsureTrackResponse> {
  return apiRequest<ManualImportEnsureTrackResponse>(`${BASE}/ensure-track`, {
    method: 'POST',
    body,
  });
}

export async function fingerprintManualImportFile(filePath: string, signal?: AbortSignal): Promise<FingerprintResponse> {
  return apiRequest<FingerprintResponse>(`${BASE}/fingerprint`, {
    method: 'POST',
    body: { file_path: filePath },
    signal,
  });
}

export async function commitManualImport(
  items: ManualImportItem[],
  downloadId?: string,
  issueId?: string
): Promise<ManualImportCommitResponse> {
  return apiRequest<ManualImportCommitResponse>(`${BASE}/commit`, {
    method: 'POST',
    body: {
      items,
      ...(downloadId ? { download_id: downloadId } : {}),
      ...(issueId ? { issue_id: issueId } : {}),
    },
  });
}
