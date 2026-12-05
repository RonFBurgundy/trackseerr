import React from 'react';

export type MonitorLedState = 'monitored' | 'unmonitored' | 'excluded';

export interface MonitorLedProps {
  state: MonitorLedState;
  className?: string;
}

const STATE_LABELS: Record<MonitorLedState, string> = {
  monitored: 'Monitored',
  unmonitored: 'Not monitored',
  excluded: 'Excluded',
};

const STATE_CLASSES: Record<MonitorLedState, string> = {
  monitored: 'bg-[#e5a00d] shadow-[0_0_6px_rgba(229,160,13,0.8)]',
  unmonitored: 'border border-neutral-600 bg-transparent',
  excluded: 'bg-red-500/80',
};

/** Compact status LED indicating whether a row item is monitored, unmonitored, or excluded. */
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
