import React, { useMemo, useRef, useState } from 'react';
import { AlertTriangle, ArrowRight, AudioLines, Check, ChevronDown, FileCheck, Link2, Loader2, RefreshCw, TriangleAlert } from 'lucide-react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { FoldAway, ListRow, ObsidianModal, SelectionCheckbox, StatusChip, TactileSwitch, TapeDeckButton, useFoldOnScroll, type ListRowAction } from '@/components/ui';
import { useRenamePreview } from '@/hooks/useRenamePreview';
import { useRenameRelink } from '@/hooks/useRenameRelink';
import { useRenameVerify } from '@/hooks/useRenameVerify';
import {
  relinkRenameBatch,
  type RenamePreviewItem,
  type RenameRelinkBatchItem,
} from '@/services/renameService';
import { errorMessage } from '@/services/apiClient';
import { reasonInfo } from './renameReasons';
import { CHIP_BASE, CHIP_RISKY, CHIP_SAFE } from './libraryChips';
import { RelinkConflictModal } from './RelinkConflictModal';

export interface RenameScope {
  artistId?: string;
  artistName?: string;
  albumId?: string;
  albumTitle?: string;
}

export interface RenameModalProps {
  scope: RenameScope | null;
  onClose: () => void;
  onRenamed?: () => void;
}

function modalSubtitle(scope: RenameScope | null): string {
  if (!scope) return 'Preview proposed file path changes';
  if (scope.albumTitle) return `Album: ${scope.albumTitle}`;
  if (scope.artistName) return `Artist: ${scope.artistName}`;
  return 'Entire library';
}

function modalTitle(scope: RenameScope | null): string {
  if (!scope) return 'Rename Files';
  if (scope.albumTitle) return `Rename Album Files`;
  if (scope.artistName) return `Rename Artist Files`;
  return 'Rename Files';
}

interface PathDiff {
  prefix: string;
  changed: string;
  suffix: string;
}

/** Split `proposed` into the part shared with `current` (prefix/suffix) and the differing middle. */
function diffPaths(current: string, proposed: string): PathDiff {
  const max = Math.min(current.length, proposed.length);
  let start = 0;
  while (start < max && current[start] === proposed[start]) start += 1;
  let end = 0;
  while (
    end < max - start &&
    current[current.length - 1 - end] === proposed[proposed.length - 1 - end]
  ) {
    end += 1;
  }
  return {
    prefix: proposed.slice(0, start),
    changed: proposed.slice(start, proposed.length - end),
    suffix: proposed.slice(proposed.length - end),
  };
}

function splitPath(filePath: string): { dir: string; name: string } {
  const sep = Math.max(filePath.lastIndexOf('/'), filePath.lastIndexOf('\\'));
  if (sep === -1) return { dir: '', name: filePath };
  return {
    dir: filePath.slice(0, sep),
    name: filePath.slice(sep + 1),
  };
}

interface RenameRowProps {
  item: RenamePreviewItem;
  isSelected: boolean;
  busy: boolean;
  onToggleSelect: (fileId: string) => void;
  onRelink: (fileId: string, targetTrackId: string) => void;
}

