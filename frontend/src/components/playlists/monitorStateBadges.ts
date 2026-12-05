import type { StatusTone } from '@/components/ui';

export const MONITOR_STATE_BADGES = {
  monitored: {
    label: 'Monitored',
    title: "In your library's wanted list and searched automatically",
  },
  grabbed: {
    label: 'Downloading',
    title: 'Being downloaded',
  },
  requested: {
    label: 'Requested',
    title: 'Requested and being searched, but not in the music catalog yet',
  },
  not_monitored: {
    label: 'Not monitored',
    title: 'Not monitored or requested',
  },
} as const;

export type MonitorState = keyof typeof MONITOR_STATE_BADGES;

export const MONITOR_STATE_TONE: Record<MonitorState, StatusTone> = {
  monitored: 'info',
  grabbed: 'info',
  requested: 'info',
  not_monitored: 'neutral',
};
