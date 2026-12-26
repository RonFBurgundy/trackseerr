import React, { useEffect } from 'react';
import { Check, AlertTriangle } from 'lucide-react';
import { CassetteLoader } from '@/components/ui';
import { routeToHash, settingsRouteFor } from '@/hooks/useAppRoute';
import { useScrobbling } from '@/hooks/useScrobbling';
import { ScrobbleAdminPanel } from './ScrobbleAdminPanel';

export interface ScrobblingSettingsProps {
  isAdmin: boolean;
  /** False when no server supporting play history is connected. */
  hasMediaServer?: boolean;
  /** False when no Plex server is connected (hides Plex-only webhook controls). */
  hasPlex?: boolean;
  /** Navigates to the Account page where personal listening settings live. */
  onOpenAccount?: () => void;
}

export const ScrobblingSettings: React.FC<ScrobblingSettingsProps> = ({
  isAdmin,
  hasMediaServer = true,
  hasPlex = true,
  onOpenAccount,
}) => {
  const s = useScrobbling(isAdmin);
  const { notice, dismissNotice } = s;

  useEffect(() => {
    if (!notice) return;
    const t = window.setTimeout(dismissNotice, 6000);
    return () => window.clearTimeout(t);
  }, [notice, dismissNotice]);

  return (
    <div className="space-y-6">
      <p className="text-xs font-mono text-neutral-400">
        Your own ListenBrainz, Last.fm and Spotify history are in{' '}
        <a
          href={routeToHash(settingsRouteFor('account'))}
          onClick={(e) => {
            if (onOpenAccount) {
              e.preventDefault();
              onOpenAccount();
            }
          }}
          className="text-[#e5a00d] hover:underline"
        >
          Account
        </a>
        .
      </p>

      {notice && (
        <div
          role="status"
          className={`flex items-center gap-2 bg-[#161616] border rounded-[4px] px-4 py-2.5 text-xs font-mono ${
            notice.kind === 'success' ? 'border-[#22c55e] text-[#22c55e]' : 'border-[#ef4444] text-[#ef4444]'
          }`}
        >
          {notice.kind === 'success' ? <Check className="h-4 w-4" /> : <AlertTriangle className="h-4 w-4" />}
          <span className="flex-1">{notice.message}</span>
          <button type="button" onClick={dismissNotice} className="min-h-[36px] sm:min-h-0 px-2 uppercase">
            Dismiss
          </button>
        </div>
      )}

      {s.isLoading && (
        <div className="py-16">
          <CassetteLoader size="md" />
        </div>
      )}

      {!s.isLoading && isAdmin && (
        <ScrobbleAdminPanel
          serverConfig={s.serverConfig}
          webhookUrl={s.webhookUrl}
          users={s.users}
          isSaving={s.isSaving}
          onSaveServerConfig={s.saveServerConfig}
          onRotateWebhook={s.rotateWebhook}
          onSaveUser={s.saveUserConfig}
          showPlayHistory={hasMediaServer}
          showPlexOptions={hasPlex}
        />
      )}
    </div>
  );
};
