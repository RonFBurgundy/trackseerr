import React, { useCallback, useState } from 'react';
import {
  Bell,
  FlaskConical,
  Loader2,
  Pencil,
  Plus,
  Trash2,
  CheckCircle,
  AlertTriangle,
} from 'lucide-react';
import {
  MachinedCard,
  TapeDeckButton,
  TactileSwitch,
  CassetteLoader,
  ListRow,
  StatusChip,
  ConfirmDialog,
} from '@/components/ui';
import { useUserWebPush } from '@/hooks/useUserWebPush';
import { useUserNotificationPrefs } from '@/hooks/useUserNotificationPrefs';
import { useUserChannels } from '@/hooks/useUserChannels';
import { useUserChannelEditor } from '@/hooks/useUserChannelEditor';
import {
  NOTIFICATION_CHANNEL_TYPE_LABELS,
  NOTIFICATION_EVENT_LABELS,
  NOTIFICATION_EVENT_GROUPS,
  isNotificationChannelType,
  type NotificationChannel,
} from '@/types/notifications';
import { UserChannelModal } from '@/components/notifications/UserChannelModal';

export interface UserNotificationsSectionProps {
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

export const UserNotificationsSection: React.FC<UserNotificationsSectionProps> = ({
  onToast,
}) => {
  const toast = useCallback(
    (msg: string, tone: 'ok' | 'error' = 'ok') => onToast(msg, tone),
    [onToast]
  );

  const push = useUserWebPush(true, toast);
  const prefsHook = useUserNotificationPrefs(true, toast);
  const channels = useUserChannels(true, toast);
  const editor = useUserChannelEditor(channels.refresh, toast);
  const [confirmDelete, setConfirmDelete] = useState<NotificationChannel | null>(null);

  return (
    <div className="space-y-4">
      {/* 1. Device Web Push Section */}
      <MachinedCard className="p-3 sm:p-6 space-y-4">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
          <div>
            <h3 className="text-sm font-bold uppercase tracking-wider text-white">
              Browser Web Push
            </h3>
            <p className="text-xs font-mono text-[var(--text-secondary)] mt-0.5">
              Receive browser push alerts on this device even when TrackSeerr is closed.
            </p>
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            {push.isSubscribed ? (
              <>
                <TapeDeckButton
                  size="sm"
                  variant="default"
                  disabled={push.testing}
                  onClick={() => void push.sendTest()}
                  icon={
                    push.testing ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <FlaskConical className="h-3.5 w-3.5" />
                    )
                  }
                >
                  Send test
                </TapeDeckButton>
                <TapeDeckButton
                  size="sm"
                  variant="default"
                  disabled={push.loading}
                  onClick={() => void push.unsubscribe()}
                >
                  {push.loading ? 'Updating...' : 'Disable on this device'}
                </TapeDeckButton>
              </>
            ) : push.isSupported && push.isSecureContext && push.permission !== 'denied' ? (
              <TapeDeckButton
                size="sm"
                variant="amber"
                disabled={push.loading}
                onClick={() => void push.subscribe()}
                icon={
                  push.loading ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Bell className="h-3.5 w-3.5" />
                  )
                }
              >
                {push.loading ? 'Enabling...' : 'Enable push on this device'}
              </TapeDeckButton>
            ) : null}
          </div>
        </div>

        {/* Web Push Status Explanations */}
        {!push.isSecureContext ? (
          <div className="flex items-start gap-2 p-3 rounded-[3px] bg-[#1a1510] border border-[#4a2e10] text-xs font-mono text-amber-200">
            <AlertTriangle className="h-4 w-4 text-amber-400 shrink-0 mt-0.5" />
            <div>
              <p className="font-bold">HTTPS Connection Required</p>
              <p className="text-neutral-400 mt-0.5">
                Web Push notifications require a secure context (HTTPS or localhost). This device is
                connected over plain HTTP, so browser push is unavailable.
              </p>
            </div>
          </div>
        ) : !push.isSupported ? (
          <div className="flex items-start gap-2 p-3 rounded-[3px] bg-[#181818] border border-[#2a2a2a] text-xs font-mono text-neutral-400">
            <Bell className="h-4 w-4 text-neutral-500 shrink-0 mt-0.5" />
            <span>
              Web Push notifications are not supported by this browser or platform.
            </span>
          </div>
        ) : push.permission === 'denied' ? (
          <div className="flex items-start gap-2 p-3 rounded-[3px] bg-[#201010] border border-[#4a1818] text-xs font-mono text-red-300">
            <AlertTriangle className="h-4 w-4 text-red-400 shrink-0 mt-0.5" />
            <div>
              <p className="font-bold">Notifications Blocked</p>
              <p className="text-neutral-400 mt-0.5">
                Notification permissions have been blocked in your browser settings. To receive
                push alerts, reset the notification permission for this site.
              </p>
            </div>
          </div>
        ) : push.isSubscribed ? (
          <div className="flex items-center gap-2 text-xs font-mono text-[var(--status-success)]">
            <CheckCircle className="h-4 w-4 shrink-0" />
            <span>Web Push is active and receiving alerts on this device.</span>
          </div>
        ) : (
          <div className="text-xs font-mono text-neutral-400">
            Click &ldquo;Enable push on this device&rdquo; to allow notifications in your browser.
          </div>
        )}
      </MachinedCard>

