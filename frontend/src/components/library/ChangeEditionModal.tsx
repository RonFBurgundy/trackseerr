import React, { useEffect, useId, useMemo, useState } from 'react';
import { CheckCircle2, Disc3, FileText, Loader2, Tag } from 'lucide-react';
import { ConfirmDialog, ListRow, ObsidianModal, StatusChip, type StatusTone, TapeDeckButton } from '@/components/ui';
import { inputClass, labelClass } from '@/components/settings/formClasses';
import { useAlbumEditions } from '@/hooks/useAlbumEditions';
import { errorMessage } from '@/services/apiClient';
import type { AlbumEdition, AlbumEditionPreviewRow, AlbumItem } from '@/types/models';

export interface ChangeEditionModalProps {
  isOpen: boolean;
  album: AlbumItem;
  onClose: () => void;
  onApplied: () => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onRename?: () => void;
  onRetag?: () => void;
}

type PreviewAction = AlbumEditionPreviewRow['action'];

interface ActionMeta {
  tone: StatusTone;
  label: string;
}

const ACTION_ORDER: ReadonlyArray<PreviewAction> = ['update', 'add', 'remove', 'keep', 'same'];

const ACTION_META: Readonly<Record<PreviewAction, ActionMeta>> = {
  update: { tone: 'info', label: 'Renumbered or renamed' },
  add: { tone: 'success', label: 'Added' },
  remove: { tone: 'error', label: 'Removed (no file)' },
  keep: { tone: 'attention', label: 'Kept (not on this edition)' },
  same: { tone: 'neutral', label: 'Unchanged' },
};

function formatEditionOption(edition: AlbumEdition): string {
  const rawDate = edition.earliest_date || edition.date;
  const year = rawDate ? rawDate.slice(0, 4) : 'No date';
  const countries =
    edition.countries && edition.countries.length > 0
      ? edition.countries
      : edition.country
        ? [edition.country]
        : [];
  const countryText = countries.join(', ') || 'Unknown country';
  const trackCount = edition.track_count ?? 0;
  const discCount = edition.disc_track_counts?.length ?? 0;
  const discText = discCount > 1 ? ` on ${discCount} discs` : '';
  const filesText = `${edition.files_matched}/${edition.files_total} of your files fit`;
  const releaseText = edition.release_count > 1 ? ` · ${edition.release_count} releases` : '';
  const currentText = edition.is_current ? ' · current' : '';
  return `${year} · ${countryText} · ${trackCount} songs${discText} · ${filesText}${releaseText}${currentText}`;
}

function formatPos(disc: number | null | undefined, num: number | null | undefined): string | null {
  if (num === null || num === undefined) return null;
  const d = disc && disc > 0 ? disc : 1;
  return `${d}-${String(num).padStart(2, '0')}`;
}

function rowTitle(row: AlbumEditionPreviewRow): string {
  if (row.action === 'remove' || row.action === 'keep') {
    return row.current_title ?? row.new_title ?? 'Untitled';
  }
  return row.new_title ?? row.current_title ?? 'Untitled';
}

function rowSubtitle(row: AlbumEditionPreviewRow): string | undefined {
  const oldPos = formatPos(row.current_disc, row.current_number);
  const newPos = formatPos(row.new_disc, row.new_number);
  const parts: string[] = [];

  if (row.action === 'update') {
    if (oldPos && newPos && oldPos !== newPos) {
      parts.push(`${oldPos} → ${newPos}`);
    } else if (newPos ?? oldPos) {
      parts.push((newPos ?? oldPos)!);
    }
    if (row.current_title && row.new_title && row.current_title !== row.new_title) {
      parts.push(`was "${row.current_title}"`);
    }
  } else if (row.action === 'add') {
    if (newPos) parts.push(newPos);
  } else if (row.action === 'remove') {
    if (oldPos) parts.push(oldPos);
  } else if (row.action === 'keep') {
    if (oldPos) parts.push(oldPos);
    if (row.reason) parts.push(row.reason);
  } else {
    const pos = newPos ?? oldPos;
    if (pos) parts.push(pos);
  }

  if (row.conflict && row.action !== 'keep' && row.reason) {
    parts.push(row.reason);
  }

  return parts.length > 0 ? parts.join(' · ') : undefined;
}

