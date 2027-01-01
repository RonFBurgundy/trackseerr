import React, { useState } from 'react';
import { Loader2, Radio } from 'lucide-react';
import type { ScrobbleConfig } from '@/types/models';
import { MachinedCard, TapeDeckButton, TactileSwitch } from '@/components/ui';
import { relativeTime } from '@/components/issues/issueFormat';
import { routeToHash, settingsRouteFor } from '@/hooks/useAppRoute';
import { SpotifyHistoryImport } from './SpotifyHistoryImport';

export interface MusicIdentityCardProps {
  config: ScrobbleConfig;
  isSaving: boolean;
  lastfmUnavailable: boolean;
  /** Admins can fix an unavailable Last.fm themselves, so they get setup guidance instead of "ask your admin". */
  isAdmin?: boolean;
  /** Navigates to the admin-only Server Scrobbling page. */
  onOpenServerScrobbling?: () => void;
  onConnectLastfm: () => Promise<void>;
  onDisconnectLastfm: () => Promise<void>;
  onToggleEnabled: (enabled: boolean) => Promise<void>;
  onSaveListenBrainz: (token: string) => Promise<boolean>;
  onUnlinkListenBrainz: () => Promise<void>;
  onToggleListenBrainzImport: (enabled: boolean) => Promise<void>;
}

const inputClass =
  'w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d]';

function importStatusLine(config: ScrobbleConfig): string {
  const total = config.listenbrainz_import_total;
  if (config.listenbrainz_import_error) return `Last check failed: ${config.listenbrainz_import_error}`;
  if (!(config.listenbrainz_import_enabled ?? true)) return 'Plays from other players (like Navidrome) are not counted.';
  if (total === null || total === undefined) {
    return 'Plays you send to ListenBrainz from other players (like Navidrome) count toward your map and Discover.';
  }
  if (config.listenbrainz_import_backfilling) {
    return `Copying your listening history… ${total.toLocaleString()} plays so far.`;
  }
  return `${total.toLocaleString()} plays copied · checked ${relativeTime(config.listenbrainz_import_last_run_at)}`;
}

