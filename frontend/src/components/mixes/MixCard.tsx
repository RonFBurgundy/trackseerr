import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { ChevronDown, Loader2, Play, Eye, Trash2 } from 'lucide-react';
import type {
  MixConfig,
  MixConfigUpdateBody,
  MixTrack,
  MixTrackStatus,
  TailoredMixResult,
} from '@/types/models';
import {
  ConfirmDialog,
  FoldAway,
  MachinedCard,
  OverflowMenu,
  RangeSlider,
  StatusChip,
  TactileSwitch,
  TapeDeckButton,
} from '@/components/ui';
import { GenreChoiceGrid, nextGenreChoice } from '@/components/discovery/GenreChoiceGrid';
import { formatTimestamp } from '@/lib';

const TYPE_LABEL: Record<MixConfig['mix_type'], string> = {
  discover_weekly: 'Discover Weekly',
  daily_blend: 'Daily Blend',
  artist_radio: 'Artist Radio',
};

const STATUS_COLOR: Record<MixTrackStatus, string> = {
  available: 'text-[#22c55e]',
  queued: 'text-[#e5a00d]',
  missing: 'text-neutral-500',
};

const OriginBadge: React.FC<{ origin: MixTrack['origin'] }> = ({ origin }) => (
  <StatusChip tone={origin === 'discovery' ? 'info' : 'neutral'}>{origin}</StatusChip>
);

const GENRE_COMMIT_DELAY_MS = 700;
const GENRE_LABELS = { liked: 'focus', hidden: 'left out' } as const;

const genreSummary = (included: ReadonlySet<string>, excluded: ReadonlySet<string>): string => {
  const parts: string[] = [];
  if (included.size > 0) parts.push(`Focus: ${Array.from(included).join(', ')}`);
  if (excluded.size > 0) parts.push(`Leave out: ${Array.from(excluded).join(', ')}`);
  return parts.length > 0 ? parts.join(' \u00b7 ') : 'Any genre';
};

export interface MixCardProps {
  mix: MixConfig;
  /** Genres offered for the focus / leave-out choice, from the user's listening. */
  suggestedGenres?: readonly string[];
  result: TailoredMixResult | undefined;
  preview: MixTrack[] | undefined;
  isBusy: boolean;
  isGenerating: boolean;
  onUpdate: (id: string, body: MixConfigUpdateBody) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
  onPreview: (id: string) => Promise<void>;
  onGenerate: (id: string) => Promise<void>;
}