/** Pick which MusicBrainz release edition an album's files come from, preview tracklist changes, and apply it. */
export const ChangeEditionModal: React.FC<ChangeEditionModalProps> = ({
  isOpen,
  album,
  onClose,
  onApplied,
  onToast,
  onRename,
  onRetag,
}) => {
  const editionSelectId = useId();
  const {
    loading,
    error,
    editions,
    pinned,
    musicbrainzUnavailable,
    selectedReleaseId,
    setSelectedReleaseId,
    preview,
    previewLoading,
    previewError,
    applying,
    apply,
  } = useAlbumEditions(isOpen ? album.id : null);

  const [showUnchanged, setShowUnchanged] = useState<boolean>(false);
  const [confirmOpen, setConfirmOpen] = useState<boolean>(false);
  const [doneSummary, setDoneSummary] = useState<Record<string, number> | null>(null);

  useEffect(() => {
    if (!isOpen) {
      setShowUnchanged(false);
      setConfirmOpen(false);
      setDoneSummary(null);
    }
  }, [isOpen]);

  const rows = preview?.rows ?? [];
  const changedRows = useMemo(() => rows.filter((r) => r.action !== 'same'), [rows]);
  const unchangedRows = useMemo(() => rows.filter((r) => r.action === 'same'), [rows]);
  const visibleRows = showUnchanged ? rows : changedRows;

  const summary = preview?.summary ?? {};
  const removeCount = summary.remove ?? 0;
  const selectedEdition = editions.find((e) => e.release_id === selectedReleaseId) ?? null;
  const hasChanges =
    (summary.update ?? 0) > 0 ||
    (summary.add ?? 0) > 0 ||
    (summary.remove ?? 0) > 0 ||
    (summary.keep ?? 0) > 0;
  const isCurrentPinnedNoChanges = Boolean(pinned && selectedEdition?.is_current && preview && !hasChanges);
  const hasFiles = (album.track_file_count ?? 0) > 0;

  const runApply = async (): Promise<void> => {
    try {
      const result = await apply();
      setConfirmOpen(false);
      if (!result) return;
      const updated = result.update ?? 0;
      const added = result.add ?? 0;
      const removed = result.remove ?? 0;
      onToast(`Edition changed: ${updated} updated, ${added} added, ${removed} removed`, 'ok');
      setDoneSummary(result);
      onApplied();
    } catch (err: unknown) {
      setConfirmOpen(false);
      onToast(errorMessage(err, 'Failed to change edition'), 'error');
    }
  };

  const handleApplyClick = (): void => {
    if (removeCount > 0) {
      setConfirmOpen(true);
    } else {
      void runApply();
    }
  };

  const footer = doneSummary ? (
    <div className="flex w-full flex-wrap items-center justify-end gap-2">
      {hasFiles && onRename && (
        <TapeDeckButton type="button" size="sm" icon={<FileText className="h-3.5 w-3.5" />} onClick={onRename}>
          Rename files…
        </TapeDeckButton>
      )}
      {hasFiles && onRetag && (
        <TapeDeckButton type="button" size="sm" icon={<Tag className="h-3.5 w-3.5" />} onClick={onRetag}>
          Retag files…
        </TapeDeckButton>
      )}
      <TapeDeckButton type="button" size="sm" variant="amber" onClick={onClose}>
        Done
      </TapeDeckButton>
    </div>
  ) : (
    <div className="flex w-full items-center justify-end gap-2">
      <TapeDeckButton type="button" size="sm" disabled={applying} onClick={onClose}>
        Cancel
      </TapeDeckButton>
      <TapeDeckButton
        type="button"
        size="sm"
        variant="amber"
        disabled={
          loading ||
          previewLoading ||
          applying ||
          musicbrainzUnavailable ||
          !selectedReleaseId ||
          Boolean(error) ||
          Boolean(previewError) ||
          !preview ||
          isCurrentPinnedNoChanges
        }
        onClick={handleApplyClick}
        icon={applying ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Disc3 className="h-3.5 w-3.5" />}
      >
        Apply edition
      </TapeDeckButton>
    </div>
  );

  return (
    <>
      <ObsidianModal
        isOpen={isOpen}
        onClose={onClose}
        title="Change edition"
        subtitle={`${album.title}${album.artist_name ? ` • ${album.artist_name}` : ''}`}
        maxWidth="sm:max-w-3xl"
        footer={footer}
      >
        <div className="h-full sm:h-auto flex flex-col min-h-0 flex-1 gap-3">
          {doneSummary ? (
            <div className="flex flex-col items-center justify-center gap-3 py-10 text-center">
              <CheckCircle2 className="h-8 w-8 text-[var(--status-success)]" />
              <p className="text-sm text-white">
                Edition changed: {doneSummary.update ?? 0} updated, {doneSummary.add ?? 0} added,{' '}
                {doneSummary.remove ?? 0} removed
              </p>
              {hasFiles && (onRename || onRetag) && (
                <p className="text-xs font-mono text-[var(--text-secondary)]">
                  You can rename or retag your files to match the new edition.
                </p>
              )}
            </div>
          ) : (
            <>
              <p className="text-xs font-mono text-[var(--text-secondary)]">
                Pick the edition your files are from. Songs are renumbered, missing ones added, and the album keeps this
                edition from now on.
              </p>

              {loading && (
                <div className="flex flex-col items-center justify-center gap-2 py-14 text-xs font-mono uppercase tracking-widest text-[var(--text-secondary)]">
                  <Loader2 className="h-6 w-6 animate-spin text-[var(--accent-amber)]" />
                  <span>Loading editions...</span>
                </div>
              )}

              {!loading && error && <p className="py-6 text-center text-sm text-[var(--status-error)]">{error}</p>}

              {!loading && !error && musicbrainzUnavailable && (
                <p className="py-6 text-center text-sm text-[var(--status-error)]">
                  MusicBrainz isn&apos;t answering right now. Try again in a minute.
                </p>
              )}

              {!loading && !error && !musicbrainzUnavailable && editions.length === 0 && (
                <p className="py-6 text-center text-sm text-[var(--text-secondary)]">
                  No editions found on MusicBrainz.
                </p>
              )}

              {!loading && !error && !musicbrainzUnavailable && editions.length > 0 && (
                <>
                  <div className="shrink-0">
                    <label htmlFor={editionSelectId} className={labelClass}>
                      Edition
                    </label>
                    <select
                      id={editionSelectId}
                      name="edition"
                      value={selectedReleaseId ?? ''}
                      disabled={applying}
                      onChange={(e) => {
                        setSelectedReleaseId(e.target.value);
                        setShowUnchanged(false);
                      }}
                      className={inputClass}
                    >
                      {editions.map((edition) => (
                        <option key={edition.release_id} value={edition.release_id}>
                          {formatEditionOption(edition)}
                        </option>
                      ))}
                    </select>
                  </div>

                  {previewLoading && (
                    <div className="flex items-center justify-center gap-2 py-10 text-xs font-mono text-[var(--text-secondary)]">
                      <Loader2 className="h-4 w-4 animate-spin text-[var(--accent-amber)]" />
                      <span>Previewing tracklist changes...</span>
                    </div>
                  )}

                  {!previewLoading && previewError && (
                    <p className="py-4 text-center text-sm text-[var(--status-error)]">{previewError}</p>
                  )}

                  {!previewLoading && !previewError && preview && (
                    <>
                      <div className="shrink-0 flex flex-wrap items-center gap-1.5">
                        {ACTION_ORDER.map((action) => {
                          const count = summary[action] ?? 0;
                          if (count <= 0) return null;
                          const meta = ACTION_META[action];
                          return (
                            <StatusChip key={action} tone={meta.tone}>
                              {`${count} ${meta.label}`}
                            </StatusChip>
                          );
                        })}
                        {unchangedRows.length > 0 && (
                          <button
                            type="button"
                            onClick={() => setShowUnchanged((v) => !v)}
                            className="ml-auto text-xs font-mono text-[var(--accent-amber)] hover:underline cursor-pointer"
                          >
                            {showUnchanged ? `Hide unchanged (${unchangedRows.length})` : `Show unchanged (${unchangedRows.length})`}
                          </button>
                        )}
                      </div>

                      {visibleRows.length === 0 ? (
                        <p className="py-6 text-center text-xs font-mono text-[var(--text-secondary)]">
                          No tracklist changes on this edition.
                        </p>
                      ) : (
                        <div className="space-y-1">
                          {visibleRows.map((row, idx) => {
                            const meta = ACTION_META[row.action];
                            const title = rowTitle(row);
                            const subtitle = rowSubtitle(row);
                            return (
                              <ListRow
                                key={`${row.track_id ?? 'new'}-${row.recording_id ?? 'none'}-${row.action}-${idx}`}
                                as="div"
                                className="mb-1"
                                tone={row.action === 'same' ? 'dim' : row.action === 'keep' ? 'attention' : 'default'}
                                title={title}
                                titleText={title}
                                subtitle={subtitle}
                                chips={<StatusChip tone={meta.tone}>{meta.label}</StatusChip>}
                              />
                            );
                          })}
                        </div>
                      )}
                    </>
                  )}
                </>
              )}
            </>
          )}
        </div>
      </ObsidianModal>

      <ConfirmDialog
        isOpen={confirmOpen}
        title={`Remove ${removeCount} ${removeCount === 1 ? 'song' : 'songs'} with no file from this album?`}
        confirmLabel="Apply edition"
        onConfirm={() => void runApply()}
        onCancel={() => setConfirmOpen(false)}
        busy={applying}
      >
        <p className="text-xs sm:text-sm font-mono text-neutral-300">
          {`Switching to this edition will remove ${removeCount} ${removeCount === 1 ? 'song' : 'songs'} that have no file on disk.`}
        </p>
      </ConfirmDialog>
    </>
  );
};
