import { useCallback, useEffect, useState } from 'react';
import type { AlbumEdition, AlbumEditionPreview } from '@/types/models';
import { errorMessage } from '@/services/apiClient';
import { applyAlbumEdition, getAlbumEditions, previewAlbumEdition } from '@/services/libraryService';

export interface UseAlbumEditionsReturn {
  loading: boolean;
  error: string | null;
  editions: AlbumEdition[];
  pinned: boolean;
  currentReleaseId: string | null;
  musicbrainzUnavailable: boolean;
  selectedReleaseId: string | null;
  setSelectedReleaseId: (releaseId: string) => void;
  preview: AlbumEditionPreview | null;
  previewLoading: boolean;
  previewError: string | null;
  applying: boolean;
  apply: () => Promise<Record<string, number> | null>;
}

function isAbort(err: unknown): boolean {
  return err instanceof DOMException && err.name === 'AbortError';
}

/** Loads MusicBrainz editions for an album, previews tracklist changes for the selected edition, and applies the switch. */
export function useAlbumEditions(albumId: string | number | null): UseAlbumEditionsReturn {
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [editions, setEditions] = useState<AlbumEdition[]>([]);
  const [pinned, setPinned] = useState<boolean>(false);
  const [currentReleaseId, setCurrentReleaseId] = useState<string | null>(null);
  const [musicbrainzUnavailable, setMusicbrainzUnavailable] = useState<boolean>(false);
  const [selectedReleaseId, setSelectedReleaseId] = useState<string | null>(null);
  const [preview, setPreview] = useState<AlbumEditionPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [applying, setApplying] = useState<boolean>(false);

  useEffect(() => {
    setError(null);
    setPreview(null);
    setPreviewError(null);
    setSelectedReleaseId(null);

    if (albumId === null) {
      setEditions([]);
      setPinned(false);
      setCurrentReleaseId(null);
      setMusicbrainzUnavailable(false);
      setLoading(false);
      return undefined;
    }

    const controller = new AbortController();
    setLoading(true);
    getAlbumEditions(albumId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const list = res.editions ?? [];
        setEditions(list);
        setPinned(res.pinned);
        setCurrentReleaseId(res.current_release_id ?? null);
        setMusicbrainzUnavailable(res.musicbrainz_unavailable);
        const firstNonCurrent = list.find((e) => !e.is_current);
        const defaultId =
          firstNonCurrent?.release_id ??
          list.find((e) => e.is_current)?.release_id ??
          list[0]?.release_id ??
          null;
        setSelectedReleaseId(defaultId);
      })
      .catch((err: unknown) => {
        if (isAbort(err) || controller.signal.aborted) return;
        setError(errorMessage(err, 'Failed to load album editions'));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [albumId]);

  useEffect(() => {
    setPreviewError(null);
    if (albumId === null || !selectedReleaseId) {
      setPreview(null);
      setPreviewLoading(false);
      return undefined;
    }

    const controller = new AbortController();
    setPreviewLoading(true);
    previewAlbumEdition(albumId, selectedReleaseId, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setPreview(data);
      })
      .catch((err: unknown) => {
        if (isAbort(err) || controller.signal.aborted) return;
        setPreview(null);
        setPreviewError(errorMessage(err, 'Failed to load edition preview'));
      })
      .finally(() => {
        if (!controller.signal.aborted) setPreviewLoading(false);
      });

    return () => controller.abort();
  }, [albumId, selectedReleaseId]);

  const apply = useCallback(async (): Promise<Record<string, number> | null> => {
    if (albumId === null || !selectedReleaseId) return null;
    setApplying(true);
    try {
      const res = await applyAlbumEdition(albumId, selectedReleaseId);
      return res.summary ?? {};
    } finally {
      setApplying(false);
    }
  }, [albumId, selectedReleaseId]);

  return {
    loading,
    error,
    editions,
    pinned,
    currentReleaseId,
    musicbrainzUnavailable,
    selectedReleaseId,
    setSelectedReleaseId,
    preview,
    previewLoading,
    previewError,
    applying,
    apply,
  };
}
