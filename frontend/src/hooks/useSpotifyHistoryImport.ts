import { useCallback, useEffect, useRef, useState } from 'react';
import { batchPlays, HistoryParseError, parseHistoryFile } from '@/lib/spotifyHistoryParse';
import type { CompactPlay, ParseProgress } from '@/lib/spotifyHistoryParse';
import { ApiError, errorMessage } from '@/services/apiClient';
import {
  abortSpotifyHistoryJob,
  createSpotifyHistoryJob,
  finishSpotifyHistoryJob,
  getSpotifyHistoryJob,
  sendSpotifyPlays,
} from '@/services/spotifyHistoryService';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';
import { usePolling } from './usePolling';

export type SpotifyImportStage = 'idle' | 'reading' | 'sending' | 'finishing' | 'following';

export interface UseSpotifyHistoryImportReturn {
  /** True from picking the file until the import is finished. */
  busy: boolean;
  stage: SpotifyImportStage;
  error: string | null;
  /** Files read and plays found while the file is read on this device. */
  reading: ParseProgress | null;
  /** Plays accepted by the server so far out of plays found. */
  sent: number;
  total: number;
  /** Plays skipped on this device as shorter than 30 seconds. */
  skippedShort: number;
  /** Plays the server refused as unusable. */
  rejected: number;
  progress: SpotifyHistoryProgress | null;
  upload: (file: File, sendToListenBrainz: boolean) => Promise<void>;
}

const POLL_MS = 1500;
const BATCH_TRIES = 3;
const RETRY_BASE_MS = 1000;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

function retryable(err: unknown): boolean {
  if (err instanceof ApiError) return err.status >= 500 || err.status === 429;
  return err instanceof TypeError; // a dropped connection
}

/** Sends one batch, retrying a failed attempt up to three times with a growing pause. */
async function sendBatch(jobId: string, plays: CompactPlay[], batchNo: number): Promise<number> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      const result = await sendSpotifyPlays(jobId, plays, batchNo);
      return result.rejected;
    } catch (err: unknown) {
      if (attempt >= BATCH_TRIES || !retryable(err)) throw err;
      await sleep(RETRY_BASE_MS * 2 ** (attempt - 1));
    }
  }
}

/** Reads a Spotify or YouTube Music history download on this device, sends the plays in small batches and follows the finish. */
export function useSpotifyHistoryImport(): UseSpotifyHistoryImportReturn {
  const [stage, setStage] = useState<SpotifyImportStage>('idle');
  const [jobId, setJobId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reading, setReading] = useState<ParseProgress | null>(null);
  const [sent, setSent] = useState<number>(0);
  const [total, setTotal] = useState<number>(0);
  const [skippedShort, setSkippedShort] = useState<number>(0);
  const [rejected, setRejected] = useState<number>(0);
  const [progress, setProgress] = useState<SpotifyHistoryProgress | null>(null);
  // The job whose plays are still being sent; cancelled if sending fails or the page goes away.
  const sendingJob = useRef<string | null>(null);

  useEffect(
    () => () => {
      if (sendingJob.current !== null) void abortSpotifyHistoryJob(sendingJob.current);
    },
    []
  );

  const upload = useCallback(async (file: File, sendToListenBrainz: boolean): Promise<void> => {
    setError(null);
    setProgress(null);
    setReading(null);
    setSent(0);
    setTotal(0);
    setSkippedShort(0);
    setRejected(0);
    setStage('reading');
    try {
      const parsed = await parseHistoryFile(file, setReading);
      setTotal(parsed.plays.length);
      setSkippedShort(parsed.skippedShort);
      if (parsed.plays.length === 0) {
        throw new HistoryParseError(
          parsed.service === 'ytmusic'
            ? 'No YouTube Music plays were found in that file.'
            : 'No plays of 30 seconds or longer were found in that file.'
        );
      }
      setStage('sending');
      const job = await createSpotifyHistoryJob(sendToListenBrainz, parsed.plays.length, parsed.service);
      sendingJob.current = job.job_id;
      let done = 0;
      let refused = 0;
      let batchNo = 0;
      for (const batch of batchPlays(parsed.plays)) {
        refused += await sendBatch(job.job_id, batch, batchNo);
        batchNo += 1;
        done += batch.length;
        setSent(done);
        setRejected(refused);
      }
      setStage('finishing');
      sendingJob.current = null;
      const finished = await finishSpotifyHistoryJob(job.job_id);
      setProgress(finished);
      if (finished.status === 'completed' || finished.status === 'failed') {
        setStage('idle');
      } else {
        setJobId(job.job_id);
        setStage('following');
      }
    } catch (err: unknown) {
      if (sendingJob.current !== null) {
        void abortSpotifyHistoryJob(sendingJob.current);
        sendingJob.current = null;
      }
      setError(err instanceof HistoryParseError ? err.message : errorMessage(err, 'Could not import the file'));
      setStage('idle');
    }
  }, []);

  const poll = useCallback((): void => {
    if (jobId === null) return;
    getSpotifyHistoryJob(jobId)
      .then((next) => {
        setProgress(next);
        if (next.status === 'completed' || next.status === 'failed') {
          setJobId(null);
          setStage('idle');
        }
      })
      .catch((err: unknown) => {
        setError(errorMessage(err, 'Could not check the import'));
        setJobId(null);
        setStage('idle');
      });
  }, [jobId]);

  usePolling(poll, POLL_MS, stage === 'following' && jobId !== null);

  return { busy: stage !== 'idle', stage, error, reading, sent, total, skippedShort, rejected, progress, upload };
}