      {/* 2. Notification Preferences Section */}
      <MachinedCard className="p-3 sm:p-6 space-y-4">
        <div>
          <h3 className="text-sm font-bold uppercase tracking-wider text-white">
            Delivery Preferences
          </h3>
          <p className="text-xs font-mono text-[var(--text-secondary)] mt-0.5">
            Configure which events generate in-app inbox items and browser push alerts.
          </p>
        </div>

        {prefsHook.loading && prefsHook.prefs.length === 0 ? (
          <div className="flex justify-center py-6">
            <CassetteLoader size="sm" />
          </div>
        ) : (
          <div className="space-y-6">
            <div className="divide-y divide-[#1f1f1f] border-t border-b border-[#1f1f1f]">
              <div className="grid grid-cols-[1fr_80px_80px] sm:grid-cols-[1fr_100px_100px] gap-2 py-2 text-tiny font-mono uppercase text-neutral-400 font-bold">
                <span>Event</span>
                <span className="text-center">Inbox</span>
                <span className="text-center">Push</span>
              </div>

              {prefsHook.prefs
                .filter((p) => !p.admin_only)
                .map((pref) => {
                  const label = NOTIFICATION_EVENT_LABELS[pref.event] || pref.event;
                  const inAppSaving = prefsHook.savingKey === `${pref.event}:in_app`;
                  const pushSaving = prefsHook.savingKey === `${pref.event}:push`;

                  return (
                    <div
                      key={pref.event}
                      className="grid grid-cols-[1fr_80px_80px] sm:grid-cols-[1fr_100px_100px] gap-2 py-2.5 items-center"
                    >
                      <span className="text-xs font-mono text-neutral-200 truncate">
                        {label}
                      </span>

                      <div className="flex justify-center">
                        <TactileSwitch
                          id={`pref-${pref.event}-in-app`}
                          name={`pref_${pref.event}_in_app`}
                          checked={pref.in_app}
                          disabled={inAppSaving}
                          onChange={() => void prefsHook.togglePref(pref.event, 'in_app')}
                          ariaLabel={`Toggle inbox notification for ${label}`}
                        />
                      </div>

                      <div className="flex justify-center">
                        <TactileSwitch
                          id={`pref-${pref.event}-push`}
                          name={`pref_${pref.event}_push`}
                          checked={pref.push}
                          disabled={pushSaving}
                          onChange={() => void prefsHook.togglePref(pref.event, 'push')}
                          ariaLabel={`Toggle push notification for ${label}`}
                        />
                      </div>
                    </div>
                  );
                })}
            </div>

            {prefsHook.prefs.some((p) => p.admin_only) && (
              <div className="space-y-4 pt-2">
                <div>
                  <h4 className="text-xs font-bold uppercase tracking-wider text-white">
                    Server alerts (admins)
                  </h4>
                </div>

                {NOTIFICATION_EVENT_GROUPS.map((group) => {
                  const adminPrefs = prefsHook.prefs.filter((p) => p.admin_only);
                  const groupPrefs = group.events
                    .map((evId) => adminPrefs.find((p) => p.event === evId))
                    .filter((p): p is typeof adminPrefs[number] => Boolean(p));

                  if (groupPrefs.length === 0) return null;

                  return (
                    <div key={group.title} className="space-y-2">
                      <h5 className="text-tiny font-mono uppercase tracking-wider text-[var(--accent-amber)] font-bold">
                        {group.title}
                      </h5>
                      <div className="divide-y divide-[#1f1f1f] border-t border-b border-[#1f1f1f]">
                        <div className="grid grid-cols-[1fr_80px_80px] sm:grid-cols-[1fr_100px_100px] gap-2 py-2 text-tiny font-mono uppercase text-neutral-400 font-bold">
                          <span>Event</span>
                          <span className="text-center">Inbox</span>
                          <span className="text-center">Push</span>
                        </div>
                        {groupPrefs.map((pref) => {
                          const label = NOTIFICATION_EVENT_LABELS[pref.event] || pref.event;
                          const inAppSaving = prefsHook.savingKey === `${pref.event}:in_app`;
                          const pushSaving = prefsHook.savingKey === `${pref.event}:push`;

                          return (
                            <div
                              key={pref.event}
                              className="grid grid-cols-[1fr_80px_80px] sm:grid-cols-[1fr_100px_100px] gap-2 py-2.5 items-center"
                            >
                              <span className="text-xs font-mono text-neutral-200 truncate">
                                {label}
                              </span>

                              <div className="flex justify-center">
                                <TactileSwitch
                                  id={`pref-${pref.event}-in-app`}
                                  name={`pref_${pref.event}_in_app`}
                                  checked={pref.in_app}
                                  disabled={inAppSaving}
                                  onChange={() => void prefsHook.togglePref(pref.event, 'in_app')}
                                  ariaLabel={`Toggle inbox notification for ${label}`}
                                />
                              </div>

                              <div className="flex justify-center">
                                <TactileSwitch
                                  id={`pref-${pref.event}-push`}
                                  name={`pref_${pref.event}_push`}
                                  checked={pref.push}
                                  disabled={pushSaving}
                                  onChange={() => void prefsHook.togglePref(pref.event, 'push')}
                                  ariaLabel={`Toggle push notification for ${label}`}
                                />
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </MachinedCard>

      {/* 3. Personal Notification Channels Section */}
      <MachinedCard className="p-3 sm:p-6 space-y-4">
        <div className="flex items-center justify-between gap-3 flex-wrap">
          <div>
            <h3 className="text-sm font-bold uppercase tracking-wider text-white">
              Personal Channels
            </h3>
            <p className="text-xs font-mono text-[var(--text-secondary)] mt-0.5">
              Send updates directly to your own Discord, Telegram, Pushover, or webhook (max 5).
            </p>
          </div>

          <TapeDeckButton
            size="sm"
            variant="amber"
            disabled={channels.channels.length >= 5}
            onClick={editor.openNew}
            icon={<Plus className="h-3.5 w-3.5" />}
          >
            Add Channel ({channels.channels.length}/5)
          </TapeDeckButton>
        </div>

        {channels.loading && (
          <div className="flex justify-center py-6">
            <CassetteLoader size="sm" />
          </div>
        )}

        {!channels.loading && channels.channels.length === 0 && (
          <div className="text-center py-6 text-neutral-500 font-mono text-xs">
            No personal notification channels configured.
          </div>
        )}

        <div className="grid grid-cols-1 gap-2 content-start">
          {channels.channels.map((c) => {
            const events = c.events ?? [];
            const isTesting = channels.testingIds.has(c.id);
            const channelTypeLabel = isNotificationChannelType(c.channel_type)
              ? NOTIFICATION_CHANNEL_TYPE_LABELS[c.channel_type]
              : c.channel_type;
            const eventsText =
              events.length > 0
                ? events.map((e) => NOTIFICATION_EVENT_LABELS[e] ?? e).join(', ')
                : 'No events selected';

            return (
              <ListRow
                key={c.id}
                as="div"
                title={c.name}
                titleText={c.name}
                subtitle={`${events.length} ${events.length === 1 ? 'event' : 'events'}`}
                tone={c.enabled ? 'default' : 'dim'}
                chips={
                  <>
                    <StatusChip tone="neutral">{channelTypeLabel}</StatusChip>
                    {!c.enabled && <StatusChip tone="off">Disabled</StatusChip>}
                  </>
                }
                trailing={
                  <TactileSwitch
                    id={`user-ch-toggle-${c.id}`}
                    name={`user_ch_toggle_${c.id}`}
                    checked={c.enabled}
                    onChange={(v) => void channels.setEnabled(c, v)}
                    title={c.enabled ? 'Disable channel' : 'Enable channel'}
                    ariaLabel={`Enable notification channel ${c.name}`}
                  />
                }
                details={<div className="text-tiny font-mono text-neutral-400 break-words">{eventsText}</div>}
                primaryActionKey="edit"
                actions={[
                  {
                    key: 'test',
                    label: 'Test',
                    disabled: isTesting,
                    icon: isTesting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FlaskConical className="h-3.5 w-3.5" />,
                    onSelect: () => void channels.test(c),
                  },
                  {
                    key: 'edit',
                    label: 'Edit',
                    icon: <Pencil className="h-3.5 w-3.5" />,
                    onSelect: () => editor.openEdit(c),
                  },
                  {
                    key: 'delete',
                    label: 'Delete',
                    variant: 'danger',
                    icon: <Trash2 className="h-3.5 w-3.5" />,
                    onSelect: () => setConfirmDelete(c),
                  },
                ]}
              />
            );
          })}
        </div>
      </MachinedCard>

      <ConfirmDialog
        isOpen={confirmDelete !== null}
        title={confirmDelete ? `Delete ${confirmDelete.name}?` : 'Delete?'}
        confirmLabel="Delete"
        onConfirm={() => {
          if (confirmDelete) void channels.remove(confirmDelete.id);
          setConfirmDelete(null);
        }}
        onCancel={() => setConfirmDelete(null)}
      >
        This removes the personal notification channel.
      </ConfirmDialog>

      <UserChannelModal editor={editor} />
    </div>
  );
};
