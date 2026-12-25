import { useCallback, useState } from 'react';
import { errorMessage } from '@/services/apiClient';
import { getSpotifyHistoryJob, uploadSpotifyHistory } from '@/services/spotifyHistoryService';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';
import { usePolling } from './usePolling';

export interface UseSpotifyHistoryImportReturn {
  /** True from the upload until the job reports it is finished. */
  busy: boolean;
  error: string | null;
  progress: SpotifyHistoryProgress | null;
  upload: (file: File, sendToListenBrainz: boolean) => Promise<void>;
}

const POLL_MS = 1500;

/** Uploads a Spotify history download and follows its background import until it finishes. */
export function useSpotifyHistoryImport(): UseSpotifyHistoryImportReturn {
  const [jobId, setJobId] = useState<string | null>(null);
  const [uploading, setUploading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState<SpotifyHistoryProgress | null>(null);

  const upload = useCallback(async (file: File, sendToListenBrainz: boolean): Promise<void> => {
    setUploading(true);
    setError(null);
    setProgress(null);
    try {
      const job = await uploadSpotifyHistory(file, sendToListenBrainz);
      setJobId(job.job_id);
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not upload the file'));
    } finally {
      setUploading(false);
    }
  }, []);

  const running = jobId !== null && progress?.status !== 'completed' && progress?.status !== 'failed';

  const poll = useCallback((): void => {
    if (jobId === null) return;
    getSpotifyHistoryJob(jobId)
      .then((next) => {
        setProgress(next);
        if (next.status === 'completed' || next.status === 'failed') setJobId(null);
      })
      .catch((err: unknown) => {
        setError(errorMessage(err, 'Could not check the import'));
        setJobId(null);
      });
  }, [jobId]);

  usePolling(poll, POLL_MS, running);

  return { busy: uploading || running, error, progress, upload };
}
