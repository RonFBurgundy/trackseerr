import React, { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Check, Loader2, X } from 'lucide-react';
import {
  ActionBar,
  ObsidianModal,
  SearchBar,
  StatusMessage,
  TactileSwitch,
  TapeDeckButton,
} from '@/components/ui';
import { useArtistSuggestions, type UseFavoriteArtistsReturn } from '@/hooks/useFavoriteArtists';
import { useTasteSettings } from '@/hooks/useTasteSettings';
import { GenreChoiceGrid, nextGenreChoice } from './GenreChoiceGrid';
import { ListenBrainzStep } from './ListenBrainzStep';
import type { ArtistSuggestion, FavoriteArtistsUpdate } from '@/services/accountService';

type Pick = FavoriteArtistsUpdate['artists'][number];

export type PickStep = 'artists' | 'genres' | 'listenbrainz';

export const MAX_FAVORITE_ARTISTS = 50;
const MIN_SUGGESTED_PICKS = 3;
const MAX_SEEDS = 6;
const SKELETON_TILES = Array.from({ length: 8 }, (_, i) => i);

const pickKey = (item: { name: string; deezer_id?: string }): string =>
  item.deezer_id ? `d:${item.deezer_id}` : `n:${item.name.trim().toLowerCase()}`;

const initialsOf = (name: string): string =>
  name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word.charAt(0).toUpperCase())
    .join('');

/** Initials disc and photo share one square box, so the tile never changes size when the picture arrives. */
const ArtistImage: React.FC<{ name: string; src: string }> = ({ name, src }) => {
  const [failed, setFailed] = useState<boolean>(false);
  const [loaded, setLoaded] = useState<boolean>(false);
  const imgRef = useRef<HTMLImageElement | null>(null);
  useEffect(() => {
    const img = imgRef.current;
    if (img && img.complete && img.naturalWidth > 0) setLoaded(true);
  }, [src]);
  const showImage = Boolean(src) && !failed;
  return (
    <span className="relative block aspect-square w-full max-w-[5.5rem] shrink-0">
      <span
        className="absolute inset-0 flex items-center justify-center rounded-full border border-[#2a2a2a] bg-[#181818] text-xs font-bold text-neutral-400"
        aria-hidden="true"
      >
        {initialsOf(name)}
      </span>
      {showImage && (
        <img
          ref={imgRef}
          src={src}
          alt=""
          loading="lazy"
          decoding="async"
          onLoad={() => setLoaded(true)}
          onError={() => setFailed(true)}
          className={`absolute inset-0 h-full w-full rounded-full border border-[#2a2a2a] bg-[#181818] object-cover transition-opacity duration-200 motion-reduce:transition-none ${
            loaded ? 'opacity-100' : 'opacity-0'
          }`}
        />
      )}
    </span>
  );
};

const SkeletonTile: React.FC = () => (
  <div
    className="flex animate-pulse flex-col items-center gap-2 rounded-[4px] border border-[#222222] bg-[#141414] p-3 pt-4"
    aria-hidden="true"
  >
    <span className="block aspect-square w-full max-w-[5.5rem] rounded-full bg-[#1c1c1c]" />
    <span className="block h-5 w-3/4 rounded-[3px] bg-[#1c1c1c]" />
  </div>
);

interface ArtistTileProps {
  artist: ArtistSuggestion;
  selected: boolean;
  onToggle: (artist: ArtistSuggestion) => void;
}

const ArtistTile = memo(function ArtistTile({ artist, selected, onToggle }: ArtistTileProps) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      aria-label={artist.name}
      onClick={() => onToggle(artist)}
      className={`relative flex flex-col items-center gap-2 rounded-[4px] border p-3 pt-4 text-center transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-amber ${
        selected ? 'border-amber bg-amber/10 ring-1 ring-amber' : 'border-[#222222] bg-[#141414] hover:border-[#2a2a2a]'
      }`}
    >
      {selected && <Check className="absolute right-1.5 top-1.5 h-3.5 w-3.5 text-amber" aria-hidden="true" />}
      <ArtistImage name={artist.name} src={artist.image_url} />
      <span className="block h-5 w-full truncate text-compact font-semibold leading-5 text-white" title={artist.name}>
        {artist.name}
      </span>
    </button>
  );
});

