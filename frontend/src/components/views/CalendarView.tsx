import React, { useMemo, useState } from 'react';
import { ChevronLeft, ChevronRight, Loader2, Rss } from 'lucide-react';
import { PageFrame } from '@/components/layout';
import { TactileSwitch, TapeDeckButton, ToastBanner } from '@/components/ui';
import { CalendarAgenda, CalendarGrid, CalendarSubscribeModal } from '@/components/calendar';
import { ShowDetailModal } from '@/components/concerts';
import { useSavedShows } from '@/hooks/useConcerts';
import type { ConcertShow } from '@/types/concerts';
import { useCalendar } from '@/hooks/useCalendar';
import { useRefreshHandler } from '@/hooks/useRefreshHandler';
import { useToast } from '@/hooks/useToast';
import type { AppRoute, NavigateOptions } from '@/hooks/useAppRoute';
import type { CalendarItem } from '@/types/calendar';

export interface CalendarViewProps {
  onNavigate?: (route: AppRoute, options?: NavigateOptions) => void;
  tabs?: React.ReactNode;
}

export const CalendarView: React.FC<CalendarViewProps> = ({ onNavigate, tabs }) => {
  const { toast, showToast } = useToast();
  const [openShow, setOpenShow] = useState<ConcertShow | null>(null);
  const [isSubscribeOpen, setIsSubscribeOpen] = useState(false);

  const {
    currentDate,
    monthLabel,
    items,
    itemsByDate,
    isLoading,
    error,
    showUnmonitored,
    goToPrevMonth,
    goToNextMonth,
    goToToday,
    toggleUnmonitored,
    startDate,
    endDate,
    refetch,
  } = useCalendar();
  const savedShows = useSavedShows(true, showToast);
  const { reload: reloadShows } = savedShows;
  const visibleShows = useMemo(
    () => savedShows.items.filter((s) => s.local_date >= startDate && s.local_date <= endDate),
    [savedShows.items, startDate, endDate]
  );
  const showsByDate = useMemo(() => {
    const map = new Map<string, ConcertShow[]>();
    for (const show of visibleShows) {
      const list = map.get(show.local_date);
      if (list) list.push(show);
      else map.set(show.local_date, [show]);
    }
    return map;
  }, [visibleShows]);

  useRefreshHandler(() => void Promise.all([refetch(), reloadShows()]));

  const handleOpenAlbum = (item: CalendarItem) => {
    if (onNavigate) {
      onNavigate({
        tab: 'library',
        sub: 'artists',
        detail: { artistId: item.artist_id, albumId: item.id },
      });
    }
  };

  return (
    <PageFrame
      bodyClassName="space-y-4"
      nav={
        <div className="space-y-2">
          {tabs}
          {toast && <ToastBanner message={toast.message} tone={toast.tone} />}
          {error && <ToastBanner message={error} tone="error" />}

          {/* Recessed transport bay toolbar */}
          <div className="tape-transport-bay flex flex-wrap items-center justify-between gap-2 p-1 bg-[#0d0d0d] border border-[#1f1f1f] rounded-[4px]">
            {/* Month navigation controls */}
            <div className="flex items-center gap-1.5">
              <TapeDeckButton
                type="button"
                size="sm"
                onClick={goToPrevMonth}
                aria-label="Previous month"
                icon={<ChevronLeft className="h-4 w-4" />}
              />
              <TapeDeckButton type="button" size="sm" onClick={goToToday}>
                Today
              </TapeDeckButton>
              <TapeDeckButton
                type="button"
                size="sm"
                onClick={goToNextMonth}
                aria-label="Next month"
                icon={<ChevronRight className="h-4 w-4" />}
              />
              <span className="ml-2 font-mono text-xs sm:text-sm font-bold uppercase tracking-wider text-white flex items-center gap-2">
                {monthLabel}
                {isLoading && <Loader2 className="h-3 w-3 animate-spin text-[var(--accent-amber)]" />}
              </span>
            </div>

            {/* Actions & Filters */}
            <div className="flex items-center gap-2">
              {/* Show unmonitored toggle */}
              <TactileSwitch
                id="calendar-show-unmonitored"
                name="calendar_show_unmonitored"
                label="Show unmonitored"
                checked={showUnmonitored}
                onChange={toggleUnmonitored}
              />

              {/* Subscribe button */}
              <TapeDeckButton
                type="button"
                size="sm"
                variant="amber"
                onClick={() => setIsSubscribeOpen(true)}
                icon={<Rss className="h-3.5 w-3.5" />}
              >
                Subscribe (iCal)
              </TapeDeckButton>
            </div>
          </div>
        </div>
      }
    >
      {/* Desktop View: Month Grid */}
      <div className="hidden md:block">
        <CalendarGrid
          currentDate={currentDate}
          itemsByDate={itemsByDate}
          onNavigateToAlbum={handleOpenAlbum}
          showsByDate={showsByDate}
          onOpenShow={setOpenShow}
        />
      </div>

      {/* Mobile View: Agenda List */}
      <div className="block md:hidden">
        <CalendarAgenda items={items} onNavigateToAlbum={handleOpenAlbum} shows={visibleShows} onOpenShow={setOpenShow} />
      </div>

      <ShowDetailModal
        show={openShow}
        onClose={() => setOpenShow(null)}
        onToggleSaved={async (show) => {
          const wasSaved = show.saved;
          const ok = await savedShows.toggleSaved(show);
          if (ok && wasSaved) setOpenShow(null);
        }}
        onToast={showToast}
      />

      {/* Subscribe Modal */}
      <CalendarSubscribeModal
        isOpen={isSubscribeOpen}
        onClose={() => setIsSubscribeOpen(false)}
      />
    </PageFrame>
  );
};
