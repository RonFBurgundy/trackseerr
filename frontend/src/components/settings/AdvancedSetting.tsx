import React from 'react';

export interface AdvancedSettingProps {
  show: boolean;
  children: React.ReactNode;
  className?: string;
}

/** Conditionally renders an advanced setting with a phosphor-green LED indicator and left accent bar. */
export const AdvancedSetting: React.FC<AdvancedSettingProps> = ({ show, children, className = '' }) => {
  if (!show) return null;
  return (
    <div
      className={`border-l-2 border-status-success/50 bg-status-success/[0.03] rounded-r-[4px] py-2 pr-2.5 pl-3 ${className}`}
    >
      <div className="mb-1.5 flex items-center gap-1.5">
        <span
          aria-hidden="true"
          className="inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-c-22c55e shadow-[0_0_6px_rgb(var(--c-22c55e)/0.8)]"
        />
        <span className="text-micro font-mono uppercase tracking-wider text-c-22c55e/90">
          Advanced
        </span>
      </div>
      {children}
    </div>
  );
};
