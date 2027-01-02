import React from 'react';

export type MonitorLedState =
  | 'monitored'
  | 'unmonitored'
  | 'excluded'
  | 'missing'
  | 'upgrade'
  | 'done'
  | 'active'
  | 'collecting';

export interface MonitorLedProps {
  state: MonitorLedState;
  className?: string;
}

const STATE_LABELS: Record<MonitorLedState, string> = {
  monitored: 'Monitored',
  unmonitored: 'Not monitored',
  excluded: 'Excluded',
  missing: 'Monitored, files missing',
  upgrade: 'Below quality cutoff, upgrade wanted',
  done: 'Downloaded',
  active: 'Downloading now',
  collecting: 'Getting it myself: waiting on you to buy or rip it',
};

const STATE_CLASSES: Record<MonitorLedState, string> = {
  monitored: 'bg-amber shadow-[0_0_6px_rgb(var(--c-e5a00d)/0.8)]',
  unmonitored: 'border border-[var(--text-muted)] bg-transparent',
  excluded: 'bg-red-500/80',
  missing: 'bg-amber shadow-[0_0_6px_rgb(var(--c-e5a00d)/0.8)]',
  upgrade: 'bg-[radial-gradient(circle_at_35%_30%,rgb(var(--c-f7fee7))_0,rgb(var(--c-bef264))_25%,rgb(var(--c-84cc16))_70%)] shadow-[0_0_6px_rgb(var(--c-a3e635)/0.75)]',
  done: 'bg-[var(--status-success)] shadow-[0_0_6px_var(--status-success)]',
  active: 'bg-[var(--status-info)] led-pulse',
  collecting: 'bg-[var(--status-collecting)] shadow-[0_0_6px_var(--status-collecting)]',
};

/** Compact status LED indicating monitoring, file, cutoff, and download state for a row item. */
export const MonitorLed: React.FC<MonitorLedProps> = React.memo(({ state, className = '' }) => {
  const label = STATE_LABELS[state];
  return (
    <span
      role="img"
      aria-label={label}
      title={label}
      className={`inline-block h-2 w-2 shrink-0 rounded-full ${STATE_CLASSES[state]} ${className}`.trim()}
    />
  );
});

MonitorLed.displayName = 'MonitorLed';
