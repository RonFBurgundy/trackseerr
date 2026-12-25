import React from 'react';
import { MachinedCard, StatusMessage, CassetteLoader } from '@/components/ui';
import type { UseAccountReturn } from '@/hooks/useAccount';
import { QuotaBars } from './QuotaBars';
import { ChangePasswordForm } from './ChangePasswordForm';
import { MfaPanel } from './MfaPanel';
import { UserNotificationsSection } from './UserNotificationsSection';
import { ServerLoginsCard } from './ServerLoginsCard';
import { DisplayCard } from './DisplayCard';
import { ConcertsCard } from './ConcertsCard';
import { FavoriteArtistsCard } from './FavoriteArtistsCard';

const UNLINKED_PLAYS_NOTE =
  "TrackSeerr isn't seeing your plays yet. Ask your admin to link your media server account, or connect ListenBrainz.";

export interface AccountPanelProps {
  accountHook: UseAccountReturn;
  isAdmin?: boolean;
  enrollmentBlocking?: boolean;
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
}

export const AccountPanel: React.FC<AccountPanelProps> = ({
  accountHook,
  isAdmin = false,
  enrollmentBlocking = false,
  onToast,
}) => {
  const { account, isLoading, error } = accountHook;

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

      {!enrollmentBlocking && <UserNotificationsSection onToast={onToast ?? (() => {})} />}
      {!enrollmentBlocking && <ServerLoginsCard onToast={onToast} />}
    </div>
  );
};
