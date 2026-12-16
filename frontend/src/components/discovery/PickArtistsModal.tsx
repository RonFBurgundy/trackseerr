import React, { memo, useCallback, useEffect, useMemo, useState } from 'react';
import { Loader2, X } from 'lucide-react';
import {
  ActionBar,
  ObsidianModal,
  SearchBar,
  SegmentedChoice,
  SelectionCheckbox,
  StatusMessage,
  TactileSwitch,
  TapeDeckButton,
} from '@/components/ui';
import { useArtistSuggestions, type UseFavoriteArtistsReturn } from '@/hooks/useFavoriteArtists';
import type { ArtistSuggestion, FavoriteArtistsUpdate } from '@/services/accountService';

type Pick = FavoriteArtistsUpdate['artists'][number];

export const MAX_FAVORITE_ARTISTS = 50;
const MIN_SUGGESTED_PICKS = 3;
const MAX_SEEDS = 6;
const STAR_OPTIONS = [1, 2, 3, 4, 5].map((n) => ({ id: String(n), label: String(n) }));

const pickKey = (item: { name: string; deezer_id?: string }): string =>
  item.deezer_id ? `d:${item.deezer_id}` : `n:${item.name.trim().toLowerCase()}`;

const initialsOf = (name: string): string =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word.charAt(0).toUpperCase())
    .join('');

const ArtistImage: React.FC<{ name: string; src: string; size: number }> = ({ name, src, size }) => {
  const [failed, setFailed] = useState<boolean>(false);
  const style = { width: size, height: size };
  if (!src || failed) {
    return (
      <span
        style={style}
        className="flex shrink-0 items-center justify-center rounded-full border border-[#2a2a2a] bg-[#181818] text-xs font-bold text-neutral-400"
        aria-hidden="true"
      >
        {initialsOf(name)}
      </span>
    );
  }
  return (
    <img
      src={src}
      alt=""
      width={size}
      height={size}
      loading="lazy"
      decoding="async"
      onError={() => setFailed(true)}
      style={style}
      className="shrink-0 rounded-full border border-[#2a2a2a] bg-[#181818] object-cover"
    />
  );
};

interface ArtistTileProps {
  artist: ArtistSuggestion;
  selected: boolean;
  onToggle: (artist: ArtistSuggestion) => void;
}

const ArtistTile = memo(function ArtistTile({ artist, selected, onToggle }: ArtistTileProps) {
  return (
    <div
      className={`relative flex flex-col items-center gap-2 rounded-[4px] border p-3 pt-4 text-center transition-colors ${
        selected ? 'border-amber bg-amber/10 ring-1 ring-amber' : 'border-[#222222] bg-[#141414] hover:border-[#2a2a2a]'
      }`}
    >
      <button
        type="button"
        aria-pressed={selected}
        aria-label={artist.name}
        onClick={() => onToggle(artist)}
        className="absolute inset-0 rounded-[4px] focus:outline-none focus-visible:ring-2 focus-visible:ring-amber"
      />
      <SelectionCheckbox
        checked={selected}
        label={`Pick ${artist.name}`}
        name="pick-artist"
        onChange={() => onToggle(artist)}
      />
      <ArtistImage name={artist.name} src={artist.image_url} size={72} />
      <span className="w-full truncate text-compact font-semibold text-white" title={artist.name}>
        {artist.name}
      </span>
    </div>
  );
});

export interface PickArtistsModalProps {
  isOpen: boolean;
  onClose: () => void;
  favorites: UseFavoriteArtistsReturn;
  /** `onboarding` offers "Skip for now"; `edit` offers Cancel. */
  mode: 'onboarding' | 'edit';
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
}