const RenameRow: React.FC<RenameRowProps> = React.memo(({
  item,
  isSelected,
  busy,
  onToggleSelect,
  onRelink,
}) => {
  const mismatch = item.verification?.status === 'mismatch';
  const currentParts = splitPath(item.current_path);
  const proposedParts = splitPath(item.proposed_path);
  const fullDiff = diffPaths(item.current_path, item.proposed_path);

  let titleNode: React.ReactNode = proposedParts.name;
  if (currentParts.name !== proposedParts.name) {
    const nameDiff = diffPaths(currentParts.name, proposedParts.name);
    if (nameDiff.changed) {
      titleNode = (
        <>
          {nameDiff.prefix}
          <mark className="rounded-[2px] bg-[#e5a00d]/25 px-0.5 font-semibold text-[#ffc94d]">
            {nameDiff.changed}
          </mark>
          {nameDiff.suffix}
        </>
      );
    }
  }

  let chips: React.ReactNode = null;
  if (mismatch) {
    chips = (
      <StatusChip tone="error" title="The audio is a different track">
        Different song
      </StatusChip>
    );
  } else if (item.reasons.length > 0) {
    const firstInfo = reasonInfo(item.reasons[0]);
    const extraCount = item.reasons.length - 1;
    chips = (
      <>
        <StatusChip tone={firstInfo.risky ? 'attention' : 'neutral'} title={firstInfo.help}>
          {firstInfo.label}
        </StatusChip>
        {extraCount > 0 && (
          <StatusChip tone="neutral">+{extraCount}</StatusChip>
        )}
      </>
    );
  }

  const targetTrackId = mismatch ? item.verification?.actual_track_id : undefined;
  const actions: ListRowAction[] | undefined = targetTrackId
    ? [
        {
          key: 'relink',
          label: 'Relink to this track',
          icon: busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Link2 className="h-3 w-3" />,
          disabled: busy,
          title: `Link this file to ${item.verification?.actual_title ?? 'that track'} instead of its current track`,
          onSelect: () => onRelink(item.file_id, targetTrackId),
        },
      ]
    : undefined;

  const details = (
    <div className="space-y-2">
      <div className="space-y-1 font-mono text-tiny leading-tight">
        <div className="flex items-start gap-1.5 text-neutral-400">
          <span className="shrink-0 text-micro uppercase text-neutral-500 font-bold">From:</span>
          <span className="break-all whitespace-normal">{item.current_path}</span>
        </div>
        <div className="flex items-start gap-1.5 text-[#e5a00d]/80">
          <ArrowRight className="mt-0.5 h-3 w-3 shrink-0 text-[#e5a00d]/70" />
          <span className="shrink-0 text-micro uppercase text-[#e5a00d]/80 font-bold">To:</span>
          <span className="break-all whitespace-normal">
            {fullDiff.prefix}
            {fullDiff.changed && (
              <mark className="rounded-[2px] bg-[#e5a00d]/25 px-0.5 font-semibold text-[#ffc94d]">
                {fullDiff.changed}
              </mark>
            )}
            {fullDiff.suffix}
          </span>
        </div>
      </div>

      {item.reasons.length > 0 && (
        <div className="flex flex-wrap gap-1">
          {item.reasons.map((code) => {
            const info = reasonInfo(code);
            return (
              <StatusChip
                key={code}
                tone={info.risky ? 'attention' : 'neutral'}
                title={info.help}
              >
                {info.label}
              </StatusChip>
            );
          })}
        </div>
      )}

      {mismatch && item.verification && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <p className="flex items-start gap-1.5 break-words font-mono text-tiny text-[var(--status-error)]">
            <TriangleAlert className="mt-0.5 h-3 w-3 shrink-0" />
            <span>
              Audio is actually: {item.verification.actual_title ?? 'unknown track'}
              {item.verification.actual_artist ? ` — ${item.verification.actual_artist}` : ''}
            </span>
          </p>
          {!item.verification.actual_track_id && (
            <span className="font-mono text-tiny text-[var(--text-muted)]">
              Not in your library — no track to relink to
            </span>
          )}
        </div>
      )}
    </div>
  );

  return (
    <ListRow
      as="div"
      className={`mb-1${isSelected ? ' ring-1 ring-[#e5a00d]/40' : ''}`}
      tone={mismatch ? 'attention' : 'default'}
      leading={
        <div title={mismatch ? 'Blocked: the audio is a different track' : undefined}>
          <SelectionCheckbox
            name={`rename-file-${item.file_id}`}
            checked={isSelected}
            disabled={mismatch}
            onChange={() => onToggleSelect(item.file_id)}
            label={`Select rename for ${item.proposed_path}`}
            inline
          />
        </div>
      }
      title={titleNode}
      titleText={item.proposed_path}
      subtitle={proposedParts.dir || undefined}
      chips={chips}
      actions={actions}
      primaryActionKey={actions ? 'relink' : undefined}
      details={details}
    />
  );
});

RenameRow.displayName = 'RenameRow';

