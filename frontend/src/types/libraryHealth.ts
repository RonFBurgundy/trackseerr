import type { Narrow, Schema } from './apiSchema';
export type LibraryHealthKind = 'server_unindexed' | 'server_stale' | 'weak_match' | 'orphan_torrent' | 'cleanup_failed' | 'long_name' | 'edition_mismatch';

export type LibraryHealthFinding = Narrow<Schema<'LibraryHealthFinding'>, { kind: LibraryHealthKind; detail?: Record<string, unknown> | null }>;

export type LibraryHealthGroup = Narrow<Schema<'LibraryHealthGroup'>, { kind: LibraryHealthKind }>;

export type LibraryHealthRun = Schema<'LibraryHealthRun'>;

export type LibraryHealthMapping = Schema<'LibraryHealthMapping'>;

export type LibraryHealthServerMapping = Schema<'LibraryHealthServerMapping'>;

export type LibraryHealthServer = Schema<'LibraryHealthServer'>;

export type LibraryHealthResponse = Narrow<Schema<'LibraryHealthResponse'>, { findings: LibraryHealthFinding[]; groups: LibraryHealthGroup[] }>;

export type LibraryHealthCountResponse = Schema<'LibraryHealthCount'>;

export type LibraryHealthStarted = Schema<'LibraryHealthStarted'>;

export type LibraryHealthDismissScope = 'file' | 'folder';

export interface LibraryHealthDismissRequest {
  path: string;
  scope: LibraryHealthDismissScope;
}

export interface LibraryHealthMappingRequest {
  server_prefix: string;
  local_prefix: string;
  server_id?: string | null;
}

/** The parts of a weak_match finding's `detail` the panel renders. */
export interface WeakMatchDetail {
  track_id: string | null;
  title: string | null;
  source_name: string | null;
  strength: string | null;
  reason: string | null;
  file_title: string | null;
  file_track_number: number | null;
  file_disc_number: number | null;
  file_duration: number | null;
  track_number: number | null;
  disc_number: number | null;
  track_duration: number | null;
}

/** The parts of an edition_mismatch finding's `detail` the panel renders. */
export interface EditionMismatchDetail {
  album_id: string;
  album_title?: string;
  artist_name?: string;
  file_count?: number;
  fields?: string[];
}

/** Narrows a finding's free-form `detail` to an edition_mismatch detail, or null when it has no album id. */
export function parseEditionMismatchDetail(detail: Record<string, unknown> | null | undefined): EditionMismatchDetail | null {
  if (!detail) return null;
  const rawId = detail.album_id;
  const albumId = typeof rawId === 'string' ? rawId : typeof rawId === 'number' ? String(rawId) : '';
  if (!albumId) return null;
  const rawFields = detail.fields;
  return {
    album_id: albumId,
    album_title: typeof detail.album_title === 'string' ? detail.album_title : undefined,
    artist_name: typeof detail.artist_name === 'string' ? detail.artist_name : undefined,
    file_count: typeof detail.file_count === 'number' ? detail.file_count : undefined,
    fields: Array.isArray(rawFields) ? rawFields.filter((x): x is string => typeof x === 'string') : undefined,
  };
}

export type LibraryHealthWeeklyResponse = Schema<'LibraryHealthWeekly'>;

export type LibraryHealthShortened = Schema<'LibraryHealthShortened'>;
