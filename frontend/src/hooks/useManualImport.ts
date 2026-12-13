import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { errorMessage } from '@/services/apiClient';
import {
  commitManualImport,
  ensureManualImportTrack,
  fingerprintManualImportFile,
  getManualImportAlbumTracks,
  getManualImportEditionTracks,
  getManualImportEditions,
  scanManualImport,
} from '@/services/manualImportService';
import type {
  CandidateTrack,
  EditionTarget,
  ManualImportItem,
  ManualImportResult,
  ManualImportRow,
  ManualImportScanItem,
  ManualImportScanRequest,
  ManualImportScope,
  ManualImportSearchHit,
} from '@/types/manualImport';

export interface UseManualImportOptions {
  scope: ManualImportScope | null;
  isOpen: boolean;
  /** Called after at least one file was imported so the parent can refresh its data. */
  onImported: () => void;
}

export interface UseManualImportReturn {
  rows: ManualImportRow[];
  folderPath: string;
  setFolderPath: (value: string) => void;
  needsFolderInput: boolean;
  scanning: boolean;
  scanned: boolean;
  scanError: string | null;
  committing: boolean;
  commitError: string | null;
  downloadCleared: boolean;
  identifyingAll: boolean;
  selectedCount: number;
  /** Row keys whose chosen track is also chosen by another checked row. */
  duplicateKeys: ReadonlySet<string>;
  canCommit: boolean;
  scan: () => Promise<void>;
  toggleRow: (key: string) => void;
  selectAll: (checked: boolean) => void;
  selectTrack: (key: string, trackId: string | null) => void;
  pickTarget: (key: string, hit: ManualImportSearchHit) => Promise<void>;
  changeEdition: (key: string, releaseId: string) => Promise<void>;
  identifyRow: (key: string) => Promise<void>;
  identifyAllUnmatched: () => Promise<void>;
  commit: () => Promise<void>;
}

function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

function scopeKeyOf(scope: ManualImportScope | null): string {
  if (scope === null) return '';
  switch (scope.kind) {
    case 'folder':
      return 'folder';
    case 'download':
      return `download:${scope.downloadId}`;
    case 'album':
      return `album:${scope.albumId}`;
    case 'files':
      return `files:${scope.filePaths.join('|')}`;
  }
}

export const rowKey = (row: ManualImportRow): string => row.item.file_path;

function toRow(item: ManualImportScanItem): ManualImportRow {
  const ids = new Set(item.candidate_tracks.map((c) => c.id));
  const preferred = [item.suggested_track_id, item.matched_track_id].find((id): id is string => id != null && ids.has(id));
  const selectedTrackId = preferred ?? null;
  return {
    item,
    checked: item.match_strength !== 'none' && selectedTrackId !== null,
    selectedTrackId,
    candidates: item.candidate_tracks,
    target: null,
    identify: { phase: 'idle' },
    loadingTracks: false,
    result: null,
  };
}

function buildItem(row: ManualImportRow, track: CandidateTrack): ManualImportItem {
  return {
    source_path: row.item.file_path,
    artist_id: track.artist_id,
    artist_name: track.artist_name,
    album_id: track.album_id,
    album_title: track.album_title,
    track_id: track.id,
    track_title: track.title,
    track_number: track.track_number ?? row.item.tags.track_number ?? 1,
    disc_number: track.disc_number ?? row.item.tags.disc_number ?? 1,
    year: row.item.tags.year,
    write_tags: true,
  };
}

