import React from 'react';

export interface ProgressMeterProps {
  /** 0-1 fraction. */
  value: number;
  tone?: 'default' | 'warning';
}

/** Recessed tape-counter bar with an amber fill. */
export const ProgressMeter: React.FC<ProgressMeterProps> = ({ value, tone = 'default' }) => {
  const pct = Math.max(0, Math.min(100, Math.round((Number.isFinite(value) ? value : 0) * 100)));
  const fill = tone === 'warning' ? 'bg-red-500' : 'bg-amber shadow-[0_0_6px_rgb(var(--c-e5a00d)/0.5)]';
  return (
    <div className="flex items-center gap-2 w-full min-w-0">
      <div
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        className="relative h-2 flex-1 min-w-[48px] bg-ink-0d border border-ink-1f rounded-[2px] shadow-[inset_0_1px_2px_rgba(0,0,0,0.8)] overflow-hidden"
      >
        <div className={`h-full ${fill}`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-micro font-mono text-neutral-400 w-8 text-right tabular-nums">{pct}%</span>
    </div>
  );
};
