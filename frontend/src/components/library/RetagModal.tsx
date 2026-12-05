import React, { useId, useRef, useState } from 'react';
import { Check, ChevronDown, Image, Loader2, RefreshCw, Tag } from 'lucide-react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { FoldAway, ListRow, ObsidianModal, SelectionCheckbox, StatusChip, TactileSwitch, TapeDeckButton, useFoldOnScroll } from '@/components/ui';
import { useRetagPreview } from '@/hooks/useRetagPreview';
import { ApiError, errorMessage } from '@/services/apiClient';
import { startLibraryRetag, type RetagPreviewItem, type RetagFieldDiff } from '@/services/retagService';

export interface RetagScope {
  artistId?: string;
  artistName?: string;
  albumId?: string;
  albumTitle?: string;
}

export interface RetagModalProps {
  scope: RetagScope | null;
  onClose: () => void;
  onRetagged?: () => void;
}

function modalSubtitle(scope: RetagScope | null): string {
  if (!scope) return 'Preview proposed tag changes';
  if (scope.albumTitle) return `Album: ${scope.albumTitle}`;
  if (scope.artistName) return `Artist: ${scope.artistName}`;
  return 'Entire library';
}

function modalTitle(scope: RetagScope | null): string {
  if (!scope) return 'Retag Files';
  if (scope.albumTitle) return 'Retag Album Files';
  if (scope.artistName) return 'Retag Artist Files';
  return 'Retag Files';
}

function formatFieldName(field: string): string {
  switch (field) {
    case 'tracknumber':
      return 'Track #';
    case 'totaltracks':
      return 'Total Tracks';
    case 'discnumber':
      return 'Disc #';
    case 'totaldiscs':
      return 'Total Discs';
    case 'musicbrainz_artistid':
      return 'MB Artist ID';
    case 'musicbrainz_albumid':
      return 'MB Album ID';
    case 'musicbrainz_releasegroupid':
      return 'MB Release Group ID';
    case 'musicbrainz_trackid':
      return 'MB Track ID';
    default:
      return field.charAt(0).toUpperCase() + field.slice(1);
  }
}

function fileName(filePath: string): string {
  const sep = Math.max(filePath.lastIndexOf('/'), filePath.lastIndexOf('\\'));
  return sep === -1 ? filePath : filePath.slice(sep + 1);
}

interface RetagRowProps {
  item: RetagPreviewItem;
  isSelected: boolean;
  onToggleSelect: (fileId: string) => void;
}