export const MusicIdentityCard: React.FC<MusicIdentityCardProps> = ({
  config,
  isSaving,
  lastfmUnavailable,
  isAdmin = false,
  onOpenServerScrobbling,
  onConnectLastfm,
  onDisconnectLastfm,
  onToggleEnabled,
  onSaveListenBrainz,
  onUnlinkListenBrainz,
  onToggleListenBrainzImport,
}) => {
  const [lastfmOpen, setLastfmOpen] = useState<boolean>(config.lastfm_connected);
  const [lbToken, setLbToken] = useState<string>('');

  const handleSaveLb = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!lbToken.trim()) return;
    if (await onSaveListenBrainz(lbToken)) setLbToken('');
  };

  // Last.fm is never advertised: non-admins see it only when already connected or the server has it set up.
  const showLastfm = isAdmin || config.lastfm_connected || !lastfmUnavailable;

  const active = config.scrobbling_enabled && (config.lastfm_connected || config.listenbrainz_connected);

  return (
    <MachinedCard className="p-3 sm:p-6 space-y-6">
      <div className="flex items-center justify-between gap-3">
        <h3 className="text-sm font-bold uppercase tracking-wider text-white">Music Identity</h3>
        {active && (
          <span className="inline-flex items-center gap-2 text-xs font-mono uppercase text-[#22c55e]">
            <span className="h-2 w-2 rounded-full bg-[#22c55e] shadow-[0_0_6px_rgba(34,197,94,0.7)]" />
            Scrobbling Active
          </span>
        )}
      </div>

      {/* ListenBrainz */}
      <div className="space-y-3">
        <div className="text-xs uppercase font-mono tracking-wider text-neutral-400">ListenBrainz</div>
        {config.listenbrainz_connected ? (
          <div className="space-y-2">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-sm text-white">
              <span>
                Connected as{' '}
                <span className="font-mono text-[#e5a00d]">{config.listenbrainz_username ?? 'unknown'}</span>
              </span>
              <TapeDeckButton size="sm" variant="danger" disabled={isSaving} onClick={() => void onUnlinkListenBrainz()}>
                Disconnect
              </TapeDeckButton>
            </div>
            <TactileSwitch
              checked={config.listenbrainz_import_enabled ?? true}
              disabled={isSaving}
              onChange={(v) => void onToggleListenBrainzImport(v)}
              label="Count my ListenBrainz plays"
            />
            <p className="text-xs text-neutral-400">{importStatusLine(config)}</p>
          </div>
        ) : (
          <div className="space-y-3">
            <p className="text-xs text-neutral-400">
              Free and open, run by the MetaBrainz community. Paste your user token to connect.
            </p>
            <form onSubmit={handleSaveLb} className="flex flex-col sm:flex-row gap-2">
              <input
                id="music-identity-lb-token"
                name="listenbrainz-token"
                aria-label="ListenBrainz user token"
                type="password"
                autoComplete="off"
                value={lbToken}
                onChange={(e) => setLbToken(e.target.value)}
                placeholder="ListenBrainz user token"
                className={inputClass}
              />
              <TapeDeckButton type="submit" size="sm" variant="amber" disabled={isSaving || !lbToken.trim()}>
                Save
              </TapeDeckButton>
            </form>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
              <a
                href="https://listenbrainz.org/settings/"
                target="_blank"
                rel="noopener noreferrer"
                className="text-[#e5a00d] hover:underline"
              >
                Get your token
              </a>
              <a
                href="https://listenbrainz.org/login/"
                target="_blank"
                rel="noopener noreferrer"
                className="text-[#e5a00d] hover:underline"
              >
                Don&apos;t have an account? Sign up free
              </a>
            </div>
          </div>
        )}
      </div>

      <div className="border-t border-[#222222] pt-4">
        <SpotifyHistoryImport idPrefix="music-identity" listenBrainzConnected={config.listenbrainz_connected} />
      </div>

      {/* Last.fm accordion */}
      {showLastfm && (
        <div className="space-y-3 border-t border-[#222222] pt-4">
          <button
            type="button"
            aria-expanded={lastfmOpen}
            onClick={() => setLastfmOpen((v) => !v)}
            className="w-full min-h-[36px] flex items-center justify-between text-left text-xs uppercase font-mono tracking-wider text-neutral-400 hover:text-white"
          >
            <span>Last.fm</span>
            <span className="text-[#e5a00d]">{lastfmOpen ? '−' : '+'}</span>
          </button>
          {lastfmOpen && (
            <div className="space-y-3">
            {config.lastfm_connected ? (
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="text-sm text-white">
                  Connected as <span className="font-mono text-[#e5a00d]">{config.lastfm_username ?? 'unknown'}</span>
                </div>
                <TapeDeckButton size="sm" variant="danger" disabled={isSaving} onClick={() => void onDisconnectLastfm()}>
                  Disconnect
                </TapeDeckButton>
              </div>
            ) : lastfmUnavailable ? (
              isAdmin ? (
                <div className="space-y-2 text-sm text-neutral-400">
                  <p>Last.fm needs a server API key and secret. Add them in Settings &gt; Scrobbling.</p>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
                    <a
                      href="https://www.last.fm/api/account/create"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-[#e5a00d] hover:underline"
                    >
                      Create a Last.fm API account
                    </a>
                    {onOpenServerScrobbling && (
                      <a
                        href={routeToHash(settingsRouteFor('requests', 'scrobbling'))}
                        className="text-[#e5a00d] hover:underline"
                        onClick={(e) => {
                          e.preventDefault();
                          onOpenServerScrobbling();
                        }}
                      >
                        Go to Settings &gt; Scrobbling
                      </a>
                    )}
                  </div>
                </div>
              ) : null
            ) : (
              <div className="space-y-2">
                <TapeDeckButton
                  disabled={isSaving}
                  onClick={() => void onConnectLastfm()}
                  icon={isSaving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Radio className="h-4 w-4" />}
                  className="w-full sm:w-auto"
                >
                  Connect Last.fm
                </TapeDeckButton>
                <p className="text-xs text-neutral-400">
                  <a
                    href="https://www.last.fm/join"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-[#e5a00d] hover:underline"
                  >
                    Don&apos;t have a Last.fm account? Create one in 30 seconds
                  </a>
                </p>
              </div>
            )}
            </div>
          )}
        </div>
      )}

      <div className="border-t border-[#222222] pt-4 space-y-2">
        <TactileSwitch
          checked={config.scrobbling_enabled}
          disabled={isSaving}
          onChange={(v) => void onToggleEnabled(v)}
          label="Scrobbling enabled"
        />
        {isAdmin && onOpenServerScrobbling && (
          <p className="text-xs text-neutral-400">
            Server scrobbling settings are in{' '}
            <a
              href={routeToHash(settingsRouteFor('requests', 'scrobbling'))}
              onClick={(e) => {
                e.preventDefault();
                onOpenServerScrobbling();
              }}
              className="text-[#e5a00d] hover:underline"
            >
              Settings &gt; Scrobbling
            </a>
            .
          </p>
        )}
      </div>
    </MachinedCard>
  );
};
