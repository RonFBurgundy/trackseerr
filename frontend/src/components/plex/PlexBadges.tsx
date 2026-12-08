import React from 'react';
import { StatusChip } from '@/components/ui';
import type { PlexPlaylistKind, PlexPlaylistOwner } from '@/types/models';

export const PlexKindBadge: React.FC<{ kind: PlexPlaylistKind }> = ({ kind }) => (
  <StatusChip tone="neutral">
    {kind === 'smart' ? 'Smart' : 'Regular'}
  </StatusChip>
);

const OWNER_LABEL: Record<PlexPlaylistOwner, string> = {
  trackseerr: 'TrackSeerr',
  user: 'Yours',
  plexamp: 'Plexamp',
};

export const PlexOwnerBadge: React.FC<{ owner: PlexPlaylistOwner }> = ({ owner }) => (
  <StatusChip tone="neutral">{OWNER_LABEL[owner]}</StatusChip>
);