/** Existing tiles keep their positions; tiles not yet on screen are appended. */
export const mergeSuggestions = (current: ArtistSuggestion[], incoming: ArtistSuggestion[]): ArtistSuggestion[] => {
  const seen = new Set(current.map(pickKey));
  const added = incoming.filter((a) => {
    const key = pickKey(a);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return added.length === 0 ? current : [...current, ...added];
};

export interface PickArtistsModalProps {
  isOpen: boolean;
  onClose: () => void;
  favorites: UseFavoriteArtistsReturn;
  /** `onboarding` offers "Skip for now"; `edit` offers Cancel. */
  mode: 'onboarding' | 'edit';
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
  /** Which step shows when the modal opens. Defaults to the artist step. */
  initialStep?: PickStep;
  /** Called after the genre choices were stored. */
  onGenresSaved?: () => void;
}

export const PickArtistsModal: React.FC<PickArtistsModalProps> = ({
  isOpen,
  onClose,
  favorites,
  mode,
  onToast,
  initialStep = 'artists',
  onGenresSaved,
}) => {
  const { data, save, skip, isSaving, error } = favorites;
  const taste = useTasteSettings(isOpen);
  const [step, setStep] = useState<PickStep>(initialStep);
  const [lbConnected, setLbConnected] = useState<boolean>(false);
  const [likedGenres, setLikedGenres] = useState<Set<string>>(new Set());
  const [hiddenGenres, setHiddenGenres] = useState<Set<string>>(new Set());
  const [genresTouched, setGenresTouched] = useState<boolean>(false);
  const [picks, setPicks] = useState<Pick[]>([]);
  const [share, setShare] = useState<boolean>(false);
  const [query, setQuery] = useState<string>('');
  const [limitMessage, setLimitMessage] = useState<string | null>(null);

  // Seed the draft from the saved state each time the modal opens.
  const savedArtists = data?.artists;
  const savedShare = data?.share_ratings ?? false;
  useEffect(() => {
    if (!isOpen) return;
    setStep(initialStep);
    setGenresTouched(false);
    setPicks((savedArtists ?? []).map((a) => ({ ...a })));
    setShare(savedShare);
    setQuery('');
    setLimitMessage(null);
    setSuggestions([]);
    setAppliedSeeds((savedArtists ?? []).slice(-MAX_SEEDS).map((a) => a.name));
    // Only on open: edits to the draft must not be overwritten when the server state refreshes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  // Seed the genre draft from the server until the user touches a chip.
  const tasteData = taste.data;
  useEffect(() => {
    if (!isOpen || genresTouched || !tasteData) return;
    setLikedGenres(new Set(tasteData.liked_genres));
    setHiddenGenres(new Set(tasteData.hidden_genres));
  }, [isOpen, genresTouched, tasteData]);

  const genreOptions = useMemo(() => {
    if (!tasteData) return [];
    return Array.from(new Set([...tasteData.suggested_genres, ...tasteData.liked_genres, ...tasteData.hidden_genres]));
  }, [tasteData]);

  const cycleGenre = useCallback(
    (genre: string): void => {
      const current = likedGenres.has(genre) ? 'liked' : hiddenGenres.has(genre) ? 'hidden' : 'neutral';
      const next = nextGenreChoice(current);
      setGenresTouched(true);
      setLikedGenres((prev) => {
        const out = new Set(prev);
        if (next === 'liked') out.add(genre);
        else out.delete(genre);
        return out;
      });
      setHiddenGenres((prev) => {
        const out = new Set(prev);
        if (next === 'hidden') out.add(genre);
        else out.delete(genre);
        return out;
      });
    },
    [likedGenres, hiddenGenres]
  );

  const servers = data?.rating_servers ?? [];
  const showShare = servers.length > 0;
  const showStars = servers.some((s) => s.stars);
  const serverNames = servers.map((s) => s.name).join(', ');

  // "More like your picks" is fetched on open and when the user taps Refresh, never on every pick.
  const currentSeeds = useMemo(() => picks.slice(-MAX_SEEDS).map((p) => p.name), [picks]);
  const [appliedSeeds, setAppliedSeeds] = useState<string[]>([]);
  const [suggestions, setSuggestions] = useState<ArtistSuggestion[]>([]);
  const searching = query.trim().length > 0;
  const {
    results,
    resultsMode,
    isLoading,
    error: searchError,
  } = useArtistSuggestions(query, appliedSeeds, isOpen);
  const pickedKeys = useMemo(() => new Set(picks.map(pickKey)), [picks]);
  const seedsChanged = currentSeeds.join('\n') !== appliedSeeds.join('\n');

  useEffect(() => {
    if (resultsMode === 'suggest' || resultsMode === 'trending') setSuggestions((prev) => mergeSuggestions(prev, results));
  }, [results, resultsMode]);

  const shown = searching ? results : suggestions;
  const showSkeletons = isLoading && shown.length === 0;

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

  const picksChanged = useMemo(() => {
    const saved = savedArtists ?? [];
    if (saved.length !== picks.length) return true;
    const byKey = new Map(saved.map((a) => [pickKey(a), a.rating]));
    return picks.some((p) => byKey.get(pickKey(p)) !== p.rating) || share !== savedShare;
  }, [picks, savedArtists, share, savedShare]);

  const handleNext = async (): Promise<void> => {
    if (picksChanged && (mode === 'edit' || picks.length > 0)) {
      const ok = await save(picks, showShare ? share : null);
      if (!ok) return;
      void taste.reload();
    }
    setStep('genres');
  };

  const handleSaveGenres = async (): Promise<void> => {
    const ok = await taste.saveGenres(Array.from(likedGenres), Array.from(hiddenGenres));
    if (ok) {
      onGenresSaved?.();
      setStep('listenbrainz');
    }
  };

  const handleFinish = (): void => {
    onToast?.('Discover will update shortly');
    onClose();
  };

  const handleSkip = async (): Promise<void> => {
    if (await skip()) onClose();
  };

  const footer =
    step === 'artists' ? (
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
          disabled={isSaving}
          onClick={() => void handleNext()}
          icon={isSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
        >
          Next
        </TapeDeckButton>
      </ActionBar>
    ) : step === 'listenbrainz' ? (
      <ActionBar align="end">
        <TapeDeckButton type="button" size="sm" onClick={() => setStep('genres')}>
          Back
        </TapeDeckButton>
        <TapeDeckButton type="button" size="sm" active={lbConnected} onClick={handleFinish}>
          {lbConnected ? 'Done' : 'Skip'}
        </TapeDeckButton>
      </ActionBar>
    ) : (
      <ActionBar align="end">
        <TapeDeckButton type="button" size="sm" disabled={taste.isSaving} onClick={() => setStep('artists')}>
          Back
        </TapeDeckButton>
        <TapeDeckButton
          type="button"
          size="sm"
          active
          disabled={taste.isSaving || taste.isLoading}
          onClick={() => void handleSaveGenres()}
          icon={taste.isSaving ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
        >
          Save
        </TapeDeckButton>
      </ActionBar>
    );

  const genreBody = (
    <div className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto">
      {taste.error && <StatusMessage variant="error">{taste.error}</StatusMessage>}
      {taste.isLoading && !tasteData ? (
        <div className="flex items-center gap-2 text-xs font-mono text-[var(--text-muted)]">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          Loading
        </div>
      ) : genreOptions.length === 0 ? (
        <p className="text-xs text-neutral-400">
          Play some music or pick artists first, and genres will show up here.
        </p>
      ) : (
        <GenreChoiceGrid
          genres={genreOptions}
          liked={likedGenres}
          hidden={hiddenGenres}
          disabled={taste.isSaving}
          onCycle={cycleGenre}
        />
      )}
    </div>
  );

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={onClose}
      title={
        step === 'artists'
          ? 'Pick a few artists you love'
          : step === 'genres'
            ? 'What do you listen to?'
            : 'Connect ListenBrainz'
      }
      subtitle={
        step === 'artists'
          ? "Step 1 of 3. We'll tailor Discover and your mixes to them. You can change this any time in Account."
          : step === 'genres'
            ? 'Step 2 of 3. Tap once to like, twice to hide. You can change this any time in Account.'
            : 'Step 3 of 3. Picks from your full listening history, and your likes teach ListenBrainz too.'
      }
      footer={footer}
      maxWidth="sm:max-w-3xl sm:!h-[min(85dvh,44rem)]"
    >
      {step === 'listenbrainz' ? (
        <ListenBrainzStep onConnectedChange={setLbConnected} />
      ) : step === 'genres' ? (
        genreBody
      ) : (
      <div className="flex h-full min-h-0 flex-col gap-3">
        <SearchBar
          id="pick-artists-search"
          name="pick-artists-search"
          ariaLabel="Search for an artist"
          placeholder="Search for an artist"
          value={query}
          onChange={setQuery}
        />

        <section aria-label="Your picks" className="shrink-0 space-y-2">
          <div className="flex h-5 items-center justify-between gap-2">
            <h4 className="text-tiny font-mono uppercase tracking-wider text-[var(--text-secondary)]">Your picks</h4>
            {limitMessage ? (
              <span className="truncate text-tiny font-mono text-red-400" role="alert">
                {limitMessage}
              </span>
            ) : (
              <span className="truncate text-tiny font-mono text-[var(--text-muted)]">
                {picks.length} picked
                {picks.length < MIN_SUGGESTED_PICKS ? ` (${MIN_SUGGESTED_PICKS} or more works best)` : ''}
              </span>
            )}
          </div>
          <ul className="flex h-9 flex-nowrap items-center gap-2 overflow-x-auto">
            {picks.map((pick) => {
              const key = pickKey(pick);
              return (
                <li
                  key={key}
                  className="flex h-8 shrink-0 items-center gap-1 rounded-[3px] border border-amber/40 bg-amber/10 pl-2 pr-1"
                >
                  <span className="max-w-[10rem] truncate text-xs font-semibold text-white">{pick.name}</span>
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
        </section>

        {showShare && (
          <div className="shrink-0 space-y-1">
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
            <p className={`h-4 text-tiny text-neutral-400 ${share && showStars ? '' : 'invisible'}`}>
              Picks get ★★★★★ — change stars any time in Account
            </p>
          </div>
        )}

        <section
          aria-label={searching ? 'Search results' : picks.length > 0 ? 'More like your picks' : 'Trending now'}
          className="flex min-h-0 flex-1 flex-col gap-2"
        >
          <div className="flex h-7 shrink-0 items-center justify-between gap-2">
            <h4 className="text-tiny font-mono uppercase tracking-wider text-[var(--text-secondary)]">
              {searching ? 'Search results' : picks.length > 0 ? 'More like your picks' : 'Trending now'}
            </h4>
            {!searching && seedsChanged && picks.length > 0 && (
              <TapeDeckButton type="button" size="sm" onClick={() => setAppliedSeeds(currentSeeds)}>
                Refresh suggestions
              </TapeDeckButton>
            )}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {searchError && <StatusMessage variant="error">{searchError}</StatusMessage>}
            {error && <StatusMessage variant="error">{error}</StatusMessage>}
            {!searching && picks.length === 0 && shown.length === 0 && !showSkeletons && (
              <p className="text-xs text-neutral-400">Search for an artist to start</p>
            )}
            {searching && !isLoading && !searchError && shown.length === 0 && (
              <p className="text-xs text-neutral-400">No artists found.</p>
            )}
            {showSkeletons && (
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4">
                {SKELETON_TILES.map((i) => (
                  <SkeletonTile key={i} />
                ))}
              </div>
            )}
            {shown.length > 0 && (
              <div
                className={`grid grid-cols-2 gap-2 transition-opacity sm:grid-cols-3 md:grid-cols-4 ${
                  isLoading ? 'opacity-60' : 'opacity-100'
                }`}
                aria-busy={isLoading}
              >
                {shown.map((artist) => (
                  <ArtistTile
                    key={pickKey(artist)}
                    artist={artist}
                    selected={pickedKeys.has(pickKey(artist))}
                    onToggle={toggle}
                  />
                ))}
              </div>
            )}
          </div>
        </section>
      </div>
      )}
    </ObsidianModal>
  );
};
