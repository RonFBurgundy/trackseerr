import React, { useCallback, useState } from 'react';
import { Plus, Pencil, Trash2, Loader2, FlaskConical } from 'lucide-react';
import { PageActionsPortal } from '@/components/layout';
import { TapeDeckButton, TactileSwitch, CassetteLoader, ListRow, StatusChip, ConfirmDialog } from '@/components/ui';
import { useNotificationChannels } from '@/hooks/useNotificationChannels';
import { useNotificationChannelEditor } from '@/hooks/useNotificationChannelEditor';
import {
  NOTIFICATION_CHANNEL_TYPE_LABELS,
  NOTIFICATION_EVENT_LABELS,
  isNotificationChannelType,
  type NotificationChannel,
} from '@/types/notifications';
import { NotificationChannelModal } from './NotificationChannelModal';

export interface NotificationsPanelProps {
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

export const NotificationsPanel: React.FC<NotificationsPanelProps> = ({ onToast }) => {
  const toast = useCallback((msg: string, tone: 'ok' | 'error' = 'ok') => onToast(msg, tone), [onToast]);
  const channels = useNotificationChannels(true, toast);
  const editor = useNotificationChannelEditor(channels.refresh, toast);
  const [confirmDelete, setConfirmDelete] = useState<NotificationChannel | null>(null);

  return (
    <div className="space-y-4">
      <PageActionsPortal>
        <div className="flex items-center justify-end gap-2">
          <TapeDeckButton
            size="sm"
            variant="amber"
            aria-label="Add channel"
            title="Add channel"
            icon={<Plus className="h-3.5 w-3.5" />}
            collapseLabel
            onClick={editor.openNew}
          >
            Add Channel
          </TapeDeckButton>
        </div>
      </PageActionsPortal>
      <div className="text-xs font-mono text-neutral-400">
        Send request, download and issue events to Discord, Telegram, Pushover, email or a webhook.
      </div>

      {channels.loading && (
        <div className="flex justify-center py-12">
          <CassetteLoader size="md" />
        </div>
      )}

      {!channels.loading && channels.channels.length === 0 && (
        <div className="text-center py-12 text-neutral-500 font-mono text-sm">No notification channels configured.</div>
      )}

      <div className="grid grid-cols-1 gap-2 content-start">
        {channels.channels.map((c) => {
          const events = c.events ?? [];
          const channelTypeLabel = isNotificationChannelType(c.channel_type)
            ? NOTIFICATION_CHANNEL_TYPE_LABELS[c.channel_type]
            : c.channel_type;
          const eventsText =
            events.length > 0 ? events.map((e) => NOTIFICATION_EVENT_LABELS[e] ?? e).join(', ') : 'No events selected';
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
                  disabled: channels.testingIds.has(c.id),
                  icon: channels.testingIds.has(c.id) ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <FlaskConical className="h-3.5 w-3.5" />
                  ),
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
        This removes the notification channel from TrackSeerr.
      </ConfirmDialog>

      <NotificationChannelModal editor={editor} />
    </div>
  );
};
