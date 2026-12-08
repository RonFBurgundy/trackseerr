import React from 'react';
import { StatusChip } from '@/components/ui';

export interface AdvancedSettingProps {
  show: boolean;
  children: React.ReactNode;
  className?: string;
}

/** Conditionally renders an advanced setting with a quiet left accent and "Advanced" badge. */
export const AdvancedSetting: React.FC<AdvancedSettingProps> = ({ show, children, className = '' }) => {
  if (!show) return null;
  return (
    <div className={`border-l border-[#2a2a2a] pl-3 ${className}`}>
      <div className="mb-1">
        <StatusChip tone="neutral">Advanced</StatusChip>
      </div>
      {children}
    </div>
  );
};
