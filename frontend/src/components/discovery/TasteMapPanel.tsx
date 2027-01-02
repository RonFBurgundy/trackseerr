import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { X } from 'lucide-react';
import type { GroupIndexGroup } from '@/types/activity';
import type { DiscoveryItem, TasteMapArtist, TasteMapWindow } from '@/types/models';
import type { UseTasteMapReturn } from '@/hooks/useTasteMap';
import type { UseTasteMapTimelineReturn } from '@/hooks/useTasteMapTimeline';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import type { CardFeedbackHandler } from '@/hooks/useDiscoverFeedback';
import { capitalizeGenre } from '@/hooks/useDiscoverFeedback';
import { CassetteLoader, MachinedCard, TabStrip, TapeDeckButton } from '@/components/ui';
import { ListViewportContext, type ListViewport } from '@/components/lists/ListViewportContext';
import { OVERLAY_WIDTH_PX, ScrubberRail } from '@/components/lists/ScrubberRail';
import { genreFeedbackKey } from './CustomizeRowsModal';
import { TasteMapCanvas } from './TasteMapCanvas';
import { LIBRARY_TASTE_NOTE } from './TasteSetupLine';

const MONTH_NAMES = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'] as const;

/** Formats `"2023-03"` as `"Mar 2023"` without timezone drift. */
function formatTimelineMonth(ym: string): string {
  const [yearStr, monthStr] = ym.split('-');
  const monthIdx = Number(monthStr) - 1;
  const monthName = MONTH_NAMES[monthIdx];
  return monthName && yearStr ? `${monthName} ${yearStr}` : ym;
}

const WINDOW_OPTIONS: ReadonlyArray<{ id: TasteMapWindow; label: string }> = [
  { id: '30d', label: '30 days' },
  { id: '365d', label: 'This year' },
  { id: 'all', label: 'Lifetime' },
  { id: 'time', label: 'Timeline' },
];

function isWindow(id: string): id is TasteMapWindow {
  return id === '30d' || id === '365d' || id === 'all' || id === 'time';
}

/** A card-shaped stand-in for a map light, so the Discover feedback handler can treat it like any artist card. */
function artistItem(artist: TasteMapArtist): DiscoveryItem {
  return { id: artist.discovery_id ?? artist.key, title: artist.name, artist: artist.name, type: 'artist' };
}

export interface TasteMapPanelProps {
  taste: UseTasteMapReturn;
  timeline: UseTasteMapTimelineReturn;
  /** Lowercased names / genres hidden this session; their lights and islands disappear at once. */
  hiddenArtists: ReadonlySet<string>;
  hiddenGenres: ReadonlySet<string>;
  /** Library links render only for admins. */
  isAdmin: boolean;
  onOpenLibrary: (libraryArtistId: string) => void;
  onOpenArtist: (discoveryId: string) => void;
  onFeedback: CardFeedbackHandler;
}

