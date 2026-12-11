import React from 'react';
import { Calendar as CalendarIcon, Disc3, Ticket } from 'lucide-react';
import type { ConcertShow } from '@/types/concerts';
import { formatShowDate, showHeadliner, showPlace } from '@/components/concerts/showFormat';
import type { CalendarItem, CalendarStatus } from '@/types/calendar';
import { CalendarStatusChip } from './CalendarStatusChip';
import { StatusChip } from '@/components/ui';
import { routeToHash } from '@/hooks/useAppRoute';
import { toDateKey } from '@/hooks/useCalendar';

export interface CalendarAgendaProps {
  items: CalendarItem[];
  onNavigateToAlbum?: (item: CalendarItem) => void;
  shows?: ConcertShow[];
  onOpenShow?: (show: ConcertShow) => void;
}

function formatDayHeader(dateStr: string): string {
  try {
    const parts = dateStr.split('-');
    if (parts.length === 3) {
      const d = new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10));
      return d.toLocaleDateString('default', {
        weekday: 'short',
        month: 'short',
        day: 'numeric',
      });
    }
  } catch {
    // fallback
  }
  return dateStr;
}

export const CalendarAgenda: React.FC<CalendarAgendaProps> = ({ items, onNavigateToAlbum, shows = [], onOpenShow }) => {
  const todayKey = toDateKey(new Date());

  // Group items by release_date
  const grouped = React.useMemo(() => {
    const map = new Map<string, CalendarItem[]>();
    for (const item of items) {
      const dateKey = item.release_date;
      const list = map.get(dateKey);
      if (list) {
        list.push(item);
      } else {
        map.set(dateKey, [item]);
      }
    }
    const showMap = new Map<string, ConcertShow[]>();
    for (const show of shows) {
      const list = showMap.get(show.local_date);
      if (list) list.push(show);
      else showMap.set(show.local_date, [show]);
      if (!map.has(show.local_date)) map.set(show.local_date, []);
    }
    // Sort ascending by date
    return Array.from(map.entries())
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([dateKey, dayItems]): [string, CalendarItem[], ConcertShow[]] => [dateKey, dayItems, showMap.get(dateKey) ?? []]);
  }, [items, shows]);

  if (items.length === 0 && shows.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center p-8 text-center rounded-[4px] border border-[#222222] bg-[#121212]">
        <CalendarIcon className="h-10 w-10 text-[var(--text-muted)] mb-3 opacity-60" />
        <h3 className="text-sm font-semibold text-[var(--text-primary)]">No Releases Found</h3>
        <p className="text-xs text-[var(--text-secondary)] font-mono mt-1">
          There are no releases recorded for monitored artists in this period.
        </p>
      </div>
    );
  }

  return (
    <div className="w-full space-y-4">
      {grouped.map(([dateKey, dayItems, dayShows]) => {
        const isToday = dateKey === todayKey;
        const dayLabel = formatDayHeader(dateKey);

        return (
          <div key={dateKey} className="space-y-2">
            {/* Day Header */}
            <div className="sticky top-0 z-10 flex items-center justify-between py-1 px-2 rounded-[3px] bg-[#161616] border border-[#262626] backdrop-blur">
              <span className="text-xs font-mono font-bold uppercase tracking-wider text-[var(--text-primary)] flex items-center gap-2">
                {dayLabel}
                {isToday && (
                  <StatusChip tone="attention">
                    Today
                  </StatusChip>
                )}
              </span>
              <span className="text-tiny font-mono text-[var(--text-muted)]">
                {[
                  dayItems.length > 0 ? `${dayItems.length} ${dayItems.length === 1 ? 'release' : 'releases'}` : null,
                  dayShows.length > 0 ? `${dayShows.length} ${dayShows.length === 1 ? 'show' : 'shows'}` : null,
                ]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            </div>

            {/* List of items on this day */}
            <div className="space-y-1.5">
              {dayItems.map((item) => {
                const href = routeToHash({
                  tab: 'library',
                  sub: 'artists',
                  detail: { artistId: item.artist_id, albumId: item.id },
                });

                return (
                  <a
                    key={item.id}
                    href={href}
                    onClick={(e) => {
                      if (onNavigateToAlbum && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
                        onNavigateToAlbum(item);
                      }
                    }}
                    className="flex items-center gap-3 p-2.5 rounded-[4px] bg-[#141414] hover:bg-[#1a1a1a] border border-[#222222] hover:border-[var(--border-hover)] transition-colors duration-100 group"
                  >
                    {/* Cover art */}
                    <div className="relative h-12 w-12 shrink-0 rounded-[3px] overflow-hidden bg-[#181818] border border-[#262626] flex items-center justify-center">
                      {item.cover_url ? (
                        <img
                          src={item.cover_url}
                          alt=""
                          loading="lazy"
                          decoding="async"
                          width={48}
                          height={48}
                          className="h-full w-full object-cover"
                        />
                      ) : (
                        <Disc3 className="h-6 w-6 text-[var(--text-muted)]" />
                      )}
                    </div>

                    {/* Details */}
                    <div className="flex-1 min-w-0 flex flex-col justify-center">
                      <div className="flex items-center gap-1.5 truncate">
                        <span className="font-semibold text-sm text-white group-hover:text-[var(--accent-amber)] truncate transition-colors">
                          {item.title}
                        </span>
                        {item.album_type && (
                          <StatusChip tone="neutral" className="shrink-0">
                            {item.album_type}
                          </StatusChip>
                        )}
                      </div>
                      <span className="text-xs text-[var(--text-secondary)] truncate">{item.artist_name}</span>
                    </div>

                    {/* Status Chip */}
                    <div className="shrink-0 flex items-center gap-1.5">
                      <CalendarStatusChip status={(item.status as CalendarStatus) || 'upcoming'} size="xs" />
                    </div>
                  </a>
                );
              })}
              {onOpenShow &&
                dayShows.map((show) => (
                  <button
                    key={show.id}
                    type="button"
                    onClick={() => onOpenShow(show)}
                    className="flex w-full items-center gap-3 rounded-[4px] border border-[#222222] border-l-2 border-l-[#ba478f] bg-[#141414] p-2.5 text-left transition-colors duration-100 hover:border-[var(--border-hover)] hover:border-l-[#ba478f] hover:bg-[#1a1a1a]"
                  >
                    <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-[3px] border border-[#ba478f]/40 bg-[#ba478f]/20 text-[#e599cf]">
                      <Ticket className="h-6 w-6" />
                    </span>
                    <span className="flex min-w-0 flex-1 flex-col justify-center">
                      <span className="truncate text-sm font-semibold text-white">{showHeadliner(show)}</span>
                      <span className="truncate text-xs text-[var(--text-secondary)]">
                        {[showPlace(show), formatShowDate(show.local_date)].filter(Boolean).join(' · ')}
                      </span>
                    </span>
                  </button>
                ))}
            </div>
          </div>
        );
      })}
    </div>
  );
};
