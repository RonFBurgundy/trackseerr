import React from 'react';
import { tileArtSources } from './artSrc';
import { User } from 'lucide-react';
import type { ArtistItem } from '@/types/models';
import { useLibraryInProgressView } from '@/hooks/useLibraryInProgress';
import { MachinedCard, SelectionCheckbox } from '@/components/ui';
import { ArtistStatusBadge } from './ArtistStatusBadge';
import { CoverImage } from './CoverImage';
import { Toolbox, type ArtistToolboxHost } from './toolbox';

/** Selection-mode wiring for a tile: clicking selects instead of opening. */
export interface TileSelection {
  checked: boolean;
  locked: boolean;
  onToggle: () => void;
}

export interface ArtistTileProps {
  artist: ArtistItem;
  /** Effective flag (server value or pending optimistic one). */
  monitored: boolean;
  onOpen: (artistId: number | string) => void;
  /** Present while the bulk editor is active. */
  selection?: TileSelection;
  /** Wiring for the ⋯ toolbox in the art's corner. Left out, the tile has no menu. */
  toolbox?: ArtistToolboxHost;
}

/** Compact artwork tile for the artists grid: art, name, counts and the status LED. Monitoring lives in the detail view. */
export const ArtistTile: React.FC<ArtistTileProps> = React.memo(({ artist, monitored, onOpen, selection, toolbox }) => {
  const { isArtistActive } = useLibraryInProgressView();
  return (
  <MachinedCard
    interactive
    role="button"
    tabIndex={0}
    aria-label={selection ? `Select ${artist.name}` : `Open ${artist.name}`}
    onClick={() => (selection ? (selection.locked ? undefined : selection.onToggle()) : onOpen(artist.id))}
    onKeyDown={(e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        if (selection) {
          if (!selection.locked) selection.onToggle();
        } else onOpen(artist.id);
      }
    }}
    className={`relative overflow-hidden group ${selection?.checked ? 'ring-1 ring-[var(--accent-amber)]' : ''}`}
  >
    {selection && (
      <SelectionCheckbox
        checked={selection.checked}
        disabled={selection.locked}
        label={`Select ${artist.name}`}
        name="select-artist"
        onChange={selection.onToggle}
      />
    )}
    <ArtistStatusBadge
      artist={artist}
      monitored={monitored}
      cutoffUnmet={artist.cutoff_unmet_track_count}
      missing={artist.missing_track_count}
      collectingMissing={artist.collecting_missing_track_count}
      inProgress={isArtistActive(artist.id)}
    />
    <div className="relative aspect-square w-full bg-[var(--bg-surface-elevated)] flex items-center justify-center overflow-hidden">
      <CoverImage
        src={artist.image_url ? tileArtSources(artist.image_url).src : null}
        srcSet={artist.image_url ? tileArtSources(artist.image_url).srcSet : undefined}
        alt=""
        width={160}
        height={160}
        className="w-full h-full object-cover"
        loading="lazy"
        decoding="async"
        fallback={<User className="h-1/3 w-1/3 text-neutral-700" />}
      />
      {toolbox && !selection && (
        // Taps here must not open the artist (menus and dialogs portal out but their events still bubble through here).
        <span
          className="absolute bottom-1 right-1 z-10"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <Toolbox
            entity="artist"
            item={artist}
            context="library-tile"
            host={toolbox}
            label={`Tools for ${artist.name}`}
            compact
          />
        </span>
      )}
    </div>
    <div className="p-1.5 space-y-0.5">
      <h4
        className="font-bold text-xs leading-4 text-white truncate group-hover:text-[var(--accent-amber)] transition-colors"
        title={artist.name}
      >
        {artist.name}
      </h4>
      <p className="text-micro leading-[14px] text-neutral-400 font-mono truncate">
        {artist.album_count || 0} albums &bull; {artist.track_count || 0} tracks
      </p>
    </div>
  </MachinedCard>
  );
});
ArtistTile.displayName = 'ArtistTile';
