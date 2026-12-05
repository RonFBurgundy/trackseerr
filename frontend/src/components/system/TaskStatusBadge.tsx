import React from 'react';
import { Loader2 } from 'lucide-react';
import { StatusChip } from '@/components/ui';
import { statusLabel, statusTone } from './taskFormat';

export interface TaskStatusBadgeProps {
  status: string | null | undefined;
  className?: string;
}

/** Status / run-result chip. A running status gets the spinner and a slow pulse (motion-safe only). */
export const TaskStatusBadge: React.FC<TaskStatusBadgeProps> = React.memo(({ status, className = '' }) => {
  const tone = statusTone(status);
  const running = tone === 'info';
  return (
    <StatusChip tone={tone} className={`${running ? 'motion-safe:animate-pulse' : ''} ${className}`}>
      {running && <Loader2 className="h-3 w-3 motion-safe:animate-spin mr-1 inline" aria-hidden="true" />}
      {statusLabel(status)}
    </StatusChip>
  );
});
TaskStatusBadge.displayName = 'TaskStatusBadge';