export const MixCard: React.FC<MixCardProps> = ({
  mix,
  suggestedGenres = [],
  result,
  preview,
  isBusy,
  isGenerating,
  onUpdate,
  onDelete,
  onPreview,
  onGenerate,
}) => {
  const uid = useId();
  const [ratio, setRatio] = useState<number>(Math.round(mix.discovery_ratio * 100));
  const [confirmDelete, setConfirmDelete] = useState<boolean>(false);
  const [genresOpen, setGenresOpen] = useState<boolean>(false);
  const [included, setIncluded] = useState<Set<string>>(() => new Set(mix.included_genres));
  const [excluded, setExcluded] = useState<Set<string>>(() => new Set(mix.excluded_genres));
  const [genresDirty, setGenresDirty] = useState<boolean>(false);
  const commitGenres = useCallback((): void => {
    setGenresDirty(false);
    void onUpdate(mix.id, { included_genres: Array.from(included), excluded_genres: Array.from(excluded) });
  }, [onUpdate, mix.id, included, excluded]);
  const commitRef = useRef(commitGenres);
  commitRef.current = commitGenres;
  const dirtyRef = useRef<boolean>(false);
  dirtyRef.current = genresDirty;
  // Leaving the page inside the debounce window must not drop the edit.
  useEffect(
    () => () => {
      if (dirtyRef.current) commitRef.current();
    },
    [],
  );
  // The server may cap or normalize the lists; follow it while there is nothing unsaved.
  const includedProp = mix.included_genres.join('\u0000');
  const excludedProp = mix.excluded_genres.join('\u0000');
  useEffect(() => {
    if (dirtyRef.current) return;
    setIncluded(new Set(mix.included_genres));
    setExcluded(new Set(mix.excluded_genres));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [includedProp, excludedProp]);
  // Save shortly after the last tap, or right away when the section is folded.
  useEffect(() => {
    if (!genresDirty) return;
    if (!genresOpen) {
      commitRef.current();
      return;
    }
    const timer = window.setTimeout(() => commitRef.current(), GENRE_COMMIT_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [genresDirty, genresOpen, included, excluded]);
  const genreOptions = useMemo(
    () => Array.from(new Set([...suggestedGenres, ...included, ...excluded])),
    [suggestedGenres, included, excluded]
  );
  const cycleGenre = useCallback(
    (genre: string): void => {
      const current = included.has(genre) ? 'liked' : excluded.has(genre) ? 'hidden' : 'neutral';
      const next = nextGenreChoice(current);
      setIncluded((prev) => {
        const out = new Set(prev);
        if (next === 'liked') out.add(genre);
        else out.delete(genre);
        return out;
      });
      setExcluded((prev) => {
        const out = new Set(prev);
        if (next === 'hidden') out.add(genre);
        else out.delete(genre);
        return out;
      });
      setGenresDirty(true);
    },
    [included, excluded]
  );

  return (
    <MachinedCard className="p-3 sm:p-4 space-y-4 w-full">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-micro font-mono uppercase tracking-wider text-[#e5a00d]">
            {TYPE_LABEL[mix.mix_type]}
          </div>
          <div className="text-sm sm:text-base font-bold text-white truncate">{mix.name}</div>
          {mix.seed_artist && <div className="text-xs text-neutral-400 truncate">Seed: {mix.seed_artist}</div>}
        </div>
        <TactileSwitch
          checked={mix.enabled}
          disabled={isBusy}
          onChange={(v) => void onUpdate(mix.id, { enabled: v })}
          title="Enabled"
          ariaLabel={`Enable mix ${mix.name}`}
        />
      </div>

      <div className="text-xs font-mono text-neutral-400">{mix.track_count} tracks</div>

      <div>
        <label
          htmlFor={`${uid}-ratio`}
          className="flex items-center justify-between text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1.5"
        >
          <span>Familiar hits ↔ Deep discoveries</span>
          <span className="text-[#e5a00d]">{ratio}%</span>
        </label>
        <RangeSlider
          id={`${uid}-ratio`}
          name="discovery-ratio"
          min={0}
          max={100}
          step={5}
          value={ratio}
          disabled={isBusy}
          ariaLabel="Familiar hits to deep discoveries ratio"
          ariaValueText={`${ratio}%`}
          onChange={(val) => setRatio(val)}
          onCommit={(val) => void onUpdate(mix.id, { discovery_ratio: val / 100 })}
        />
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <div>
          <label
            htmlFor={`${uid}-seed-window`}
            className="block text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1.5"
          >
            Seed window (days)
          </label>
          <input
            id={`${uid}-seed-window`}
            name="seed-window-days"
            type="number"
            min={1}
            max={90}
            defaultValue={mix.seed_window_days}
            disabled={isBusy}
            onBlur={(e) => {
              const v = Math.min(90, Math.max(1, Number(e.target.value) || mix.seed_window_days));
              if (v !== mix.seed_window_days) void onUpdate(mix.id, { seed_window_days: v });
            }}
            className="w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d]"
          />
        </div>
        <div>
          <label
            htmlFor={`${uid}-weekly-quota`}
            className="block text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1.5"
          >
            Weekly acquisition quota
          </label>
          <input
            id={`${uid}-weekly-quota`}
            name="max-weekly-acquisitions"
            type="number"
            min={0}
            max={100}
            defaultValue={mix.max_weekly_acquisitions}
            disabled={isBusy || !mix.auto_acquire_missing}
            onBlur={(e) => {
              const v = Math.min(100, Math.max(0, Number(e.target.value) || 0));
              if (v !== mix.max_weekly_acquisitions) void onUpdate(mix.id, { max_weekly_acquisitions: v });
            }}
            className="w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d] disabled:opacity-50"
          />
        </div>
      </div>

      <div>
        <button
          type="button"
          aria-expanded={genresOpen}
          onClick={() => setGenresOpen((open) => !open)}
          className="flex w-full min-h-[36px] items-center justify-between gap-2 text-left"
        >
          <span className="min-w-0">
            <span className="block text-xs uppercase font-mono tracking-wider text-neutral-300">Genres</span>
            <span className="block text-xs text-neutral-400 truncate">{genreSummary(included, excluded)}</span>
          </span>
          <ChevronDown
            className={`h-4 w-4 shrink-0 text-neutral-400 transition-transform ${genresOpen ? 'rotate-180' : ''}`}
            aria-hidden="true"
          />
        </button>
        <FoldAway folded={!genresOpen}>
          <div className="space-y-2 pt-2">
            <p className="text-xs text-neutral-400">
              Tap once to focus the mix on a genre, twice to leave it out.
            </p>
            {genreOptions.length === 0 ? (
              <p className="text-xs text-neutral-400">Play some music first, and genres will show up here.</p>
            ) : (
              <GenreChoiceGrid
                genres={genreOptions}
                liked={included}
                hidden={excluded}
                disabled={isBusy}
                labels={GENRE_LABELS}
                onCycle={cycleGenre}
              />
            )}
          </div>
        </FoldAway>
      </div>

      <TactileSwitch
        checked={mix.auto_acquire_missing}
        disabled={isBusy}
        onChange={(v) => void onUpdate(mix.id, { auto_acquire_missing: v })}
        label="Auto-acquire missing"
      />

      <div className="flex flex-wrap items-center gap-2">
        <TapeDeckButton
          size="xs"
          variant="amber"
          disabled={isGenerating}
          onClick={() => void onGenerate(mix.id)}
          icon={isGenerating ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
        >
          {isGenerating ? 'Generating...' : 'Generate & sync'}
        </TapeDeckButton>
        <OverflowMenu
          label={`Actions for ${mix.name}`}
          items={[
            {
              key: 'preview',
              label: 'Preview',
              icon: <Eye className="h-3.5 w-3.5" />,
              disabled: isBusy,
              onSelect: () => void onPreview(mix.id),
            },
            {
              key: 'delete',
              label: 'Delete mix',
              icon: <Trash2 className="h-3.5 w-3.5" />,
              disabled: isBusy,
              onSelect: () => setConfirmDelete(true),
            },
          ]}
        />
      </div>

      <ConfirmDialog
        isOpen={confirmDelete}
        title={`Delete ${mix.name}?`}
        confirmLabel="Delete"
        onConfirm={() => {
          setConfirmDelete(false);
          void onDelete(mix.id);
        }}
        onCancel={() => setConfirmDelete(false)}
      >
        Delete this tailored mix configuration?
      </ConfirmDialog>

      {result && (
        <div className="border-t border-[#222222] pt-3 space-y-1 text-xs font-mono text-neutral-300">
          <div className="text-neutral-500">Last run: {formatTimestamp(result.generated_at)}</div>
          <div>
            {result.total} tracks, {result.available} available, {result.missing} missing,{' '}
            {result.acquisitions_queued} queued, quota left {result.quota_remaining}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {result.synced ? (
              <StatusChip tone="success">Synced</StatusChip>
            ) : (
              <>
                <StatusChip tone="error" title={result.sync_error ?? undefined}>
                  Not synced
                </StatusChip>
                {result.sync_error && <span className="text-neutral-400">{result.sync_error}</span>}
              </>
            )}
          </div>
        </div>
      )}

      {preview && (
        <div className="border-t border-[#222222] pt-3">
          <div className="text-xs uppercase font-mono text-neutral-400 mb-2">Preview ({preview.length})</div>
          <ul className="max-h-64 overflow-y-auto divide-y divide-[#222222]">
            {preview.map((t, i) => (
              <li key={`${t.artist}-${t.title}-${i}`} className="py-1.5 flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-sm text-white truncate">{t.title}</div>
                  <div className="text-xs text-neutral-400 truncate">{t.artist}</div>
                </div>
                <OriginBadge origin={t.origin} />
              </li>
            ))}
          </ul>
        </div>
      )}

      {!preview && result && result.tracks.length > 0 && (
        <details className="border-t border-[#222222] pt-3">
          <summary className="text-xs uppercase font-mono text-neutral-400 cursor-pointer min-h-[36px] sm:min-h-0 flex items-center">
            Last result tracks
          </summary>
          <ul className="max-h-64 overflow-y-auto divide-y divide-[#222222] mt-2">
            {result.tracks.map((t, i) => (
              <li key={`${t.artist}-${t.title}-${i}`} className="py-1.5 flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-sm text-white truncate">{t.title}</div>
                  <div className="text-xs text-neutral-400 truncate">{t.artist}</div>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  <OriginBadge origin={t.origin} />
                  <span className={`text-micro font-mono uppercase ${STATUS_COLOR[t.status]}`}>{t.status}</span>
                </div>
              </li>
            ))}
          </ul>
        </details>
      )}
    </MachinedCard>
  );
};
