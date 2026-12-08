import React from 'react';

export interface AdvancedSettingProps {
  show: boolean;
  children: React.ReactNode;
  className?: string;
}

/** Conditionally renders an advanced setting with an amber LED indicator and left accent bar. */
export const AdvancedSetting: React.FC<AdvancedSettingProps> = ({ show, children, className = '' }) => {
  if (!show) return null;
  return (
    <div
      className={`border-l-2 border-amber/60 bg-amber/[0.03] rounded-r-[4px] py-2 pr-2.5 pl-3 ${className}`}
    >
      <div className="mb-1.5 flex items-center gap-1.5">
        <span
          aria-hidden="true"
          className="inline-block h-1.5 w-1.5 shrink-0 rounded-full bg-[#e5a00d] shadow-[0_0_6px_rgba(229,160,13,0.8)]"
        />
        <span className="text-micro font-mono uppercase tracking-wider text-[#e5a00d]/90">
          Advanced
        </span>
      </div>
      {children}
    </div>
  );
};