const RetagRow: React.FC<RetagRowProps> = React.memo(({
  item,
  isSelected,
  onToggleSelect,
}) => {
  const isSkipped = Boolean(item.skipped_reason);
  const diffList: RetagFieldDiff[] = item.changes ?? item.diffs ?? [];

  const subtitle = diffList.length > 0
    ? diffList.map((d) => formatFieldName(d.field)).join(', ')
    : 'No tag changes';

  const chips = isSkipped ? (
    <StatusChip tone="off" title={item.skipped_reason ?? undefined}>
      Skipped
    </StatusChip>
  ) : (
    <StatusChip tone="info">
      {diffList.length} change{diffList.length === 1 ? '' : 's'}
    </StatusChip>
  );

  const details = (
    <div className="space-y-2 font-mono text-tiny leading-tight">
      <div className="break-all whitespace-normal text-neutral-400">
        {item.path}
      </div>
      {item.skipped_reason && (
        <div className="break-words whitespace-normal text-neutral-400">
          Skipped: {item.skipped_reason}
        </div>
      )}
      {diffList.length > 0 && (
        <div className="space-y-1.5">
          {diffList.map((diff, dIdx) => (
            <div key={`${diff.field}-${dIdx}`} className="break-words whitespace-normal">
              <span className="font-medium text-neutral-400">
                {formatFieldName(diff.field)}:
              </span>{' '}
              <span className={diff.current ? 'text-neutral-500' : 'text-neutral-500 italic'}>
                {diff.current || '(empty)'}
              </span>{' '}
              <span className="text-[#e5a00d]/70">→</span>{' '}
              <span className="font-medium text-[#e5a00d]">
                {diff.proposed || '(empty)'}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );

  return (
    <ListRow
      as="div"
      className={`mb-1${isSelected ? ' ring-1 ring-[#e5a00d]/40' : ''}`}
      tone={isSkipped ? 'dim' : 'default'}
      leading={
        <SelectionCheckbox
          name={`retag-file-${item.file_id}`}
          checked={isSelected}
          disabled={isSkipped}
          onChange={() => onToggleSelect(item.file_id)}
          label={`Select retag for ${item.path}`}
          inline
        />
      }
      title={fileName(item.path)}
      titleText={item.path}
      subtitle={subtitle}
      chips={chips}
      details={details}
    />
  );
});

RetagRow.displayName = 'RetagRow';

export const RetagModal: React.FC<RetagModalProps> = ({ scope, onClose, onRetagged }) => {
  const embedArtId = useId();
  const isOpen = scope !== null;
  const isLibraryWide = isOpen && !scope.artistId && !scope.albumId;

  const [libraryRetagStarting, setLibraryRetagStarting] = useState<boolean>(false);
  const [libraryRetagStarted, setLibraryRetagStarted] = useState<boolean>(false);
  const [libraryRetagStatus, setLibraryRetagStatus] = useState<string | null>(null);
  const [libraryRetagError, setLibraryRetagError] = useState<string | null>(null);

  const {
    items,
    loading,
    applying,
    error,
    selectedIds,
    embedArt,
    setEmbedArt,
    toggleSelect,
    selectAll,
    selectNone,
    apply,
    result,
    reload,
    resetResult,
  } = useRetagPreview({
    artistId: scope?.artistId,
    albumId: scope?.albumId,
    enabled: isOpen,
  });

  const parentRef = useRef<HTMLDivElement | null>(null);
  const { folded, reveal } = useFoldOnScroll(parentRef);

  const rowVirtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 56,
    overscan: 6,
  });

  const selectableItems = items.filter((item) => !item.skipped_reason);
  const allSelected = selectableItems.length > 0 && selectedIds.size === selectableItems.length;

  const handleApply = async () => {
    const res = await apply();
    if (res && res.retagged_count > 0 && onRetagged) {
      onRetagged();
    }
  };

  const handleLibraryRetag = async () => {
    if (libraryRetagStarting || libraryRetagStarted) return;
    setLibraryRetagStarting(true);
    setLibraryRetagError(null);
    try {
      const res = await startLibraryRetag();
      setLibraryRetagStarted(true);
      setLibraryRetagStatus(res?.message || 'Library retag started.');
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setLibraryRetagError('A library retag is already running');
      } else {
        setLibraryRetagError(errorMessage(err, 'Failed to start library retag'));
      }
    } finally {
      setLibraryRetagStarting(false);
    }
  };

  const handleClose = () => {
    resetResult();
    setLibraryRetagStarting(false);
    setLibraryRetagStarted(false);
    setLibraryRetagStatus(null);
    setLibraryRetagError(null);
    onClose();
  };

  const footer = (
    <>
      <TapeDeckButton onClick={handleClose}>
        {result ? 'Done' : 'Cancel'}
      </TapeDeckButton>
      {!result && (
        <TapeDeckButton
          variant="amber"
          disabled={loading || applying || selectedIds.size === 0}
          onClick={() => void handleApply()}
          icon={applying ? <Loader2 className="h-4 w-4 animate-spin" /> : <Tag className="h-4 w-4" />}
        >
          {applying ? 'Retagging...' : `Retag selected (${selectedIds.size})`}
        </TapeDeckButton>
      )}
    </>
  );

  const displayError = error || libraryRetagError;

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={handleClose}
      title={modalTitle(scope)}
      subtitle={modalSubtitle(scope)}
      maxWidth="sm:max-w-4xl"
      footer={footer}
    >
      <div className="h-full sm:h-auto flex flex-col min-h-0 flex-1 gap-4 sm:block sm:flex-none sm:space-y-4">
        {loading && (
          <div className="flex flex-col items-center justify-center gap-2 py-14 text-xs font-mono uppercase tracking-widest text-[var(--text-secondary)]">
            <Loader2 className="h-6 w-6 animate-spin text-[var(--accent-amber)]" />
            <span>Scanning library audio tags against metadata...</span>
          </div>
        )}

        {libraryRetagStatus && (
          <div
            role="status"
            className="p-3 rounded-[3px] border border-status-success/50 bg-status-success/10 text-xs font-mono text-[var(--status-success)] flex items-center gap-2"
          >
            <Check className="h-4 w-4 shrink-0" />
            <span>{libraryRetagStatus}</span>
          </div>
        )}

        {displayError && (
          <div
            role="alert"
            className="p-3 rounded-[3px] border border-status-error/50 bg-status-error/10 text-xs font-mono text-[var(--status-error)]"
          >
            {displayError}
          </div>
        )}

        {isLibraryWide && !loading && !result && (
          <div
            role="note"
            className="p-3 rounded-[3px] border border-amber/50 bg-amber/10 text-xs font-mono text-[var(--accent-amber)] space-y-2.5"
          >
            <p className="leading-relaxed">
              Retag the whole library in the background — every file whose tags differ from the catalog. Run &quot;MusicBrainz Release Match&quot; on the Tasks page first so release IDs are written.
            </p>
            <div>
              <TapeDeckButton
                variant="amber"
                size="sm"
                icon={libraryRetagStarting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Tag className="h-3.5 w-3.5" />}
                disabled={libraryRetagStarting || libraryRetagStarted}
                onClick={() => void handleLibraryRetag()}
              >
                {libraryRetagStarted
                  ? 'Started — follow progress on the Tasks page'
                  : libraryRetagStarting
                  ? 'Starting...'
                  : 'Retag entire library'}
              </TapeDeckButton>
            </div>
          </div>
        )}


        {/* Success / Result State */}
        {result && (
          <div className="space-y-3">
            <div className="p-4 rounded-[4px] border border-[var(--border-default)] bg-[#141414] space-y-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-[var(--status-success)]">
                <Check className="h-4 w-4" />
                <span>Retag process completed</span>
              </div>
              <p className="text-xs font-mono text-[var(--text-secondary)]">
                Successfully retagged <span className="text-white font-bold">{result.retagged_count}</span> file
                {result.retagged_count === 1 ? '' : 's'}.
                {result.skipped_count > 0 && (
                  <span className="text-[var(--accent-amber)] ml-2">
                    ({result.skipped_count} skipped)
                  </span>
                )}
              </p>
            </div>

            {/* Per-file results */}
            {(result.results ?? []).length > 0 && (
              <div className="border border-[#222222] rounded-[4px] bg-[#0d0d0d] overflow-hidden max-h-60 overflow-y-auto divide-y divide-[#1c1c1c] text-xs font-mono">
                {(result.results ?? []).map((res) => (
                  <div key={res.file_id} className="p-2.5 flex items-center justify-between gap-3">
                    <span className="text-neutral-300 truncate font-mono text-tiny">{res.file_id}</span>
                    <div className="flex items-center gap-2 shrink-0">
                      {res.status === 'ok' && (
                        <span className="px-1.5 py-0.5 rounded-[2px] bg-green-950/80 border border-green-800/60 text-green-400 text-micro font-bold uppercase">
                          OK
                        </span>
                      )}
                      {res.status === 'skipped' && (
                        <span
                          className="px-1.5 py-0.5 rounded-[2px] bg-amber-950/80 border border-amber-800/60 text-amber-400 text-micro font-bold uppercase"
                          title={res.reason || undefined}
                        >
                          Skipped: {res.reason || 'Protected'}
                        </span>
                      )}
                      {res.status === 'error' && (
                        <span
                          className="px-1.5 py-0.5 rounded-[2px] bg-red-950/80 border border-red-800/60 text-red-400 text-micro font-bold uppercase"
                          title={res.reason || undefined}
                        >
                          Error: {res.reason || 'Failed'}
                        </span>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}

            {(result.errors ?? []).length > 0 && (
              <div className="p-3 rounded-[3px] border border-status-error/40 bg-status-error/10 space-y-1.5">
                <p className="text-xs font-bold text-[var(--status-error)] uppercase font-mono">
                  Errors ({(result.errors ?? []).length}):
                </p>
                <ul className="text-xs font-mono text-neutral-300 space-y-1 max-h-40 overflow-y-auto pl-4 list-disc">
                  {(result.errors ?? []).map((err, idx) => (
                    <li key={idx} className="break-all">
                      {err}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        {/* Preview Ready State */}
        {!loading && !result && (
          <>
            {items.length === 0 ? (
              <div className="py-12 text-center space-y-2">
                <Tag className="h-8 w-8 text-[var(--accent-amber)] mx-auto opacity-70" />
                <p className="text-sm font-medium text-white">All audio tags match library metadata</p>
                <p className="text-xs text-neutral-400 font-mono">
                  No differing tags found between audio files and the catalog.
                </p>
              </div>
            ) : (
              <div className="flex flex-col min-h-0 flex-1 gap-3 sm:block sm:flex-none sm:space-y-3">
                <FoldAway folded={folded}>
                  <div className="shrink-0 flex flex-wrap items-center justify-between gap-3 pb-2 text-xs font-mono">
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={selectAll}
                        className="text-neutral-400 hover:text-white transition-colors"
                      >
                        All
                      </button>
                      <span className="text-neutral-500">•</span>
                      <button
                        type="button"
                        onClick={selectNone}
                        className="text-neutral-400 hover:text-white transition-colors"
                      >
                        None
                      </button>
                    </div>

                    <div className="flex items-center gap-3">
                      <div className="flex items-center gap-1.5 text-neutral-300">
                        <Image className="h-3.5 w-3.5 text-neutral-400 shrink-0" />
                        <TactileSwitch
                          id={embedArtId}
                          name="retag-embed-art"
                          label="Embed artwork"
                          checked={embedArt}
                          onChange={setEmbedArt}
                        />
                      </div>

                      <TapeDeckButton
                        size="sm"
                        onClick={() => void reload()}
                        icon={<RefreshCw className="h-3 w-3" />}
                        title="Reload preview"
                      >
                        Refresh
                      </TapeDeckButton>
                    </div>
                  </div>
                </FoldAway>

                {/* Pinned Slim Toolbar */}
                <div className="shrink-0 flex items-center gap-2 flex-nowrap overflow-x-auto py-1.5 border-b border-[#222222] text-xs font-mono">
                  <SelectionCheckbox
                    name="retag-select-all"
                    checked={allSelected}
                    onChange={() => {
                      if (allSelected) selectNone();
                      else selectAll();
                    }}
                    label="Select all"
                    inline
                  />
                  <span className="text-neutral-300 whitespace-nowrap">Select all</span>
                  <span className="text-neutral-400 whitespace-nowrap">
                    <strong className="text-white">{selectedIds.size}</strong> of {items.length} files selected
                  </span>
                  {folded && (
                    <TapeDeckButton
                      size="xs"
                      onClick={reveal}
                      icon={<ChevronDown className="h-3 w-3" />}
                      className="ml-auto shrink-0"
                    >
                      Filters
                    </TapeDeckButton>
                  )}
                </div>

                {/* Virtualized List Container */}
                <div
                  ref={parentRef}
                  tabIndex={0}
                  role="region"
                  aria-label="Retag preview files (scrollable)"
                  className="virtual-scroll flex-1 min-h-[16rem] sm:flex-none sm:max-h-[min(500px,60vh)] overflow-y-auto border border-[#222222] rounded-[4px] bg-[#0d0d0d] p-1"
                >
                  <div
                    style={{
                      height: `${rowVirtualizer.getTotalSize()}px`,
                      width: '100%',
                      position: 'relative',
                    }}
                  >
                    {rowVirtualizer.getVirtualItems().map((virtualRow) => {
                      const item: RetagPreviewItem = items[virtualRow.index];
                      return (
                        <div
                          key={item.file_id}
                          data-index={virtualRow.index}
                          ref={rowVirtualizer.measureElement}
                          style={{
                            position: 'absolute',
                            top: 0,
                            left: 0,
                            width: '100%',
                            transform: `translateY(${virtualRow.start}px)`,
                          }}
                        >
                          <RetagRow
                            item={item}
                            isSelected={selectedIds.has(item.file_id)}
                            onToggleSelect={toggleSelect}
                          />
                        </div>
                      );
                    })}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </ObsidianModal>
  );
};
