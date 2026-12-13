import React from 'react';
import { Check } from 'lucide-react';
import { StatusChip } from '@/components/ui';
import type { DiscoveryStatus } from '@/types/models';
import { isOwnedStatus, isPendingStatus } from './profileItems';

export interface ProfileStatusBadgeProps {
  status: DiscoveryStatus;
  requestStatus?: string | null;
  isAdmin?: boolean;
  /** Tracks owned / total, shown for `partial`. */
  have?: number | null;
  total?: number | null;
  className?: string;
}

/** Small status chip; renders nothing for statuses with nothing to say (`none`, `missing`). */
export const ProfileStatusBadge: React.FC<ProfileStatusBadgeProps> = React.memo(({ status, requestStatus, isAdmin = false, have, total, className = '' }) => {
  if (isOwnedStatus(status)) {
    return (
      <StatusChip solid tone="success" className={className}>
        <Check className="inline h-3 w-3 mr-1 align-text-bottom" />
        In Library
      </StatusChip>
    );
  }
  if (status === 'partial') {
    const counts = have != null && total != null ? ` ${have}/${total}` : '';
    return <StatusChip solid tone="attention" className={className}>Partial{counts}</StatusChip>;
  }
  if (status === 'collecting') {
    return <StatusChip solid tone="collecting" className={className}>Getting it myself</StatusChip>;
  }
  if (status === 'monitored') {
    return <StatusChip solid tone="info" className={className}>{isAdmin ? 'Monitored' : 'Requested'}</StatusChip>;
  }
  if (isPendingStatus(status)) {
    return (
      <StatusChip solid tone="info" className={className}>
        {status === 'pending' || requestStatus?.toLowerCase() === 'pending' ? 'Pending approval' : 'Requested'}
      </StatusChip>
    );
  }
  if (status === 'processing') {
    return <StatusChip solid tone="info" className={className}>Processing</StatusChip>;
  }
  if (status === 'rejected') {
    return <StatusChip solid tone="error" className={className}>Rejected</StatusChip>;
  }
  return null;
});
ProfileStatusBadge.displayName = 'ProfileStatusBadge';
