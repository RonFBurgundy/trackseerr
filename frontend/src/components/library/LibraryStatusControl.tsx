import React, { useMemo } from 'react';
import { CalendarClock, Eye, Square } from 'lucide-react';
import { MonitorLed, OverflowMenu, type MonitorLedState, type OverflowMenuItem } from '@/components/ui';

export type LibraryStatus =
  | 'monitored'
  | 'unmonitored'
  | 'missing'
  | 'collecting'
  | 'upgrade'
  | 'done'
  | 'active'
  | 'upcoming'
  | 'ended';

export interface LibraryStatusControlProps {
  tab: 'artists' | 'albums' | 'tracks';
  value: LibraryStatus | null;
  onChange: (v: LibraryStatus | null) => void;
  lidarrMode: boolean;
  count?: number | null;
}

interface StatusOption {
  value: LibraryStatus | null;
  label: string;
  led?: MonitorLedState;
  icon?: React.ReactNode;
  artistsOnly?: boolean;
  lidarrSupported?: boolean;
}

const STATUS_OPTIONS: ReadonlyArray<StatusOption> = [
  { value: null, label: 'All', lidarrSupported: true },
  { value: 'monitored', label: 'Monitored', led: 'monitored', lidarrSupported: true },
  { value: 'missing', label: 'Missing', led: 'missing' },
  { value: 'collecting', label: 'Getting it myself', led: 'collecting' },
  { value: 'upgrade', label: 'Upgrade wanted', led: 'upgrade' },
  { value: 'done', label: 'Done', led: 'done' },
  { value: 'unmonitored', label: 'Unmonitored', led: 'unmonitored' },
  { value: 'active', label: 'Downloading', led: 'active' },
  { value: 'upcoming', label: 'Upcoming', icon: <CalendarClock className="h-3.5 w-3.5 text-neutral-400" /> },
  { value: 'ended', label: 'Ended', icon: <Square className="h-3.5 w-3.5 text-neutral-400" />, artistsOnly: true },
];

const PILL_CLASS: Record<LibraryStatus, string> = {
  missing: 'bg-[#e5a00d] text-black',
  collecting: 'bg-[var(--status-collecting)] text-black',
  monitored: 'bg-[#e5a00d] text-black',
  upcoming: 'bg-[#e5a00d] text-black',
  ended: 'bg-[#e5a00d] text-black',
  upgrade: 'bg-[#bef264] text-black',
  done: 'bg-[var(--status-success)] text-black',
  active: 'bg-[var(--status-info)] text-black',
  unmonitored: 'bg-neutral-700 text-white',
};

function formatBadgeCount(n: number): string {
  if (n <= 999) return String(n);
  if (n < 10_000) return `${(n / 1000).toFixed(1).replace(/\.0$/, '')}k`;
  return `${Math.floor(n / 1000)}k`;
}

function renderTriggerBadge(value: LibraryStatus | null, count?: number | null): React.ReactNode {
  if (!value) return undefined;
  if (typeof count === 'number') {
    return (
      <span
        className={`min-w-4 h-4 px-1 rounded-[3px] text-micro leading-4 font-mono font-bold text-center whitespace-nowrap ${PILL_CLASS[value]}`}
      >
        {formatBadgeCount(count)}
      </span>
    );
  }
  if (value === 'upcoming' || value === 'ended' || value === 'monitored') {
    return <span className="h-1.5 w-1.5 rounded-full bg-[#e5a00d]" />;
  }
  return <MonitorLed state={value} />;
}

/** Compact eye-icon menu filtering a Library tab by monitoring/file/lifecycle status. */
export const LibraryStatusControl: React.FC<LibraryStatusControlProps> = ({
  tab,
  value,
  onChange,
  lidarrMode,
  count,
}) => {
  const items = useMemo<OverflowMenuItem[]>(() => {
    return STATUS_OPTIONS.filter((opt) => {
      if (lidarrMode && !opt.lidarrSupported) return false;
      if (opt.artistsOnly && tab !== 'artists') return false;
      return true;
    }).map((opt) => ({
      key: opt.value ?? 'all',
      label: opt.label,
      icon: opt.led ? <MonitorLed state={opt.led} /> : opt.icon,
      checked: value === opt.value,
      onSelect: () => onChange(opt.value),
    }));
  }, [tab, value, onChange, lidarrMode]);

  const activeLabel = value ? STATUS_OPTIONS.find((opt) => opt.value === value)?.label : undefined;

  const countLabel = activeLabel && typeof count === 'number' ? `, ${count} shown` : '';

  return (
    <OverflowMenu
      items={items}
      label={`Status filter${activeLabel ? `: ${activeLabel}` : ''}${countLabel}`}
      triggerIcon={<Eye className="h-4 w-4" />}
      triggerBadge={renderTriggerBadge(value, count)}
    />
  );
};
