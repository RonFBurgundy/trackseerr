import React, { useEffect, useId, useState } from 'react';
import { Fingerprint, Loader2 } from 'lucide-react';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { errorMessage } from '@/services/apiClient';
import { searchManualImportTargets } from '@/services/manualImportService';
import { ListRow, SelectionCheckbox, StatusChip, TapeDeckButton, type ListRowAction, type StatusTone } from '@/components/ui';
import type { ManualImportRow, ManualImportSearchHit, MatchStrength } from '@/types/manualImport';

const STRENGTH_TONE: Record<MatchStrength, StatusTone> = {
  strong: 'success',
  weak: 'attention',
  none: 'neutral',
};

const SEARCH_DEBOUNCE_MS = 300;
const labelClass = 'block text-micro uppercase tracking-widest font-mono text-[var(--text-muted)] mb-1';
const controlClass =
  'w-full min-h-[36px] px-2.5 rounded-[3px] bg-[var(--bg-surface-elevated)] border border-[var(--border-default)] text-compact text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-amber)] disabled:opacity-50';

interface AlbumSearchProps {
  artist: string | null;
  onPick: (hit: ManualImportSearchHit) => void;
  onCancel: () => void;
}

function hitKey(h: ManualImportSearchHit, index: number): string {
  return `${h.kind}:${h.album_id ?? ''}:${h.release_group_id ?? ''}:${h.recording_id ?? ''}:${index}`;
}

