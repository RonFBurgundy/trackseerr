import React from 'react';
import { StatusChip, type StatusTone } from '@/components/ui';
import type { CalendarStatus } from '@/types/calendar';

export interface CalendarStatusChipProps {
  status: CalendarStatus;
  className?: string;
  size?: 'sm' | 'xs';
}

const STATUS_STYLES: Record<CalendarStatus, { label: string; tone: StatusTone; dotClass: string }> = {
  downloaded: {
    label: 'Downloaded',
    tone: 'success',
    dotClass: 'bg-status-success',
  },
  partial: {
    label: 'Partial',
    tone: 'attention',
    dotClass: 'bg-amber',
  },
  missing: {
    label: 'Missing',
    tone: 'attention',
    dotClass: 'bg-amber',
  },
  upcoming: {
    label: 'Upcoming',
    tone: 'info',
    dotClass: 'bg-status-info',
  },
};

export const CalendarStatusChip: React.FC<CalendarStatusChipProps> = ({ status, className = '', size = 'xs' }) => {
  const meta = STATUS_STYLES[status] ?? STATUS_STYLES.upcoming;
  const padding = size === 'sm' ? 'px-2 py-0.5 text-tiny' : 'px-1.5 py-0.2 text-micro';

  return (
    <StatusChip tone={meta.tone} className={`${padding} ${className}`}>
      <span aria-hidden="true" className={`inline-block h-1.5 w-1.5 rounded-full shrink-0 mr-1.5 ${meta.dotClass}`} />
      <span>{meta.label}</span>
    </StatusChip>
  );
};