export const PickArtistsModal: React.FC<PickArtistsModalProps> = ({
  isOpen,
  onClose,
  favorites,
  mode,
  onToast,
}) => {
  const { data, save, skip, isSaving, error } = favorites;
  const [picks, setPicks] = useState<Pick[]>([]);
  const [share, setShare] = useState<boolean>(false);
  const [query, setQuery] = useState<string>('');
  const [limitMessage, setLimitMessage] = useState<string | null>(null);

  // Seed the draft from the saved state each time the modal opens.
  const savedArtists = data?.artists;
  const savedShare = data?.share_ratings ?? false;
  useEffect(() => {
    if (!isOpen) return;
    setPicks((savedArtists ?? []).map((a) => ({ ...a })));
    setShare(savedShare);
    setQuery('');
    setLimitMessage(null);
    // Only on open: edits to the draft must not be overwritten when the server state refreshes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  const servers = data?.rating_servers ?? [];
  const showShare = servers.length > 0;
  const showStars = servers.some((s) => s.stars);
  const serverNames = servers.map((s) => s.name).join(', ');

  const seeds = useMemo(() => picks.slice(-MAX_SEEDS).map((p) => p.name), [picks]);
  const searching = query.trim().length > 0;
  const { results, isLoading, error: searchError } = useArtistSuggestions(query, seeds, isOpen);
  const pickedKeys = useMemo(() => new Set(picks.map(pickKey)), [picks]);
  const visible = searching ? results : results.filter((r) => !pickedKeys.has(pickKey(r)));

  const toggle = useCallback(
    (artist: ArtistSuggestion): void => {
      const key = pickKey(artist);
      if (picks.some((p) => pickKey(p) === key)) {
        setLimitMessage(null);
        setPicks(picks.filter((p) => pickKey(p) !== key));
        return;
      }
      if (picks.length >= MAX_FAVORITE_ARTISTS) {
        setLimitMessage(`You can pick up to ${MAX_FAVORITE_ARTISTS} artists. Remove one to add another.`);
        return;
      }
      setPicks([...picks, { name: artist.name, deezer_id: artist.deezer_id, image_url: artist.image_url, rating: 5 }]);
    },
    [picks]
  );

  const removePick = (key: string): void => {
    setLimitMessage(null);
    setPicks((prev) => prev.filter((p) => pickKey(p) !== key));
  };

  const setRating = (key: string, rating: number): void =>
    setPicks((prev) => prev.map((p) => (pickKey(p) === key ? { ...p, rating } : p)));

  const handleSave = async (): Promise<void> => {
    if (picks.length === 0) return;
    const ok = await save(picks, showShare ? share : null);
    if (ok) {
      onToast?.('Discover will refresh with your picks in a moment');
      onClose();
    }
  };

  const handleSkip = async (): Promise<void> => {
    if (await skip()) onClose();
  };

  const footer = (
    <ActionBar align="end">
      {mode === 'onboarding' ? (
        <TapeDeckButton type="button" size="sm" disabled={isSaving} onClick={() => void handleSkip()}>
          Skip for now
        </TapeDeckButton>
      ) : (
        <TapeDeckButton type="button" size="sm" disabled={isSaving} onClick={onClose}>
          Cancel
        </TapeDeckButton>
      )}
      <TapeDeckButton
        type="button"
        size="sm"
        active
        disabled={isSaving || picks.length === 0}
        onClick={() => void handleSave()}
        icon={isSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
      >
        Save picks
      </TapeDeckButton>
    </ActionBar>
  );

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={onClose}
      title="Pick a few artists you love"
      subtitle="We'll tailor Discover and your mixes to them. You can change this any time in Account."
      footer={footer}
      maxWidth="sm:max-w-3xl"
    >
      <div className="space-y-4">
        <SearchBar
          id="pick-artists-search"
          name="pick-artists-search"
          ariaLabel="Search for an artist"
          placeholder="Search for an artist"
          value={query}
          onChange={setQuery}
        />

        <section aria-label="Your picks" className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <h4 className="text-tiny font-mono uppercase tracking-wider text-[var(--text-secondary)]">Your picks</h4>
            <span className="text-tiny font-mono text-[var(--text-muted)]">
              {picks.length} picked
              {picks.length < MIN_SUGGESTED_PICKS ? ` (${MIN_SUGGESTED_PICKS} or more works best)` : ''}
            </span>
          </div>
          {limitMessage && <StatusMessage variant="error">{limitMessage}</StatusMessage>}
          {picks.length > 0 && (
            <ul className="flex flex-wrap gap-2">
              {picks.map((pick, index) => {
                const key = pickKey(pick);
                return (
                  <li
                    key={key}
                    className="flex min-w-0 max-w-full flex-wrap items-center gap-2 rounded-[3px] border border-amber/40 bg-amber/10 py-1 pl-2 pr-1"
                  >
                    <span className="truncate text-xs font-semibold text-white">{pick.name}</span>
                    {share && showStars && (
                      <SegmentedChoice
                        options={STAR_OPTIONS}
                        value={String(pick.rating)}
                        onChange={(id) => setRating(key, Number(id))}
                        ariaLabel={`Stars for ${pick.name}`}
                        name={`stars-${index}`}
                      />
                    )}
                    <button
                      type="button"
                      onClick={() => removePick(key)}
                      aria-label={`Remove ${pick.name}`}
                      className="flex h-6 w-6 shrink-0 items-center justify-center rounded-[3px] text-neutral-300 hover:bg-black/40 hover:text-white"
                    >
                      <X className="h-3.5 w-3.5" aria-hidden="true" />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </section>

        {showShare && (
          <div className="space-y-1">
            <TactileSwitch
              id="share-favorite-ratings"
              name="share_ratings"
              label={`Also tell ${serverNames} you like these`}
              checked={share}
              onChange={setShare}
            />
            <p className="text-tiny text-neutral-400">
              Sets a rating on your own account there so its own mixes lean your way. Nothing else is changed.
              {showStars ? '' : ' It marks them as favourites.'}
            </p>
          </div>
        )}

        <section aria-label={searching ? 'Search results' : 'More like your picks'} className="space-y-2">
          {!searching && picks.length > 0 && (
            <h4 className="text-tiny font-mono uppercase tracking-wider text-[var(--text-secondary)]">
              More like your picks
            </h4>
          )}
          {isLoading && (
            <div className="flex items-center gap-2 text-xs font-mono text-[var(--text-muted)]">
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              Looking
            </div>
          )}
          {searchError && <StatusMessage variant="error">{searchError}</StatusMessage>}
          {!searching && picks.length === 0 && (
            <p className="text-xs text-neutral-400">Search for an artist to start</p>
          )}
          {searching && !isLoading && !searchError && visible.length === 0 && (
            <p className="text-xs text-neutral-400">No artists found.</p>
          )}
          {visible.length > 0 && (
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4">
              {visible.map((artist) => (
                <ArtistTile
                  key={pickKey(artist)}
                  artist={artist}
                  selected={pickedKeys.has(pickKey(artist))}
                  onToggle={toggle}
                />
              ))}
            </div>
          )}
        </section>

        {error && <StatusMessage variant="error">{error}</StatusMessage>}
      </div>
    </ObsidianModal>
  );
};
