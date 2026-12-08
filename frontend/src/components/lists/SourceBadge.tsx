import React from 'react';
import { StatusChip } from '@/components/ui';

export interface SourceBadgeProps {
  /** Server-reported `mode` (`native` | `lidarr`); renders nothing until known. */
  mode: string | null;
}

export const SourceBadge: React.FC<SourceBadgeProps> = ({ mode }) => {
  if (mode !== 'native' && mode !== 'lidarr') return null;
  return (
    <span className="inline-flex items-center gap-1.5 text-micro font-mono uppercase tracking-wider text-neutral-400">
      Source:
      <StatusChip tone="neutral">
        {mode === 'lidarr' ? 'Lidarr' : 'TrackSeerr'}
      </StatusChip>
    </span>
  );
};