export const RenameModal: React.FC<RenameModalProps> = ({ scope, onClose, onRenamed }) => {
  const isOpen = scope !== null;
  const {
    items,
    total,
    truncated,
    filteredItems,
    reasonCounts,
    activeReasons,
    toggleReason,
    clearReasons,
    selectSafe,
    allPreviewItems,
    loading,
    applying,
    error,
    selectedIds,
    toggleSelect,
    selectAll,
    selectNone,
    apply,
    result,
    reload,
    refreshFiles,
    resetResult,
    riskyIds,
    safetyWarnings,
  } = useRenamePreview({
    artistId: scope?.artistId,
    albumId: scope?.albumId,
    enabled: isOpen,
  });

  const verifyingFileIdsRef = useRef<string[]>([]);

  const {
    status: verifyStatus,
    starting: verifyStarting,
    error: verifyError,
    start: startVerify,
  } = useRenameVerify({
    enabled: isOpen,
    onFinished: () => {
      const ids = verifyingFileIdsRef.current;
      if (ids.length > 0) {
        void refreshFiles(ids);
        verifyingFileIdsRef.current = [];
      } else {
        void reload();
      }
    },
  });
  const verifyRunning = verifyStatus?.running === true;
  const keyMissing = verifyStatus?.api_key_set === false;
  const verifyDisabled = riskyIds.length === 0 || verifyRunning || verifyStarting || keyMissing;
  const verifyTitle = keyMissing
    ? 'Set an AcoustID API key in Settings → Media Management'
    : 'Fingerprint the audio of risky renames and compare it with the linked track';

  const {
    busyFileId,
    conflict,
    error: relinkError,
    preferQuality,
    setPreferQuality,
    relink,
    resolve: resolveConflict,
    dismissConflict,
  } = useRenameRelink({
    onRelinked: (fileId, res) => {
      const ids: string[] = [fileId];
      if (res.kept_file_id) ids.push(res.kept_file_id);
      if (res.recycled_file_id) ids.push(res.recycled_file_id);
      void refreshFiles(ids);
    },
  });

  const suggestedRelinkItems = useMemo(() => {
    return items.filter(
      (item) =>
        selectedIds.has(item.file_id) &&
        item.verification?.status === 'mismatch' &&
        Boolean(item.verification?.actual_track_id)
    );
  }, [items, selectedIds]);
  const suggestedCount = suggestedRelinkItems.length;

  const [batchRelinking, setBatchRelinking] = useState<boolean>(false);
  const [batchRelinkSummary, setBatchRelinkSummary] = useState<{
    relinked: number;
    conflictsSkipped: number;
    errors: number;
    errorMessages: string[];
  } | null>(null);
  const [batchRelinkError, setBatchRelinkError] = useState<string | null>(null);

  const handleBatchRelink = async () => {
    if (suggestedRelinkItems.length === 0 || batchRelinking) return;

    setBatchRelinking(true);
    setBatchRelinkError(null);
    setBatchRelinkSummary(null);

    const conflictChoice: 'prefer_quality' | 'skip' = preferQuality ? 'prefer_quality' : 'skip';
    const batchItems: RenameRelinkBatchItem[] = suggestedRelinkItems.map((item) => ({
      file_id: item.file_id,
      target_track_id: item.verification!.actual_track_id!,
    }));

    const BATCH_SIZE = 500;
    const chunks: RenameRelinkBatchItem[][] = [];
    for (let i = 0; i < batchItems.length; i += BATCH_SIZE) {
      chunks.push(batchItems.slice(i, i + BATCH_SIZE));
    }

    let relinked = 0;
    let conflictsSkipped = 0;
    let errors = 0;
    const errorMessages: string[] = [];
    const affectedIds = new Set<string>();

    try {
      for (const chunk of chunks) {
        const res = await relinkRenameBatch({
          items: chunk,
          conflict: conflictChoice,
        });
        relinked += res.relinked;
        conflictsSkipped += res.conflicts_skipped;
        errors += res.errors;

        for (const r of res.results) {
          if (r.file_id) affectedIds.add(r.file_id);
          if (r.kept_file_id) affectedIds.add(r.kept_file_id);
          if (r.recycled_file_id) affectedIds.add(r.recycled_file_id);
          if (r.status === 'error' && r.message) {
            errorMessages.push(r.message);
          }
        }
      }

      setBatchRelinkSummary({
        relinked,
        conflictsSkipped,
        errors,
        errorMessages,
      });

      if (affectedIds.size > 0) {
        await refreshFiles(Array.from(affectedIds));
      }
    } catch (err: unknown) {
      setBatchRelinkError(errorMessage(err, 'Failed to relink suggested tracks'));
    } finally {
      setBatchRelinking(false);
    }
  };

  const handleReload = async () => {
    setBatchRelinkSummary(null);
    setBatchRelinkError(null);
    await reload();
  };

  const parentRef = useRef<HTMLDivElement | null>(null);
  const { folded, reveal } = useFoldOnScroll(parentRef);

  const rowVirtualizer = useVirtualizer({
    count: filteredItems.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => 56,
    overscan: 8,
  });

  const selectedInView = filteredItems.reduce(
    (n, item) => (selectedIds.has(item.file_id) ? n + 1 : n),
    0
  );
  const allSelected = filteredItems.length > 0 && selectedInView === filteredItems.length;
  const reasonCodes = Object.keys(reasonCounts).sort((a, b) => reasonCounts[b] - reasonCounts[a]);

  const handleApply = async () => {
    const res = await apply();
    if (res && res.renamed_count > 0 && onRenamed) {
      onRenamed();
    }
  };

  const handleClose = () => {
    setBatchRelinkSummary(null);
    setBatchRelinkError(null);
    resetResult();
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
          icon={applying ? <Loader2 className="h-4 w-4 animate-spin" /> : <FileCheck className="h-4 w-4" />}
        >
          {applying ? 'Renaming...' : `Rename selected (${selectedIds.size})`}
        </TapeDeckButton>
      )}
    </>
  );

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
            <span>Scanning filenames against naming pattern...</span>
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="p-3 rounded-[3px] border border-status-error/50 bg-status-error/10 text-xs font-mono text-[var(--status-error)]"
          >
            {error}
          </div>
        )}

        {/* Success / Result State */}
        {result && (
          <div className="space-y-3">
            <div className="p-4 rounded-[4px] border border-[var(--border-default)] bg-[#141414] space-y-2">
              <div className="flex items-center gap-2 text-sm font-semibold text-[var(--status-success)]">
                <Check className="h-4 w-4" />
                <span>Rename completed</span>
              </div>
              <p className="text-xs font-mono text-[var(--text-secondary)]">
                Successfully renamed <span className="text-white font-bold">{result.renamed_count}</span> file
                {result.renamed_count === 1 ? '' : 's'}.
              </p>
            </div>

            {result.blocked_count > 0 && (
              <p className="p-3 rounded-[3px] border border-[#e5a00d]/40 bg-[#e5a00d]/10 text-xs font-mono text-[#ffc94d]">
                {result.blocked_count} file{result.blocked_count === 1 ? '' : 's'} skipped — the audio is a
                different track
              </p>
            )}

            {result.errors.length > 0 && (
              <div className="p-3 rounded-[3px] border border-status-error/40 bg-status-error/10 space-y-1.5">
                <p className="text-xs font-bold text-[var(--status-error)] uppercase font-mono">
                  Errors ({result.errors.length}):
                </p>
                <ul className="text-xs font-mono text-neutral-300 space-y-1 max-h-40 overflow-y-auto pl-4 list-disc">
                  {result.errors.map((err, idx) => (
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
                <FileCheck className="h-8 w-8 text-[var(--accent-amber)] mx-auto opacity-70" />
                <p className="text-sm font-medium text-white">All files match the naming template</p>
                <p className="text-xs text-neutral-400 font-mono">
                  {allPreviewItems.length > 0
                    ? `All ${allPreviewItems.length} scanned files are already organized in their destination paths.`
                    : 'No library files found to rename.'}
                </p>
              </div>
            ) : (
              <div className="flex flex-col min-h-0 flex-1 gap-3 sm:block sm:flex-none sm:space-y-3">
                <FoldAway folded={folded}>
                  <div className="space-y-3">
                    {safetyWarnings.length > 0 && (
                      <div
                        role="note"
                        className="p-3 rounded-[3px] border border-amber/50 bg-amber/10 text-xs font-mono text-[var(--accent-amber)] space-y-1"
                      >
                        <div className="flex items-start gap-2">
                          <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5" />
                          <div className="space-y-1">
                            {safetyWarnings.map((warning, idx) => (
                              <p key={idx} className="text-xs font-mono">
                                {warning}
                              </p>
                            ))}
                          </div>
                        </div>
                      </div>
                    )}

                    <p className="text-xs font-mono text-neutral-400">
                      {truncated ? (
                        <>
                          Showing <strong className="text-white">{items.length}</strong> of{' '}
                          <strong className="text-[var(--accent-amber)]">{total}</strong> proposed moves — apply these, then run the
                          preview again for the rest.
                        </>
                      ) : (
                        <>
                          Showing <strong className="text-white">{items.length}</strong> proposed move
                          {items.length === 1 ? '' : 's'}
                        </>
                      )}
                    </p>

                    {/* Reason filter bar */}
                    <div
                      role="group"
                      aria-label="Filter by reason"
                      className="tab-strip overflow-x-auto pb-0.5"
                    >
                      {reasonCodes.map((code) => {
                        const info = reasonInfo(code);
                        const active = activeReasons.has(code);
                        return (
                          <button
                            key={code}
                            type="button"
                            aria-pressed={active}
                            title={info.help}
                            onClick={() => toggleReason(code)}
                            className={`${CHIP_BASE} cursor-pointer transition-colors ${
                              active
                                ? 'border-[#e5a00d] bg-[#e5a00d] text-black font-bold'
                                : info.risky
                                  ? `${CHIP_RISKY} hover:border-[#e5a00d]`
                                  : `${CHIP_SAFE} hover:text-white hover:border-[#3a3a3a]`
                            }`}
                          >
                            {info.label} · {reasonCounts[code]}
                          </button>
                        );
                      })}
                      {activeReasons.size > 0 && (
                        <button
                          type="button"
                          onClick={clearReasons}
                          className={`${CHIP_BASE} cursor-pointer border-transparent text-neutral-400 hover:text-white underline`}
                        >
                          Clear filter
                        </button>
                      )}
                    </div>

                    {/* Toolbar Options */}
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-mono">
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={selectSafe}
                          title="Select only the cosmetic, low-risk moves"
                          className="text-neutral-400 hover:text-white transition-colors"
                        >
                          Select safe only
                        </button>
                        <span className="text-neutral-500">•</span>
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
                      <div className="flex flex-wrap items-center gap-2 text-neutral-400">
                        <TactileSwitch
                          name="rename-relink-prefer-quality"
                          label="Keep the higher-quality file when the right track already has one"
                          title="Off: ask each time the right track already has a file (skipped conflicts are reported in batch relink)"
                          checked={preferQuality}
                          onChange={setPreferQuality}
                          className="max-w-[18rem] text-tiny leading-tight"
                        />
                        <TapeDeckButton
                          size="sm"
                          disabled={verifyDisabled}
                          title={verifyTitle}
                          onClick={() => {
                            verifyingFileIdsRef.current = riskyIds;
                            void startVerify(riskyIds);
                          }}
                          icon={
                            verifyRunning || verifyStarting ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <AudioLines className="h-3 w-3" />
                            )
                          }
                        >
                          Verify risky ({riskyIds.length})
                        </TapeDeckButton>
                        <TapeDeckButton size="sm" onClick={() => void handleReload()} icon={<RefreshCw className="h-3 w-3" />} title="Reload preview">
                          Refresh
                        </TapeDeckButton>
                      </div>
                    </div>
                  </div>
                </FoldAway>

                {/* Pinned Slim Toolbar */}
                <div className="shrink-0 flex items-center gap-2 flex-nowrap overflow-x-auto py-1.5 border-b border-[#222222] text-xs font-mono">
                  <SelectionCheckbox
                    name="rename-select-all"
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
                  <TapeDeckButton
                    size="xs"
                    disabled={suggestedCount === 0 || batchRelinking}
                    title={
                      suggestedCount === 0
                        ? 'No selected audio mismatches with known library tracks'
                        : `Relink ${suggestedCount} selected audio mismatches to their identified tracks`
                    }
                    onClick={() => void handleBatchRelink()}
                    className="shrink-0"
                    icon={
                      batchRelinking ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Link2 className="h-3 w-3" />
                      )
                    }
                  >
                    Relink suggested ({suggestedCount})
                  </TapeDeckButton>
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

                {verifyRunning && verifyStatus && (
                  <div className="shrink-0 space-y-1 text-xs font-mono text-neutral-300" aria-live="polite">
                    <p>
                      Verifying audio… {verifyStatus.done}/{verifyStatus.total}
                    </p>
                    <div className="h-1 w-full overflow-hidden rounded-[2px] bg-[#1c1c1c]">
                      <div
                        role="progressbar"
                        aria-label="Audio verification progress"
                        aria-valuemin={0}
                        aria-valuenow={verifyStatus.done}
                        aria-valuemax={verifyStatus.total}
                        className="h-full bg-[#e5a00d] transition-[width]"
                        style={{
                          width: `${verifyStatus.total > 0 ? Math.min(100, (verifyStatus.done / verifyStatus.total) * 100) : 0}%`,
                        }}
                      />
                    </div>
                  </div>
                )}
                {!verifyRunning && verifyStatus && verifyStatus.finished_at != null && (
                  <div className="shrink-0 space-y-0.5 text-xs font-mono text-neutral-400">
                    <p>
                      {verifyStatus.verified} verified · {verifyStatus.mismatched} mismatched ·{' '}
                      {verifyStatus.unknown} unknown · {verifyStatus.errors} errors
                    </p>
                    {verifyStatus.message && <p className="text-[#ffc94d]">{verifyStatus.message}</p>}
                  </div>
                )}
                {verifyError && (
                  <p role="alert" className="shrink-0 text-xs font-mono text-[var(--status-error)]">
                    {verifyError}
                  </p>
                )}
                {relinkError && (
                  <p role="alert" className="shrink-0 text-xs font-mono text-[var(--status-error)]">
                    {relinkError}
                  </p>
                )}
                {batchRelinkError && (
                  <p role="alert" className="shrink-0 text-xs font-mono text-[var(--status-error)]">
                    {batchRelinkError}
                  </p>
                )}
                {batchRelinkSummary && (
                  <div className="shrink-0 space-y-1 text-xs font-mono text-neutral-300">
                    <p>
                      Relinked {batchRelinkSummary.relinked} · skipped {batchRelinkSummary.conflictsSkipped}{' '}
                      (right track already has a file) · {batchRelinkSummary.errors} errors
                    </p>
                    {batchRelinkSummary.errorMessages.length > 0 && (
                      <ul className="text-[var(--status-error)] space-y-0.5 max-h-32 overflow-y-auto pl-4 list-disc">
                        {batchRelinkSummary.errorMessages.map((msg, i) => (
                          <li key={i} className="break-all">
                            {msg}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}

                {/* Virtualized List Container */}
                <div
                  ref={parentRef}
                  tabIndex={0}
                  role="region"
                  aria-label="Rename preview files (scrollable)"
                  className="virtual-scroll flex-1 min-h-[16rem] sm:flex-none sm:max-h-[min(450px,55vh)] overflow-y-auto border border-[#222222] rounded-[4px] bg-[#0d0d0d] p-1"
                >
                  <div
                    style={{
                      height: `${rowVirtualizer.getTotalSize()}px`,
                      width: '100%',
                      position: 'relative',
                    }}
                  >
                    {rowVirtualizer.getVirtualItems().map((virtualRow) => {
                      const item: RenamePreviewItem = filteredItems[virtualRow.index];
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
                          <RenameRow
                            item={item}
                            isSelected={selectedIds.has(item.file_id)}
                            busy={busyFileId === item.file_id}
                            onToggleSelect={toggleSelect}
                            onRelink={(fileId, target) => void relink(fileId, target)}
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

      <RelinkConflictModal
        conflict={conflict}
        busy={busyFileId !== null}
        onCancel={dismissConflict}
        onKeepExisting={() => void resolveConflict('keep_existing')}
        onKeepIncoming={() => void resolveConflict('keep_incoming')}
      />
    </ObsidianModal>
  );
};