/** State machine for the Manual Import modal: scan, per-row track choice, fingerprinting, commit. */
export function useManualImport({ scope, isOpen, onImported }: UseManualImportOptions): UseManualImportReturn {
  const [rows, setRows] = useState<ManualImportRow[]>([]);
  const [folderPath, setFolderPath] = useState<string>('');
  const [scanning, setScanning] = useState<boolean>(false);
  const [scanned, setScanned] = useState<boolean>(false);
  const [scanError, setScanError] = useState<string | null>(null);
  const [committing, setCommitting] = useState<boolean>(false);
  const [commitError, setCommitError] = useState<string | null>(null);
  const [downloadCleared, setDownloadCleared] = useState<boolean>(false);
  const [identifyingAll, setIdentifyingAll] = useState<boolean>(false);

  const controllerRef = useRef<AbortController | null>(null);
  const rowsRef = useRef<ManualImportRow[]>([]);
  rowsRef.current = rows;
  const onImportedRef = useRef(onImported);
  onImportedRef.current = onImported;

  const needsFolderInput = scope !== null && (scope.kind === 'folder' || scope.kind === 'album');

  const patchRow = useCallback((key: string, patch: Partial<ManualImportRow>) => {
    setRows((prev) => prev.map((r) => (r.item.file_path === key ? { ...r, ...patch } : r)));
  }, []);

  const scan = useCallback(async (): Promise<void> => {
    if (!scope) return;
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const body: ManualImportScanRequest = {};
    if (scope.kind === 'download') body.download_id = scope.downloadId;
    if (scope.kind === 'album') body.album_id = scope.albumId;
    if (scope.kind === 'files') body.file_paths = scope.filePaths;
    const folder = folderPath.trim();
    if ((scope.kind === 'folder' || scope.kind === 'album') && folder) body.folder_path = folder;
    setScanning(true);
    setScanError(null);
    setCommitError(null);
    try {
      const items = await scanManualImport(body, controller.signal);
      if (controller.signal.aborted) return;
      setRows(items.map(toRow));
      setScanned(true);
    } catch (err: unknown) {
      if (isAbort(err) || controller.signal.aborted) return;
      setScanError(errorMessage(err, 'Failed to scan for audio files'));
    } finally {
      if (!controller.signal.aborted) setScanning(false);
    }
  }, [scope, folderPath]);

  // Reset on open/scope change; download scope scans immediately. Closing aborts every in-flight request.
  const scopeKey = scopeKeyOf(scope);
  const scanRef = useRef(scan);
  scanRef.current = scan;
  useEffect(() => {
    if (!isOpen || scope === null) return undefined;
    setRows([]);
    setFolderPath('');
    setScanned(false);
    setScanError(null);
    setCommitError(null);
    setDownloadCleared(false);
    setScanning(false);
    setIdentifyingAll(false);
    if (scope.kind === 'download' || scope.kind === 'files') void scanRef.current();
    return () => {
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, [isOpen, scopeKey]);

  const toggleRow = useCallback((key: string) => {
    setRows((prev) => prev.map((r) => (r.item.file_path === key && r.result?.status !== 'imported' ? { ...r, checked: !r.checked } : r)));
  }, []);

  const selectAll = useCallback((checked: boolean) => {
    setRows((prev) =>
      prev.map((r) => (r.result?.status === 'imported' ? r : { ...r, checked: checked && r.selectedTrackId !== null }))
    );
  }, []);

  const selectTrack = useCallback((key: string, trackId: string | null) => {
    setRows((prev) =>
      prev.map((r) =>
        r.item.file_path === key
          ? { ...r, selectedTrackId: trackId, checked: trackId === null ? false : r.checked || r.selectedTrackId === null }
          : r
      )
    );
  }, []);

  const pickTarget = useCallback(
    async (key: string, hit: ManualImportSearchHit): Promise<void> => {
      const controller = controllerRef.current ?? new AbortController();
      controllerRef.current = controller;
      const { signal } = controller;

      if (hit.kind === 'library_album' && !hit.release_group_id) {
        if (!hit.album_id) {
          patchRow(key, { identify: { phase: 'failed', message: 'Missing album ID' } });
          return;
        }
        patchRow(key, { loadingTracks: true, target: null });
        try {
          const tracks = await getManualImportAlbumTracks(hit.album_id, signal);
          if (signal.aborted) return;
          patchRow(key, { candidates: tracks, selectedTrackId: null, checked: false, loadingTracks: false });
        } catch (err: unknown) {
          if (isAbort(err) || signal.aborted) return;
          patchRow(key, {
            loadingTracks: false,
            identify: { phase: 'failed', message: errorMessage(err, 'Failed to load album tracks') },
          });
        }
        return;
      }

      const releaseGroupId = hit.release_group_id;
      if (!releaseGroupId) {
        patchRow(key, { identify: { phase: 'failed', message: 'Missing MusicBrainz release group ID' } });
        return;
      }

      const albumId = hit.album_id ?? null;
      const target: EditionTarget = {
        releaseGroup: {
          id: releaseGroupId,
          title: hit.kind === 'mb_song' ? (hit.album_title ?? hit.title ?? '') : (hit.title ?? ''),
          primary_type: hit.primary_type ?? null,
          secondary_types: hit.secondary_types ?? [],
          first_release_date: hit.first_release_date ?? null,
          is_various: Boolean(hit.is_various),
        },
        albumId,
        artistMbid: hit.artist_mbid ?? null,
        artistName: hit.artist_name ?? 'Unknown Artist',
        editions: [],
        releaseId: null,
        loadingEditions: true,
      };
      patchRow(key, { target, loadingTracks: true });

      try {
        const { current_release_id, editions } = await getManualImportEditions(releaseGroupId, albumId, signal);
        if (signal.aborted) return;
        const initialReleaseId = current_release_id ?? editions[0]?.release_id ?? null;
        const loadedTarget: EditionTarget = {
          ...target,
          editions,
          releaseId: initialReleaseId,
          loadingEditions: false,
        };
        patchRow(key, { target: loadedTarget });

        if (hit.kind === 'mb_song') {
          const toCheck = editions.slice(0, 6);
          let firstTracks: CandidateTrack[] = [];
          let matchedReleaseId: string | null = null;
          let matchedTracks: CandidateTrack[] = [];
          let matchedTrackId: string | null = null;

          for (let i = 0; i < toCheck.length; i += 1) {
            if (signal.aborted) return;
            const ed = toCheck[i];
            const tracks = await getManualImportEditionTracks(releaseGroupId, ed.release_id, albumId, signal);
            if (signal.aborted) return;
            if (i === 0) firstTracks = tracks;
            const match = hit.recording_id
              ? tracks.find((c) => c.mb_recording_id === hit.recording_id)
              : undefined;
            if (match) {
              matchedReleaseId = ed.release_id;
              matchedTracks = tracks;
              matchedTrackId = match.id;
              break;
            }
          }

          if (matchedTrackId !== null && matchedReleaseId !== null) {
            patchRow(key, {
              target: { ...loadedTarget, releaseId: matchedReleaseId },
              candidates: matchedTracks,
              selectedTrackId: matchedTrackId,
              checked: true,
              loadingTracks: false,
            });
          } else {
            patchRow(key, {
              target: { ...loadedTarget, releaseId: editions[0]?.release_id ?? null },
              candidates: firstTracks,
              selectedTrackId: null,
              checked: false,
              loadingTracks: false,
            });
          }
          return;
        }

        const tracks = initialReleaseId
          ? await getManualImportEditionTracks(releaseGroupId, initialReleaseId, albumId, signal)
          : albumId
            ? await getManualImportAlbumTracks(albumId, signal)
            : [];
        if (signal.aborted) return;
        patchRow(key, { candidates: tracks, selectedTrackId: null, checked: false, loadingTracks: false });
      } catch (err: unknown) {
        if (isAbort(err) || signal.aborted) return;
        setRows((prev) =>
          prev.map((r) =>
            r.item.file_path === key
              ? {
                  ...r,
                  loadingTracks: false,
                  target: r.target ? { ...r.target, loadingEditions: false } : null,
                  identify: { phase: 'failed', message: errorMessage(err, 'Failed to load album tracks') },
                }
              : r
          )
        );
      }
    },
    [patchRow]
  );

  const changeEdition = useCallback(
    async (key: string, releaseId: string): Promise<void> => {
      const target = rowsRef.current.find((r) => r.item.file_path === key)?.target;
      if (!target) return;
      const controller = controllerRef.current ?? new AbortController();
      controllerRef.current = controller;
      const { signal } = controller;

      patchRow(key, { loadingTracks: true, target: { ...target, releaseId } });
      try {
        const tracks = await getManualImportEditionTracks(target.releaseGroup.id, releaseId, target.albumId, signal);
        if (signal.aborted) return;
        patchRow(key, { candidates: tracks, selectedTrackId: null, checked: false, loadingTracks: false });
      } catch (err: unknown) {
        if (isAbort(err) || signal.aborted) return;
        patchRow(key, {
          loadingTracks: false,
          identify: { phase: 'failed', message: errorMessage(err, 'Failed to load edition tracks') },
        });
      }
    },
    [patchRow]
  );

  const identifyOne = useCallback(
    async (key: string, signal: AbortSignal): Promise<void> => {
      patchRow(key, { identify: { phase: 'running' } });
      try {
        const res = await fingerprintManualImportFile(key, signal);
        if (signal.aborted) return;
        if (!res.success) {
          patchRow(key, { identify: { phase: 'failed', message: res.message } });
          return;
        }
        const { fingerprint, library_track: lib } = res;
        const label = `${fingerprint.title ?? 'Unknown title'} — ${fingerprint.artist ?? 'Unknown artist'} · ${Math.round(fingerprint.score * 100)}%`;
        let candidates = rowsRef.current.find((r) => r.item.file_path === key)?.candidates ?? [];
        let selected: string | null = null;
        if (lib) {
          selected = candidates.some((c) => c.id === lib.id) ? lib.id : null;
          if (selected === null && lib.album_id) {
            const loaded = await getManualImportAlbumTracks(lib.album_id, signal);
            if (signal.aborted) return;
            if (loaded.some((c) => c.id === lib.id)) {
              candidates = loaded;
              selected = lib.id;
            }
          }
        }
        patchRow(key, {
          identify: { phase: 'done', message: label },
          candidates,
          ...(selected !== null ? { selectedTrackId: selected, checked: true } : {}),
        });
      } catch (err: unknown) {
        if (isAbort(err) || signal.aborted) return;
        patchRow(key, { identify: { phase: 'failed', message: errorMessage(err, 'Fingerprint lookup failed') } });
      }
    },
    [patchRow]
  );

  const identifyRow = useCallback(
    async (key: string): Promise<void> => {
      const signal = controllerRef.current?.signal ?? new AbortController().signal;
      await identifyOne(key, signal);
    },
    [identifyOne]
  );

  const identifyAllUnmatched = useCallback(async (): Promise<void> => {
    const controller = controllerRef.current ?? new AbortController();
    controllerRef.current = controller;
    const keys = rowsRef.current
      .filter((r) => r.result?.status !== 'imported' && (r.item.match_strength === 'none' || r.item.match_strength === 'weak'))
      .map((r) => r.item.file_path);
    setIdentifyingAll(true);
    try {
      for (const key of keys) {
        if (controller.signal.aborted) break;
        await identifyOne(key, controller.signal);
      }
    } finally {
      setIdentifyingAll(false);
    }
  }, [identifyOne]);

  const chosen = useMemo(
    () =>
      rows
        .filter((r) => r.checked && r.selectedTrackId !== null && r.result?.status !== 'imported')
        .map((r) => ({ row: r, track: r.candidates.find((c) => c.id === r.selectedTrackId) }))
        .filter((e): e is { row: ManualImportRow; track: CandidateTrack } => e.track !== undefined),
    [rows]
  );

  const duplicateKeys = useMemo<ReadonlySet<string>>(() => {
    const byTrack = new Map<string, string[]>();
    for (const { row, track } of chosen) {
      byTrack.set(track.id, [...(byTrack.get(track.id) ?? []), row.item.file_path]);
    }
    const dupes = new Set<string>();
    for (const keys of byTrack.values()) if (keys.length > 1) keys.forEach((k) => dupes.add(k));
    return dupes;
  }, [chosen]);

  const canCommit = chosen.length > 0 && duplicateKeys.size === 0 && !committing && !scanning;

  const commit = useCallback(async (): Promise<void> => {
    if (!scope || chosen.length === 0 || duplicateKeys.size > 0) return;
    setCommitting(true);
    setCommitError(null);
    try {
      const ready: { row: ManualImportRow; track: CandidateTrack }[] = [];
      for (const { row, track } of chosen) {
        if (!track.id.startsWith('mb:')) {
          ready.push({ row, track });
          continue;
        }
        const target = row.target;
        if (!target || !target.releaseId || !track.mb_recording_id) {
          const failResult: ManualImportResult = {
            status: 'failed',
            source_path: row.item.file_path,
            error: 'Missing MusicBrainz edition or recording details',
          };
          patchRow(row.item.file_path, { result: failResult, checked: true });
          continue;
        }
        try {
          const ensured = await ensureManualImportTrack({
            release_group: target.releaseGroup,
            release_id: target.releaseId,
            recording_id: track.mb_recording_id,
            artist_mbid: target.artistMbid,
            artist_name: target.artistName,
          });
          const resolvedTrack = ensured.track;
          setRows((prev) =>
            prev.map((r) => {
              if (r.item.file_path === row.item.file_path) {
                return {
                  ...r,
                  selectedTrackId: resolvedTrack.id,
                  candidates: r.candidates.map((c) => (c.id === track.id ? resolvedTrack : c)),
                  target: r.target ? { ...r.target, albumId: ensured.album_id } : null,
                };
              }
              if (r.target && r.target.releaseGroup.id === target.releaseGroup.id) {
                return {
                  ...r,
                  target: { ...r.target, albumId: ensured.album_id },
                };
              }
              return r;
            })
          );
          ready.push({ row, track: resolvedTrack });
        } catch (err: unknown) {
          const failResult: ManualImportResult = {
            status: 'failed',
            source_path: row.item.file_path,
            error: errorMessage(err, 'Failed to add track to library'),
          };
          patchRow(row.item.file_path, { result: failResult, checked: true });
        }
      }

      if (ready.length === 0) return;

      const items = ready.map(({ row, track }) => buildItem(row, track));
      const res = await commitManualImport(
        items,
        scope.kind === 'download' ? scope.downloadId : undefined,
        scope.kind === 'album' ? scope.issueId : undefined
      );
      const byPath = new Map(res.results.map((r) => [r.source_path ?? '', r]));
      setRows((prev) =>
        prev.map((r) => {
          const idx = items.findIndex((i) => i.source_path === r.item.file_path);
          if (idx === -1) return r;
          const result = byPath.get(r.item.file_path) ?? res.results[idx] ?? null;
          return result ? { ...r, result, checked: result.status === 'failed' } : r;
        })
      );
      setDownloadCleared(res.download_cleared);
      if (res.imported_count > 0) onImportedRef.current();
    } catch (err: unknown) {
      setCommitError(errorMessage(err, 'Import failed'));
    } finally {
      setCommitting(false);
    }
  }, [scope, chosen, duplicateKeys, patchRow]);

  return {
    rows,
    folderPath,
    setFolderPath,
    needsFolderInput,
    scanning,
    scanned,
    scanError,
    committing,
    commitError,
    downloadCleared,
    identifyingAll,
    selectedCount: chosen.length,
    duplicateKeys,
    canCommit,
    scan,
    toggleRow,
    selectAll,
    selectTrack,
    pickTarget,
    changeEdition,
    identifyRow,
    identifyAllUnmatched,
    commit,
  };
}
