import React, { useEffect, useState } from 'react';
import { Check, Loader2 } from 'lucide-react';
import { StatusMessage, TapeDeckButton } from '@/components/ui';
import { useScrobbling } from '@/hooks/useScrobbling';
import { SpotifyHistoryImport } from '@/components/scrobbling/SpotifyHistoryImport';

export interface ListenBrainzStepProps {
  /** Reports whether ListenBrainz is connected, so the modal footer can say Done instead of Skip. */
  onConnectedChange: (connected: boolean) => void;
}

const inputClass =
  'w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d]';

/** Onboarding step: connect (or confirm) the signed-in user's own ListenBrainz account. */
export const ListenBrainzStep: React.FC<ListenBrainzStepProps> = ({ onConnectedChange }) => {
  const s = useScrobbling(false);
  const [token, setToken] = useState<string>('');
  const connected = s.config?.listenbrainz_connected ?? false;

  useEffect(() => {
    onConnectedChange(connected);
  }, [connected, onConnectedChange]);

  const handleSave = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    if (!token.trim()) return;
    if (await s.saveListenBrainzToken(token)) setToken('');
  };

  if (s.isLoading && !s.config) {
    return (
      <div className="flex items-center gap-2 text-xs font-mono text-[var(--text-muted)]">
        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
        Loading
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <p className="text-sm text-neutral-300">Connecting ListenBrainz makes your recommendations much better.</p>
      {s.notice?.kind === 'error' && <StatusMessage variant="error">{s.notice.message}</StatusMessage>}
      {connected ? (
        <p className="flex items-center gap-2 text-sm text-white">
          <Check className="h-4 w-4 text-emerald-400" aria-hidden="true" />
          <span>
            Connected as{' '}
            <span className="font-mono text-[#e5a00d]">{s.config?.listenbrainz_username ?? 'unknown'}</span>
          </span>
        </p>
      ) : (
        <form onSubmit={(e) => void handleSave(e)} className="space-y-2">
          <label
            htmlFor="onboarding-lb-token"
            className="block text-xs uppercase font-mono tracking-wider text-neutral-300"
          >
            ListenBrainz user token
          </label>
          <div className="flex flex-col gap-2 sm:flex-row">
            <input
              id="onboarding-lb-token"
              name="listenbrainz-token"
              type="password"
              autoComplete="off"
              value={token}
              onChange={(e) => setToken(e.target.value)}
              placeholder="Paste your token"
              className={inputClass}
            />
            <TapeDeckButton type="submit" size="sm" variant="amber" disabled={s.isSaving || !token.trim()}>
              Save
            </TapeDeckButton>
          </div>
          <a
            href="https://listenbrainz.org/settings/"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-block text-xs text-[#e5a00d] hover:underline"
          >
            Get your token
          </a>
        </form>
      )}
      <SpotifyHistoryImport idPrefix="onboarding" listenBrainzConnected={connected} />
    </div>
  );
};
