import React, { useRef, useState } from 'react';
import { Loader2, Upload } from 'lucide-react';
import { ProgressMeter } from '@/components/lists';
import { SelectionCheckbox, StatusMessage, TapeDeckButton } from '@/components/ui';
import { useSpotifyHistoryImport } from '@/hooks/useSpotifyHistoryImport';
import type { SpotifyHistoryProgress } from '@/types/spotifyHistory';

const n = (v: number): string => v.toLocaleString();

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
  if (p.status === 'queued') return 'Waiting for another import to finish.';
  if (p.status === 'running') return `Importing. ${parts.join(', ')}.`;
  return `${p.status === 'failed' ? 'Stopped' : 'Done'}. ${parts.join(', ')}.`;
}

/** Upload a Spotify history download so recommendations can start from what the user already listened to. */
export const SpotifyHistoryImport: React.FC<SpotifyHistoryImportProps> = ({ idPrefix, listenBrainzConnected }) => {
  const imp = useSpotifyHistoryImport();
  const fileRef = useRef<HTMLInputElement>(null);
  const [sendToLb, setSendToLb] = useState<boolean>(false);
  const p = imp.progress;

  return (
    <div className="space-y-3">
      <div className="text-xs uppercase font-mono tracking-wider text-neutral-400">Bring your Spotify or YouTube Music history</div>
      <p className="text-xs text-neutral-400">
        Spotify: download your listening history from Spotify&apos;s privacy page, then pick the ZIP (or a JSON file) here.
        It is read on this device and only the plays are sent. No Spotify login.
      </p>
      <p className="text-xs text-neutral-400">
        YouTube Music: on takeout.google.com pick only YouTube and YouTube Music &rarr; history, and set History to JSON
        under Multiple formats. Then pick the ZIP Google sends you.
      </p>
      <p className="text-xs text-neutral-500">
        YouTube Music doesn&apos;t record how long a song played, so skips count as listens.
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
        aria-label="History file"
        type="file"
        accept=".zip,.json,application/zip,application/json"
        className="hidden"
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void imp.upload(file, listenBrainzConnected && sendToLb);
          e.target.value = '';
        }}
      />
      <TapeDeckButton
        size="sm"
        variant="amber"
        disabled={imp.busy}
        className="w-full sm:w-auto"
        icon={imp.busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Upload className="h-4 w-4" />}
        onClick={() => fileRef.current?.click()}
      >
        {imp.busy ? 'Importing' : 'Choose history file'}
      </TapeDeckButton>
      <p className="text-xs text-neutral-500">
        ListenBrainz can also record new Spotify listening for you: connect Spotify in your ListenBrainz settings.
      </p>
      {imp.stage === 'reading' && imp.reading && (
        <div className="text-xs font-mono text-neutral-300" role="status">
          Reading. {n(imp.reading.filesRead)} {imp.reading.filesRead === 1 ? 'file' : 'files'}, {n(imp.reading.playsFound)} plays found{imp.reading.service === 'ytmusic' ? ' (YouTube Music)' : ''}.
        </div>
      )}
      {imp.stage === 'reading' && !imp.reading && (
        <div className="text-xs font-mono text-neutral-300" role="status">Reading the file on this device.</div>
      )}
      {(imp.stage === 'sending' || imp.stage === 'finishing') && (
        <div className="space-y-1" role="status">
          <ProgressMeter value={imp.total > 0 ? imp.sent / imp.total : 0} />
          <div className="text-xs font-mono text-neutral-300">
            {imp.stage === 'finishing'
              ? 'Finishing up.'
              : `Sending. ${n(imp.sent)} of ${n(imp.total)} plays.`}
            {imp.skippedShort > 0 ? ` ${n(imp.skippedShort)} skipped as too short.` : ''}
            {imp.rejected > 0 ? ` ${n(imp.rejected)} could not be used.` : ''}
          </div>
        </div>
      )}
      {p && (
        <div className="text-xs font-mono text-neutral-300" role="status">
          {progressText(p)}
          {imp.rejected > 0 ? ` ${n(imp.rejected)} could not be used.` : ''}
          {p.message ? ` ${p.message}` : ''}
        </div>
      )}
    </div>
  );
};
