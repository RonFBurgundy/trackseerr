import React, { useRef, useState } from 'react';
import { Loader2, Upload } from 'lucide-react';
import { SelectionCheckbox, StatusMessage, TapeDeckButton } from '@/components/ui';
import { useSpotifyHistoryImport } from '@/hooks/useSpotifyHistoryImport';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';

export interface SpotifyHistoryImportProps {
  /** Prefix for DOM ids so the component can appear twice on one page. */
  idPrefix: string;
  /** The checkbox for adding the plays to the user's own ListenBrainz shows only when this is true. */
  listenBrainzConnected: boolean;
}

function progressText(p: SpotifyHistoryProgress): string {
  const parts: string[] = [`${p.imported.toLocaleString()} added`];
  if (p.sent_to_listenbrainz > 0) parts.push(`${p.sent_to_listenbrainz.toLocaleString()} sent to ListenBrainz`);
  if (p.duplicates > 0) parts.push(`${p.duplicates.toLocaleString()} already here`);
  if (p.skipped_short > 0) parts.push(`${p.skipped_short.toLocaleString()} skipped as too short`);
  if (p.status === 'queued') return 'Waiting for another import to finish.';
  if (p.status === 'running') return `Importing. ${parts.join(', ')}.`;
  return `${p.status === 'failed' ? 'Stopped' : 'Done'}. ${parts.join(', ')}.`;
}

/** Upload a Spotify history download so recommendations can start from what the user already listened to. */
export const SpotifyHistoryImport: React.FC<SpotifyHistoryImportProps> = ({ idPrefix, listenBrainzConnected }) => {
  const imp = useSpotifyHistoryImport();
  const fileRef = useRef<HTMLInputElement>(null);
  const [sendToLb, setSendToLb] = useState<boolean>(false);
  const [bigFile, setBigFile] = useState<boolean>(false);
  const p = imp.progress;

  return (
    <div className="space-y-3">
      <div className="text-xs uppercase font-mono tracking-wider text-neutral-400">Bring your Spotify history</div>
      <p className="text-xs text-neutral-400">
        Download your listening history from Spotify&apos;s privacy page, then upload the file here. No Spotify login.
      </p>
      {imp.error && <StatusMessage variant="error">{imp.error}</StatusMessage>}
      {listenBrainzConnected && (
        <div className="flex items-center gap-2">
          <SelectionCheckbox
            inline
            id={`${idPrefix}-spotify-history-to-lb`}
            name="spotify-history-to-listenbrainz"
            label="Also add these to my ListenBrainz"
            checked={sendToLb}
            disabled={imp.busy}
            onChange={() => setSendToLb((v) => !v)}
          />
          <span className="text-sm text-neutral-300">Also add these to my ListenBrainz</span>
        </div>
      )}
      <input
        ref={fileRef}
        id={`${idPrefix}-spotify-history-file`}
        name="spotify-history-file"
        aria-label="Spotify history file"
        type="file"
        accept=".json,.zip,application/json,application/zip"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) setBigFile(file.size > 1024 * 1024);
          if (file) void imp.upload(file, listenBrainzConnected && sendToLb);
          e.target.value = '';
        }}
      />
      {bigFile && (
        <p className="text-xs text-neutral-500">
          Large files may not upload through the internet-facing site. If this one fails, upload the individual JSON files from the zip one at a time.
        </p>
      )}
      <TapeDeckButton
        size="sm"
        variant="amber"
        disabled={imp.busy}
        className="w-full sm:w-auto"
        icon={imp.busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Upload className="h-4 w-4" />}
        onClick={() => fileRef.current?.click()}
      >
        {imp.busy ? 'Importing' : 'Upload history'}
      </TapeDeckButton>
      <p className="text-xs text-neutral-500">
        ListenBrainz can also record new Spotify listening for you: connect Spotify in your ListenBrainz settings.
      </p>
      {p && (
        <div className="text-xs font-mono text-neutral-300" role="status">
          {progressText(p)}
          {p.message ? ` ${p.message}` : ''}
        </div>
      )}
    </div>
  );
};
