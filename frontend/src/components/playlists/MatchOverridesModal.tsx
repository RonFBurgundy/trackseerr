import React, { useState } from 'react';
import { History, Loader2, RotateCcw } from 'lucide-react';
import { ListRow, ObsidianModal, PageLoader, StatusChip, TapeDeckButton } from '@/components/ui';
import { formatTimestamp } from '@/lib';
import type { MatchOverride } from '@/services/missingService';
import { errorMessage } from '@/services/apiClient';

export interface MatchOverridesModalProps {
  isOpen: boolean;
  onClose: () => void;
  overrides: MatchOverride[];
  loading: boolean;
  onDelete: (id: number, serverId?: string | null, kind?: MatchOverride['kind']) => Promise<void>;
  onReload: () => Promise<void>;
}

function overrideKey(override: MatchOverride): string {
  const scope = override.kind ?? (override.server_id ? 'server' : 'legacy');
  return `${scope}-${override.server_id ?? 'all'}-${override.id}`;
}

export const MatchOverridesModal: React.FC<MatchOverridesModalProps> = ({
  isOpen,
  onClose,
  overrides,
  loading,
  onDelete,
  onReload,
}) => {
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const handleDelete = async (override: MatchOverride) => {
    const key = overrideKey(override);
    setDeletingKey(key);
    setActionError(null);
    try {
      await onDelete(override.id, override.server_id, override.kind);
    } catch (err: unknown) {
      setActionError(errorMessage(err, 'Failed to undo match override'));
    } finally {
      setDeletingKey(null);
    }
  };

  const footer = <TapeDeckButton onClick={onClose}>Close</TapeDeckButton>;

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={onClose}
      title="Match Memory Overrides"
      subtitle="Manual track corrections remembered by the system"
      maxWidth="sm:max-w-3xl"
      footer={footer}
    >
      <div className="space-y-4">
        {actionError && (
          <div
            role="alert"
            className="p-3 rounded-[3px] border border-status-error/50 bg-status-error/10 text-xs font-mono text-[var(--status-error)]"
          >
            {actionError}
          </div>
        )}

        {loading ? (
          <PageLoader size="sm" message="Loading match overrides" />
        ) : overrides.length === 0 ? (
          <div className="py-12 text-center space-y-2">
            <History className="h-8 w-8 text-[var(--text-muted)] mx-auto opacity-70" />
            <p className="text-sm font-medium text-white">No Match Memory Overrides</p>
            <p className="text-xs text-neutral-400 font-mono">
              When you manually match missing playlist tracks to library tracks, the corrections appear here.
            </p>
          </div>
        ) : (
          <div className="space-y-2">
            <div className="flex items-center justify-between text-xs font-mono text-neutral-400 px-1">
              <span>{overrides.length} stored override{overrides.length === 1 ? '' : 's'}</span>
              <button
                type="button"
                onClick={() => void onReload()}
                className="text-neutral-400 hover:text-white transition-colors"
              >
                Refresh
              </button>
            </div>

            <div
              tabIndex={0}
              role="region"
              aria-label="Match overrides list (scrollable)"
              className="virtual-scroll overflow-y-auto max-h-[60vh] flex flex-col gap-1"
            >
              {overrides.map((override) => {
                const rowKey = overrideKey(override);
                const isDeleting = deletingKey === rowKey;
                const scopeLabel = override.kind === 'library' ? 'All servers' : override.server_name;
                const matchedTrack = `${override.plex_artist} - ${override.plex_title}`;
                const sourceTrack = `${override.source_artist} - ${override.source_title}`;

                return (
                  <ListRow
                    key={rowKey}
                    as="div"
                    title={matchedTrack}
                    titleText={matchedTrack}
                    subtitle={`From playlist: ${sourceTrack}`}
                    chips={scopeLabel ? <StatusChip tone="neutral">{scopeLabel}</StatusChip> : undefined}
                    actions={[
                      {
                        key: 'undo',
                        label: 'Undo',
                        icon: isDeleting ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RotateCcw className="h-3.5 w-3.5" />
                        ),
                        variant: 'danger',
                        disabled: isDeleting,
                        title: 'Undo match override',
                        onSelect: () => void handleDelete(override),
                      },
                    ]}
                    primaryActionKey="undo"
                    details={
                      <div className="space-y-1 font-mono text-xs text-neutral-300">
                        {override.created_at && (
                          <div className="text-neutral-400">
                            Matched on {formatTimestamp(override.created_at)}
                          </div>
                        )}
                        <div className="break-words">
                          <span className="text-neutral-500">Playlist source: </span>
                          {sourceTrack}
                        </div>
                        <div className="break-words">
                          <span className="text-neutral-500">Matched library track: </span>
                          {matchedTrack}
                        </div>
                      </div>
                    }
                  />
                );
              })}
            </div>
          </div>
        )}
      </div>
    </ObsidianModal>
  );
};
