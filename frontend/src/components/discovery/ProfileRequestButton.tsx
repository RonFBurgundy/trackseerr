import React from 'react';
import { Check, Loader2, Plus } from 'lucide-react';
import { TapeDeckButton } from '@/components/ui';
import type { DiscoveryStatus } from '@/types/models';
import { requestStateOf } from './itemStatus';

export interface ProfileRequestButtonProps {
  status: DiscoveryStatus;
  requestStatus?: string | null;
  isAdmin?: boolean;
  /** A request for this item is in flight. */
  busy: boolean;
  onRequest: () => void;
  /** Label of the actionable state. */
  label?: string;
  size?: 'sm' | 'md';
  className?: string;
}

/** Request key following the Discover card conventions: disabled "In Library / Requested / Processing", else amber Request. */
export const ProfileRequestButton: React.FC<ProfileRequestButtonProps> = React.memo(
  ({ status, requestStatus, isAdmin = false, busy, onRequest, label = 'Request', size = 'sm', className = '' }) => {
    const iconClass = size === 'sm' ? 'h-3.5 w-3.5' : 'h-4 w-4';
    const state = requestStateOf(status);
    if (state === 'owned') {
      return (
        <TapeDeckButton size={size} disabled className={`text-emerald-400 border-emerald-500/30 bg-emerald-950/20 ${className}`} icon={<Check className={iconClass} />}>
          In Library
        </TapeDeckButton>
      );
    }
    if (state === 'collecting') {
      return (
        <TapeDeckButton size={size} disabled className={`text-status-collecting border-status-collecting/30 ${className}`} icon={<Check className={iconClass} />}>
          Getting it myself
        </TapeDeckButton>
      );
    }
    if (state === 'monitored') {
      return (
        <TapeDeckButton size={size} disabled className={`text-info-400 border-info-500/30 ${className}`} icon={<Check className={iconClass} />}>
          {isAdmin ? 'Monitored' : 'Requested'}
        </TapeDeckButton>
      );
    }
    if (state === 'requested') {
      return (
        <TapeDeckButton size={size} disabled className={`text-info-400 border-info-500/30 ${className}`} icon={<Check className={iconClass} />}>
          {status === 'pending' || requestStatus?.toLowerCase() === 'pending' ? 'Pending approval' : 'Requested'}
        </TapeDeckButton>
      );
    }
    if (busy || state === 'processing') {
      return (
        <TapeDeckButton size={size} disabled className={`text-info-400 border-info-500/30 ${className}`} icon={<Loader2 className={`${iconClass} animate-spin`} />}>
          Processing
        </TapeDeckButton>
      );
    }
    return (
      <TapeDeckButton
        size={size}
        variant="amber"
        className={className}
        onClick={(e) => {
          e.stopPropagation();
          onRequest();
        }}
        icon={<Plus className={iconClass} />}
      >
        {label}
      </TapeDeckButton>
    );
  }
);
ProfileRequestButton.displayName = 'ProfileRequestButton';