/** Discover's Map view: window switch, legend, the canvas, and the card for what you tapped. */
export const TasteMapPanel: React.FC<TasteMapPanelProps> = ({
  taste,
  timeline,
  hiddenArtists,
  hiddenGenres,
  isAdmin,
  onOpenLibrary,
  onOpenArtist,
  onFeedback,
}) => {
  const { data, selection, setSelection, selectedArtist, selectedGenre } = taste;
  const [mapEl, setMapEl] = useState<HTMLDivElement | null>(null);
  const [selectedMonth, setSelectedMonth] = useState<number | null>(null);
  const overlayRail = useMediaQuery('(max-width: 1023px)');

  // Leaving Timeline resets the scrubber to the latest month; returning starts at the end.
  useEffect(() => {
    if (taste.window !== 'time') setSelectedMonth(null);
  }, [taste.window]);

  const months = useMemo(
    () => (timeline.data?.status === 'ready' ? timeline.data.months : []),
    [timeline.data],
  );
  const hasTimeline = taste.window === 'time' && months.length >= 2;
  const activeMonthIndex = months.length > 0 ? Math.min(selectedMonth ?? months.length - 1, months.length - 1) : 0;
  const isTimeTravel = hasTimeline;

  const genres = useMemo(
    () => (data?.genres ?? []).filter((g) => !hiddenGenres.has(g.name.trim().toLowerCase())),
    [data, hiddenGenres],
  );
  const artists = useMemo(() => {
    const shown = new Set(genres.map((g) => g.name));
    return (data?.artists ?? []).filter(
      (a) => shown.has(a.genre) && !hiddenArtists.has(a.name.trim().toLowerCase()),
    );
  }, [data, genres, hiddenArtists]);
  const links = data?.links ?? [];

  const { targetGenreWeights, targetArtistWeights, isThinMonth } = useMemo<{
    targetGenreWeights: ReadonlyMap<string, number> | null;
    targetArtistWeights: ReadonlyMap<string, number> | null;
    isThinMonth: boolean;
  }>(() => {
    if (!hasTimeline || !timeline.data || timeline.data.status !== 'ready') {
      return { targetGenreWeights: null, targetArtistWeights: null, isThinMonth: false };
    }

    const gWeights = new Map<string, number>();
    let anyGenreNonZero = false;
    for (const g of genres) {
      const raw = timeline.data.genres[genreFeedbackKey(g.name)]?.[activeMonthIndex] ?? 0;
      const clamped = Math.max(0, Math.min(1, raw));
      if (clamped > 0) anyGenreNonZero = true;
      gWeights.set(g.name, clamped);
    }

    const aWeights = new Map<string, number>();
    for (const a of artists) {
      const raw = timeline.data.artists[a.key]?.[activeMonthIndex] ?? 0;
      aWeights.set(a.key, Math.max(0, Math.min(1, raw)));
    }

    return {
      targetGenreWeights: gWeights,
      targetArtistWeights: aWeights,
      isThinMonth: !anyGenreNonZero,
    };
  }, [hasTimeline, timeline.data, genres, artists, activeMonthIndex]);

  const timelineGroups = useMemo<GroupIndexGroup[]>(
    () => months.map((ym, i) => ({ offset: i, count: 1, label: formatTimelineMonth(ym) })),
    [months],
  );

  const scrollToMonth = useCallback(
    (index: number): void => {
      if (months.length === 0) return;
      const clamped = Math.max(0, Math.min(index, months.length - 1));
      setSelectedMonth(clamped >= months.length - 1 ? null : clamped);
    },
    [months.length],
  );

  const syntheticViewport = useMemo<ListViewport>(
    () => ({
      scrollElement: mapEl,
      topIndex: activeMonthIndex,
      atEnd: activeMonthIndex === months.length - 1,
      overlayRail,
      total: months.length,
      loading: false,
      fits: false,
      scrollToOffset: scrollToMonth,
    }),
    [mapEl, activeMonthIndex, months.length, overlayRail, scrollToMonth],
  );

  const ariaLabel = useMemo(() => {
    const top = [...genres]
      .sort((a, b) => b.weight - a.weight)
      .slice(0, 3)
      .map((g) => capitalizeGenre(g.name));
    return top.length > 0
      ? `Your taste map: ${top.join(', ')} are your biggest genres.`
      : 'Your taste map is empty.';
  }, [genres]);

  const showArtist = selectedArtist && artists.some((a) => a.key === selectedArtist.key) ? selectedArtist : null;
  const showGenre = selectedGenre && genres.some((g) => g.name === selectedGenre.name) ? selectedGenre : null;
  const isBuilding = taste.isBuilding;
  const isEmpty = data !== null && !isBuilding && genres.length === 0;
  const showScrubber = taste.window === 'time' && months.length >= 2 && data !== null && !isBuilding && !isEmpty;

  const hideArtist = (artist: TasteMapArtist): void => {
    onFeedback(artistItem(artist), 'hide_artist');
    taste.clearCache();
    setSelection(null);
  };
  const hideGenre = (name: string): void => {
    onFeedback({ id: `genre:${name}`, title: name, type: 'artist' }, 'hide_genre', name);
    taste.clearCache();
    setSelection(null);
  };

  return (
    <section aria-label="Taste map" className="flex min-h-0 flex-1 flex-col gap-2">
      <div className="flex flex-col gap-1">
        <TabStrip aria-label="Map time window">
          {WINDOW_OPTIONS.map(({ id, label }) => (
            <TapeDeckButton
              key={id}
              size="sm"
              active={taste.window === id}
              onClick={() => {
                if (isWindow(id)) taste.setWindow(id);
              }}
            >
              {label}
            </TapeDeckButton>
          ))}
        </TabStrip>
        {taste.window === 'time' ? (
          <p className="h-[1.35em] truncate font-mono text-xs leading-[1.35em] text-[var(--text-secondary)]">
            {hasTimeline
              ? isThinMonth
                ? `No listening recorded in the 3 months ending ${formatTimelineMonth(months[activeMonthIndex])}.`
                : `Showing the 3 months ending ${formatTimelineMonth(months[activeMonthIndex])}.`
              : data?.profile_source === 'library'
                ? LIBRARY_TASTE_NOTE
                : null}
          </p>
        ) : taste.window === 'all' ? (
          <p className="h-[1.35em] truncate font-mono text-xs leading-[1.35em] text-[var(--text-secondary)]">
            {data?.profile_source === 'library'
              ? LIBRARY_TASTE_NOTE
              : "Every play you've recorded, brightest = most played."}
          </p>
        ) : (
          data?.profile_source === 'library' && (
            <p className="truncate font-mono text-xs text-[var(--text-secondary)]">{LIBRARY_TASTE_NOTE}</p>
          )
        )}
      </div>
      <ListViewportContext.Provider value={syntheticViewport}>
        <div className="relative flex min-h-[320px] flex-1 overflow-hidden rounded-[4px] border border-ink-22 bg-[var(--bg-canvas)]">
          <div
            ref={setMapEl}
            className="relative min-w-0 flex-1"
            style={overlayRail && showScrubber ? { paddingRight: OVERLAY_WIDTH_PX } : undefined}
          >
            {data !== null && !isBuilding && !isEmpty && (
              <>
                <TasteMapCanvas
                  genres={genres}
                  artists={artists}
                  links={links}
                  selection={selection}
                  onSelect={setSelection}
                  ariaLabel={ariaLabel}
                  genreWeights={targetGenreWeights}
                  artistWeights={targetArtistWeights}
                  timeTravel={isTimeTravel}
                />
                <span className="sr-only">The feed lists the same recommendations.</span>
              </>
            )}
        {(isBuilding || (data === null && taste.isLoading)) && (
          <div className="flex h-full flex-col items-center gap-3 p-3">
            <p className="font-mono text-xs text-[var(--text-secondary)]">Your first map can take a few minutes.</p>
            <div className="flex min-h-0 flex-1 items-center justify-center">
              <CassetteLoader size="md" />
            </div>
          </div>
        )}
        {taste.error && !taste.isLoading && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 p-4 text-center">
            <p className="font-mono text-xs text-red-300">{taste.error}</p>
            <TapeDeckButton size="sm" onClick={taste.reload}>
              Try again
            </TapeDeckButton>
          </div>
        )}
        {isEmpty && !taste.error && (
          <div className="flex h-full items-center justify-center p-6 text-center font-mono text-sm text-neutral-500">
            Play some music or pick artists in Make Discovery Yours, and your map will light up.
          </div>
        )}
        {data !== null && taste.isLoading && (
          <div className="pointer-events-none absolute right-2 top-2 font-mono text-micro uppercase tracking-wider text-[var(--text-muted)]">
            Updating…
          </div>
        )}
        {(showArtist || showGenre) && (
          <div className="absolute inset-x-0 bottom-0 z-30 p-2 sm:right-auto sm:w-96">
            <MachinedCard className="flex h-[13.5rem] flex-col gap-2 p-3 shadow-[0_4px_16px_rgba(0,0,0,0.6)]">
              {showArtist && (() => {
                const hasOpenLibrary = Boolean(showArtist.owned && isAdmin && showArtist.library_artist_id);
                const hasOpenArtist = Boolean(showArtist.discovery_id);
                const actionCount = 2 + (hasOpenLibrary ? 1 : 0) + (hasOpenArtist ? 1 : 0);
                const artistSubtitle = `${capitalizeGenre(showArtist.genre)} · ${showArtist.owned ? 'In your library' : 'To discover'}${showArtist.liked ? ' · Liked' : ''}`;
                return (
                  <>
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <p className="line-clamp-2 break-words text-sm font-semibold text-white" title={showArtist.name}>
                          {showArtist.name}
                        </p>
                        <p className="truncate text-xs text-[var(--text-secondary)]" title={artistSubtitle}>
                          {artistSubtitle}
                        </p>
                        {showArtist.reason && (
                          <p className="mt-1 line-clamp-2 break-words text-xs text-[var(--text-muted)]" title={showArtist.reason}>
                            {showArtist.reason}
                          </p>
                        )}
                      </div>
                      <TapeDeckButton
                        size="sm"
                        onClick={() => setSelection(null)}
                        aria-label="Close"
                        icon={<X className="h-4 w-4" />}
                      />
                    </div>
                    <div className="mt-auto grid grid-cols-2 gap-2">
                      {hasOpenLibrary && (
                        <TapeDeckButton
                          size="sm"
                          variant="amber"
                          className="w-full"
                          onClick={() => onOpenLibrary(String(showArtist.library_artist_id))}
                        >
                          Open in library
                        </TapeDeckButton>
                      )}
                      {hasOpenArtist && (
                        <TapeDeckButton
                          size="sm"
                          variant="amber"
                          className="w-full"
                          onClick={() => onOpenArtist(String(showArtist.discovery_id))}
                        >
                          Open artist
                        </TapeDeckButton>
                      )}
                      <TapeDeckButton
                        size="sm"
                        className="w-full"
                        onClick={() => onFeedback(artistItem(showArtist), 'more_artist')}
                      >
                        More like this
                      </TapeDeckButton>
                      <TapeDeckButton
                        size="sm"
                        className={actionCount % 2 === 1 ? 'w-full col-span-2' : 'w-full'}
                        onClick={() => hideArtist(showArtist)}
                      >
                        Not for me
                      </TapeDeckButton>
                    </div>
                  </>
                );
              })()}
              {showGenre && (() => {
                const genreTitle = capitalizeGenre(showGenre.name);
                return (
                  <>
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <p className="line-clamp-2 break-words text-sm font-semibold text-white" title={genreTitle}>
                          {genreTitle}
                        </p>
                        <p className="truncate text-xs text-[var(--text-secondary)]" title="Genre">
                          Genre
                        </p>
                      </div>
                      <TapeDeckButton
                        size="sm"
                        onClick={() => setSelection(null)}
                        aria-label="Close"
                        icon={<X className="h-4 w-4" />}
                      />
                    </div>
                    <div className="mt-auto grid grid-cols-2 gap-2">
                      <TapeDeckButton
                        size="sm"
                        variant="amber"
                        className="w-full"
                        onClick={() => void taste.likeGenre(showGenre.name)}
                      >
                        Like
                      </TapeDeckButton>
                      <TapeDeckButton
                        size="sm"
                        className="w-full"
                        onClick={() => hideGenre(showGenre.name)}
                      >
                        Hide
                      </TapeDeckButton>
                    </div>
                  </>
                );
              })()}
            </MachinedCard>
          </div>
        )}
          </div>
          {showScrubber && (
            <aside className={overlayRail ? 'absolute right-px inset-y-px z-20' : 'shrink-0 self-stretch'}>
              <ScrubberRail groups={timelineGroups} ariaLabel="Scrub through time" />
            </aside>
          )}
        </div>
      </ListViewportContext.Provider>
      <footer
        aria-label="Map legend"
        className="rounded-[4px] border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 font-mono"
      >
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-micro uppercase tracking-wider text-[var(--text-muted)]">
          <span>Legend</span>
          <span className="inline-flex items-center gap-1">
            <span aria-hidden="true" className="h-2 w-2 rounded-full" style={{ backgroundColor: 'rgb(var(--c-e5a00d))' }} />
            your music
          </span>
          <span className="inline-flex items-center gap-1">
            <span
              aria-hidden="true"
              className="h-2 w-2 rounded-full"
              style={{ backgroundColor: 'rgb(var(--c-ffd678))', boxShadow: '0 0 4px rgb(var(--c-ffd678))' }}
            />
            liked
          </span>
          {(taste.window === '30d' || taste.window === '365d') && (
            <span className="inline-flex items-center gap-1">
              <span aria-hidden="true" className="h-2 w-2 rounded-full" style={{ backgroundColor: 'rgb(var(--c-f4f1e8))' }} />
              to discover
            </span>
          )}
        </p>
      </footer>
    </section>
  );
};
