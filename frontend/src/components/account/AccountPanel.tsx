import React, { useEffect } from 'react';
import { Check, AlertTriangle } from 'lucide-react';
import { MachinedCard, StatusMessage, CassetteLoader } from '@/components/ui';
import { MusicIdentityCard, RecentListens } from '@/components/scrobbling';
import type { UseAccountReturn } from '@/hooks/useAccount';
import { settingsRouteFor } from '@/hooks/useAppRoute';
import type { SettingsRoute } from '@/hooks/useAppRoute';
import { useScrobbling } from '@/hooks/useScrobbling';
import { QuotaBars } from './QuotaBars';
import { ChangePasswordForm } from './ChangePasswordForm';
import { MfaPanel } from './MfaPanel';
import { UserNotificationsSection } from './UserNotificationsSection';
import { ServerLoginsCard } from './ServerLoginsCard';
import { DisplayCard } from './DisplayCard';
import { ConcertsCard } from './ConcertsCard';
import { FavoriteArtistsCard } from './FavoriteArtistsCard';

const UNLINKED_PLAYS_NOTE =
  "TrackSeerr isn't seeing your plays yet. Ask your admin to link your media server account, or connect ListenBrainz below.";

export interface AccountPanelProps {
  accountHook: UseAccountReturn;
  isAdmin?: boolean;
  enrollmentBlocking?: boolean;
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
  onNavigate?: (route: SettingsRoute) => void;
}

export const AccountPanel: React.FC<AccountPanelProps> = ({
  accountHook,
  isAdmin = false,
  enrollmentBlocking = false,
  onToast,
  onNavigate,
}) => {
  const { account, isLoading, error } = accountHook;
  const scrobbling = useScrobbling(false);
  const { notice, dismissNotice } = scrobbling;

  useEffect(() => {
    if (!notice) return;
    const t = window.setTimeout(dismissNotice, 6000);
    return () => window.clearTimeout(t);
  }, [notice, dismissNotice]);

  if (isLoading && !account) {
    return (
      <div className="flex justify-center py-16">
        <CassetteLoader size="md" />
      </div>
    );
  }
  if (!account) {
    return <StatusMessage variant="error">{error ?? 'Account unavailable'}</StatusMessage>;
  }

  const isLocal = account.auth_type === 'local';

  return (
    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
      <MachinedCard className="p-3 sm:p-6 space-y-1">
        <h3 className="text-sm font-bold uppercase tracking-wider">Account</h3>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs font-mono pt-2">
          <dt className="text-[var(--text-muted)] uppercase">Username</dt>
          <dd className="break-all">{account.username}</dd>
          <dt className="text-[var(--text-muted)] uppercase">Sign-in</dt>
          <dd>{isLocal ? 'Local account' : 'Plex'}</dd>
        </dl>
        {!account.plays_recorded && !account.media_account_linked && (
          <p className="pt-2 text-xs font-mono text-[var(--text-secondary)]">
            {UNLINKED_PLAYS_NOTE}
            {account.listenbrainz_connected ? ' Your ListenBrainz listening is being used for now.' : ''}
          </p>
        )}
      </MachinedCard>

      <DisplayCard />

      {!enrollmentBlocking && <FavoriteArtistsCard onToast={onToast} />}

      {!enrollmentBlocking && <ConcertsCard onToast={onToast} />}

      <MachinedCard className="p-3 sm:p-6 space-y-4">
        <h3 className="text-sm font-bold uppercase tracking-wider">Request quota</h3>
        <QuotaBars account={account} isAdmin={isAdmin} />
      </MachinedCard>

      {isLocal ? (
        <>
          <ChangePasswordForm username={account.username} onChange={accountHook.changePassword} />
          <MfaPanel accountHook={accountHook} enrollmentBlocking={enrollmentBlocking} />
        </>
      ) : (
        <MachinedCard className="p-3 sm:p-6">
          <p className="text-xs font-mono text-[var(--text-secondary)]">
            Your password and two-factor settings are managed by Plex.
          </p>
        </MachinedCard>
      )}

      {!enrollmentBlocking && (
        <div className="col-span-full space-y-4">
          <h3 className="text-sm font-bold uppercase tracking-wider text-white">Listening</h3>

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

          {scrobbling.isLoading && (
            <div className="py-8">
              <CassetteLoader size="md" />
            </div>
          )}

          {!scrobbling.isLoading && scrobbling.config && (
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
              <MusicIdentityCard
                config={scrobbling.config}
                isSaving={scrobbling.isSaving}
                lastfmUnavailable={scrobbling.lastfmUnavailable}
                isAdmin={isAdmin}
                onOpenServerScrobbling={
                  isAdmin && onNavigate ? () => onNavigate(settingsRouteFor('requests', 'scrobbling')) : undefined
                }
                onConnectLastfm={scrobbling.connectLastfm}
                onDisconnectLastfm={scrobbling.disconnectLastfm}
                onToggleEnabled={scrobbling.setScrobblingEnabled}
                onSaveListenBrainz={scrobbling.saveListenBrainzToken}
                onUnlinkListenBrainz={scrobbling.unlinkListenBrainz}
                onToggleListenBrainzImport={scrobbling.setListenBrainzImport}
              />
              <RecentListens listens={scrobbling.listens} />
            </div>
          )}
        </div>
      )}

      {!enrollmentBlocking && <UserNotificationsSection onToast={onToast ?? (() => {})} />}
      {!enrollmentBlocking && <ServerLoginsCard onToast={onToast} />}
    </div>
  );
};
