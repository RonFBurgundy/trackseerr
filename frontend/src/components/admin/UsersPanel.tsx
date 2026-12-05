import React, { useMemo, useState } from 'react';
import { UserPlus } from 'lucide-react';
import {
  ListRow,
  SearchBar,
  StatusChip,
  StatusMessage,
  TapeDeckButton,
  TabStrip,
  CassetteLoader,
} from '@/components/ui';
import type { AdminUser, AuthType } from '@/types/account';
import type { UseAdminUsersReturn } from '@/hooks/useAdminUsers';
import { useServerUserLinks } from '@/hooks/useServerUserLinks';
import { CreateUserModal } from './CreateUserModal';
import { UserEditModal } from './UserEditModal';
import { AccountDefaultsPanel } from './AccountDefaultsPanel';

export interface UsersPanelProps {
  adminHook: UseAdminUsersReturn;
  currentUserId: string | number | undefined;
}

type TypeFilter = 'all' | AuthType;
type StatusFilter = 'all' | 'active' | 'disabled';

function formatDate(iso: string | null): string {
  if (!iso) return 'Never';
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString();
}

export const UsersPanel: React.FC<UsersPanelProps> = ({ adminHook, currentUserId }) => {
  const { users, defaults, isLoading, error } = adminHook;
  const serverLinksHook = useServerUserLinks(true);
  const [section, setSection] = useState<'users' | 'defaults'>('users');
  const [search, setSearch] = useState<string>('');
  const [typeFilter, setTypeFilter] = useState<TypeFilter>('all');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const [createOpen, setCreateOpen] = useState<boolean>(false);
  const [editingId, setEditingId] = useState<string | null>(null);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return users.filter((u) => {
      if (typeFilter !== 'all' && u.auth_type !== typeFilter) return false;
      if (statusFilter === 'active' && u.disabled) return false;
      if (statusFilter === 'disabled' && !u.disabled) return false;
      if (!q) return true;
      return u.username.toLowerCase().includes(q) || (u.email ?? '').toLowerCase().includes(q);
    });
  }, [users, search, typeFilter, statusFilter]);

  const editing: AdminUser | null = users.find((u) => u.id === editingId) ?? null;

  return (
    <div className="space-y-4">
      <div className="flex items-stretch justify-between gap-2 sm:gap-3">
        <TabStrip className="min-w-0 flex-1 sm:flex-none" fill>
          <TapeDeckButton size="sm" active={section === 'users'} onClick={() => setSection('users')}>
            Users
          </TapeDeckButton>
          <TapeDeckButton
            size="sm"
            active={section === 'defaults'}
            onClick={() => setSection('defaults')}
          >
            Defaults
          </TapeDeckButton>
        </TabStrip>
        {section === 'users' && (
          <TapeDeckButton
            size="sm"
            variant="amber"
            onClick={() => setCreateOpen(true)}
            icon={<UserPlus className="h-3.5 w-3.5" />}
            collapseLabel
          >
            Create local user
          </TapeDeckButton>
        )}
      </div>

      {error && <StatusMessage variant="error">{error}</StatusMessage>}

      {section === 'defaults' && (
        <AccountDefaultsPanel defaults={defaults} onSave={adminHook.saveDefaults} />
      )}

      {section === 'users' && (
        <>
          <div className="flex flex-col lg:flex-row gap-3 lg:items-center">
            <div className="flex-1 max-w-lg">
              <SearchBar value={search} onChange={setSearch} placeholder="Search users..." />
            </div>
            <div className="flex flex-col sm:flex-row gap-2 sm:gap-3">
              <TabStrip fill>
                {(['all', 'plex', 'local', 'jellyfin'] as const).map((t) => (
                  <TapeDeckButton
                    key={t}
                    size="sm"
                    active={typeFilter === t}
                    onClick={() => setTypeFilter(t)}
                  >
                    {t === 'all' ? 'All types' : t}
                  </TapeDeckButton>
                ))}
              </TabStrip>
              <TabStrip fill>
                {(['all', 'active', 'disabled'] as const).map((s) => (
                  <TapeDeckButton
                    key={s}
                    size="sm"
                    active={statusFilter === s}
                    onClick={() => setStatusFilter(s)}
                  >
                    {s === 'all' ? 'Any status' : s}
                  </TapeDeckButton>
                ))}
              </TabStrip>
            </div>
          </div>

          {isLoading && users.length === 0 ? (
            <div className="flex justify-center py-12">
              <CassetteLoader size="md" />
            </div>
          ) : filtered.length === 0 ? (
            <p className="py-8 text-center text-xs font-mono text-neutral-500">
              No users match.
            </p>
          ) : (
            <div className="flex flex-col gap-1">
              {filtered.map((u) => (
                <ListRow
                  key={u.id}
                  as="div"
                  title={
                    <>
                      {u.username}
                      {String(currentUserId) === u.id && (
                        <span className="text-neutral-500"> (you)</span>
                      )}
                    </>
                  }
                  titleText={u.username}
                  subtitle={[u.email, `Last login ${formatDate(u.last_login_at)}`]
                    .filter(Boolean)
                    .join(' · ')}
                  chips={
                    <>
                      <StatusChip tone="neutral">{u.auth_type}</StatusChip>
                      {u.is_admin && <StatusChip tone="neutral">admin</StatusChip>}
                      <StatusChip tone={u.disabled ? 'off' : 'success'}>
                        {u.disabled ? 'Disabled' : 'Active'}
                      </StatusChip>
                      {u.auth_type === 'local' && (
                        <StatusChip tone={u.mfa_enabled ? 'success' : 'neutral'}>
                          {u.mfa_enabled ? 'MFA on' : 'MFA off'}
                        </StatusChip>
                      )}
                    </>
                  }
                  tone={u.disabled ? 'dim' : 'default'}
                  actions={[{ key: 'edit', label: 'Edit', onSelect: () => setEditingId(u.id) }]}
                  primaryActionKey="edit"
                />
              ))}
            </div>
          )}
        </>
      )}

      <CreateUserModal
        isOpen={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreate={adminHook.create}
      />
      <UserEditModal
        user={editing}
        currentUserId={currentUserId}
        adminHook={adminHook}
        serverLinksHook={serverLinksHook}
        onClose={() => setEditingId(null)}
      />
    </div>
  );
};