/** Inline album & song search (debounced) used to repoint one row at a different target. */
const AlbumSearch: React.FC<AlbumSearchProps> = ({ artist, onPick, onCancel }) => {
  const inputId = useId();
  const [query, setQuery] = useState<string>('');
  const debounced = useDebouncedValue(query.trim(), SEARCH_DEBOUNCE_MS);
  const [hits, setHits] = useState<ManualImportSearchHit[]>([]);
  const [mbUnavailable, setMbUnavailable] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (debounced.length < 2) {
      setHits([]);
      setMbUnavailable(false);
      return undefined;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    searchManualImportTargets(debounced, artist, controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setHits(res.hits);
          setMbUnavailable(res.musicbrainz_unavailable);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return;
        setError(errorMessage(err, 'Search failed'));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [debounced, artist]);

  return (
    <div className="mt-2 p-2 rounded-[3px] border border-[var(--border-default)] bg-[var(--bg-canvas)]">
      <label htmlFor={inputId} className={labelClass}>
        Search albums or songs
      </label>
      <div className="flex items-center gap-1.5">
        <input
          id={inputId}
          name="manual-import-album-search"
          type="search"
          autoFocus
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Album, song or artist"
          className={controlClass}
        />
        <TapeDeckButton size="sm" onClick={onCancel}>
          Cancel
        </TapeDeckButton>
      </div>
      {loading && (
        <p className="mt-1.5 flex items-center gap-1.5 text-tiny font-mono text-[var(--text-muted)]">
          <Loader2 className="h-3 w-3 animate-spin" /> Searching
        </p>
      )}
      {error && <p className="mt-1.5 text-tiny font-mono text-[var(--status-error)]">{error}</p>}
      {!loading && !error && mbUnavailable && debounced.length >= 2 && (
        <p className="mt-1.5 text-tiny font-mono text-[var(--text-muted)]">
          MusicBrainz isn&apos;t answering; showing your library only
        </p>
      )}
      {!loading && !error && debounced.length >= 2 && hits.length === 0 && (
        <p className="mt-1.5 text-tiny font-mono text-[var(--text-muted)]">Nothing found</p>
      )}
      {hits.length > 0 && (
        <ul className="mt-1.5 max-h-40 overflow-y-auto divide-y divide-[var(--border-subtle)]">
          {hits.map((h, index) => (
            <li key={hitKey(h, index)}>
              <button
                type="button"
                onClick={() => onPick(h)}
                className="w-full min-h-[36px] px-2 text-left text-xs text-[var(--text-primary)] hover:bg-[var(--bg-card-hover)]"
              >
                {h.kind === 'library_album' && (
                  <>
                    {h.title ?? ''} &mdash; {h.artist_name ?? 'Unknown Artist'}
                    {h.year ? ` (${h.year})` : ''}
                    <span className="text-[var(--text-muted)]"> &middot; In your library</span>
                  </>
                )}
                {h.kind === 'mb_album' && (
                  <>
                    {h.title ?? ''} &mdash; {h.artist_name ?? 'Unknown Artist'}
                    {h.year ? ` (${h.year})` : ''}
                    <span className="text-[var(--text-muted)]"> &middot; MusicBrainz album</span>
                  </>
                )}
                {h.kind === 'mb_song' && (
                  <>
                    {h.title ?? ''} &mdash; {h.artist_name ?? 'Unknown Artist'}
                    <span className="text-[var(--text-muted)]">
                      {h.album_title ? ` · on ${h.album_title}` : ''} &middot; MusicBrainz song
                    </span>
                  </>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
};

export interface ManualImportRowViewProps {
  row: ManualImportRow;
  duplicate: boolean;
  disabled: boolean;
  onToggle: (key: string) => void;
  onSelectTrack: (key: string, trackId: string | null) => void;
  onPickTarget: (key: string, hit: ManualImportSearchHit) => Promise<void>;
  onChangeEdition: (key: string, releaseId: string) => Promise<void>;
  onIdentify: (key: string) => Promise<void>;
}

function tagSummary(row: ManualImportRow): string {
  const t = row.item.tags;
  const track = [t.track_number !== null ? `#${t.track_number}` : null, t.title].filter(Boolean).join(' ');
  return [t.artist, t.album, track].filter((p): p is string => Boolean(p)).join(' – ') || 'No tags';
}

export const ManualImportRowView = React.memo<ManualImportRowViewProps>(function ManualImportRowView({
  row,
  duplicate,
  disabled,
  onToggle,
  onSelectTrack,
  onPickTarget,
  onChangeEdition,
  onIdentify,
}) {
  const baseId = useId();
  const key = row.item.file_path;
  const [searching, setSearching] = useState<boolean>(false);
  const [expanded, setExpanded] = useState<boolean>(row.selectedTrackId === null);
  const imported = row.result?.status === 'imported';
  const failed = row.result?.status === 'failed';
  const identifyBusy = row.identify.phase === 'running';

  const chosen = row.selectedTrackId ? row.candidates.find((c) => c.id === row.selectedTrackId) : undefined;
  const subtitle = chosen ? `${chosen.title} — ${chosen.artist_name}` : tagSummary(row);

  let secondChip: React.ReactNode = null;
  if (imported) {
    secondChip = <StatusChip tone="success">Imported</StatusChip>;
  } else if (failed) {
    secondChip = (
      <StatusChip tone="error" title={row.result?.error ?? undefined}>
        Failed
      </StatusChip>
    );
  } else if (duplicate) {
    secondChip = <StatusChip tone="error">Duplicate</StatusChip>;
  } else if (row.loadingTracks) {
    secondChip = <StatusChip tone="info">Loading</StatusChip>;
  }

  const chips = (
    <>
      <StatusChip tone={STRENGTH_TONE[row.item.match_strength]}>{row.item.match_strength}</StatusChip>
      {secondChip}
    </>
  );

  const tone = duplicate || failed ? 'attention' : imported ? 'dim' : 'default';

  const actions: ListRowAction[] = [
    {
      key: 'album',
      label: 'Change album…',
      disabled: disabled || imported || row.loadingTracks,
      onSelect: () => {
        setSearching(true);
        setExpanded(true);
      },
    },
    {
      key: 'identify',
      label: 'Identify',
      icon: identifyBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Fingerprint className="h-3.5 w-3.5" />,
      disabled: disabled || imported || identifyBusy,
      onSelect: () => void onIdentify(key),
    },
  ];

  const details = (
    <div className="space-y-2">
      <p className="text-tiny text-[var(--text-secondary)] break-words">{tagSummary(row)}</p>

      {row.target && (row.target.editions.length > 0 || row.target.loadingEditions) && (
        <div>
          <label htmlFor={`${baseId}-edition`} className={labelClass}>
            Edition
          </label>
          <select
            id={`${baseId}-edition`}
            name={`manual-import-edition-${key}`}
            value={row.target.releaseId ?? ''}
            disabled={disabled || imported || row.target.loadingEditions || row.loadingTracks}
            onChange={(e) => {
              if (e.target.value) void onChangeEdition(key, e.target.value);
            }}
            className={controlClass}
          >
            {row.target.loadingEditions && row.target.editions.length === 0 && (
              <option value="">Loading editions…</option>
            )}
            {row.target.editions.map((ed) => {
              const year = ed.date ? ed.date.slice(0, 4) : 'No date';
              const country = ed.country ?? '—';
              const count = ed.track_count ?? 0;
              const altTitle = ed.title && ed.title !== row.target?.releaseGroup.title ? ` · ${ed.title}` : '';
              const status = ed.status && ed.status !== 'Official' ? ` · ${ed.status}` : '';
              return (
                <option key={ed.release_id} value={ed.release_id}>
                  {`${year} · ${country} · ${count} songs${altTitle}${status}`}
                </option>
              );
            })}
          </select>
        </div>
      )}

      <div>
        <label htmlFor={`${baseId}-track`} className={labelClass}>
          Track
        </label>
        <select
          id={`${baseId}-track`}
          name={`manual-import-track-${key}`}
          value={row.selectedTrackId ?? ''}
          disabled={disabled || imported || row.loadingTracks}
          onChange={(e) => onSelectTrack(key, e.target.value === '' ? null : e.target.value)}
          className={controlClass}
        >
          <option value="">{row.candidates.length === 0 ? 'No candidate tracks' : 'Choose a track'}</option>
          {row.candidates.map((c) => (
            <option key={c.id} value={c.id}>
              {c.track_number !== null && c.track_number !== undefined ? `${c.track_number}. ` : ''}
              {c.title} &mdash; {c.artist_name} / {c.album_title}
              {c.has_file ? ' (has file)' : ''}
              {c.in_library === false ? ' (adds to library)' : ''}
            </option>
          ))}
        </select>
      </div>

      {searching && (
        <AlbumSearch
          artist={row.item.tags.artist ?? null}
          onCancel={() => setSearching(false)}
          onPick={(hit) => {
            setSearching(false);
            void onPickTarget(key, hit);
          }}
        />
      )}

      {(row.identify.phase === 'done' || row.identify.phase === 'failed') && (
        <p
          className={`text-tiny font-mono break-words ${
            row.identify.phase === 'done' ? 'text-[var(--text-secondary)]' : 'text-[var(--status-error)]'
          }`}
        >
          {row.identify.message}
        </p>
      )}
      {duplicate && (
        <p role="alert" className="text-tiny font-mono text-[var(--status-error)]">
          Another selected file already uses this track. Pick a different track or untick one file.
        </p>
      )}
      {row.result && (
        <p
          className={`text-tiny font-mono break-words ${
            imported ? 'text-[var(--status-success)]' : 'text-[var(--status-error)]'
          }`}
        >
          {imported ? 'Imported' : `Failed: ${row.result.error ?? 'unknown error'}`}
        </p>
      )}
    </div>
  );

  return (
    <ListRow
      as="li"
      tone={tone}
      leading={
        <SelectionCheckbox
          inline
          name={`manual-import-select-${key}`}
          label={`Import ${row.item.filename}`}
          checked={row.checked}
          disabled={disabled || imported || row.selectedTrackId === null}
          onChange={() => onToggle(key)}
        />
      }
      title={row.item.filename}
      titleText={key}
      subtitle={subtitle}
      chips={chips}
      actions={actions}
      details={details}
      expanded={expanded}
      onExpandedChange={setExpanded}
    />
  );
});
