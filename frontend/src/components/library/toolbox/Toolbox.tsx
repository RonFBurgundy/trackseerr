import React from 'react';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { OverflowMenu } from '@/components/ui';
import { ToolboxDialogs } from './ToolboxDialogs';
import type {
  AlbumToolboxHost,
  ArtistToolboxHost,
  LibraryToolbarItem,
  LibraryToolboxHost,
  ToolContext,
  TrackToolboxHost,
} from './hosts';
import { useToolbox } from './useToolbox';

interface ToolboxLook {
  context: ToolContext;
  /** Accessible name of the trigger. */
  label: string;
  /** Small trigger for overlaying art tiles. */
  compact?: boolean;
  /** Replaces the three-dot trigger icon. */
  triggerIcon?: React.ReactNode;
  className?: string;
}

export type ToolboxProps =
  | (ToolboxLook & { entity: 'album'; item: AlbumItem | null; host: AlbumToolboxHost })
  | (ToolboxLook & { entity: 'artist'; item: ArtistItem | null; host: ArtistToolboxHost })
  | (ToolboxLook & { entity: 'track'; item: TrackItem | null; host: TrackToolboxHost })
  | (ToolboxLook & { entity: 'library'; item: LibraryToolbarItem | null; host: LibraryToolboxHost });

type ForEntity<E extends ToolboxProps['entity']> = Extract<ToolboxProps, { entity: E }>;

const AlbumToolbox: React.FC<ForEntity<'album'>> = ({ item, context, host, label, compact = false, triggerIcon, className }) => {
  const toolbox = useToolbox('album', item, context, host);
  return (
    <>
      <OverflowMenu items={toolbox.items} label={label} compact={compact} triggerIcon={triggerIcon} className={className} onOpen={toolbox.onMenuOpen} />
      {item !== null && <ToolboxDialogs entity="album" item={item} host={host} toolbox={toolbox} />}
    </>
  );
};

const ArtistToolbox: React.FC<ForEntity<'artist'>> = ({ item, context, host, label, compact = false, triggerIcon, className }) => {
  const toolbox = useToolbox('artist', item, context, host);
  return (
    <>
      <OverflowMenu items={toolbox.items} label={label} compact={compact} triggerIcon={triggerIcon} className={className} onOpen={toolbox.onMenuOpen} />
      {item !== null && <ToolboxDialogs entity="artist" item={item} host={host} toolbox={toolbox} />}
    </>
  );
};

const TrackToolbox: React.FC<ForEntity<'track'>> = ({ item, context, host, label, compact = false, triggerIcon, className }) => {
  const toolbox = useToolbox('track', item, context, host);
  return (
    <>
      <OverflowMenu items={toolbox.items} label={label} compact={compact} triggerIcon={triggerIcon} className={className} onOpen={toolbox.onMenuOpen} />
      {item !== null && <ToolboxDialogs entity="track" item={item} host={host} toolbox={toolbox} />}
    </>
  );
};

const LibraryToolbox: React.FC<ForEntity<'library'>> = ({ item, context, host, label, compact = false, triggerIcon, className }) => {
  const toolbox = useToolbox('library', item, context, host);
  return <OverflowMenu items={toolbox.items} label={label} compact={compact} triggerIcon={triggerIcon} className={className} onOpen={toolbox.onMenuOpen} />;
};

/**
 * The ⋯ toolbox: a grouped OverflowMenu plus every dialog its tools open. The same component serves albums, artists
 * and songs wherever they appear, so each shows the same menu.
 */
export const Toolbox: React.FC<ToolboxProps> = (props) => {
  switch (props.entity) {
    case 'album':
      return <AlbumToolbox {...props} />;
    case 'artist':
      return <ArtistToolbox {...props} />;
    case 'track':
      return <TrackToolbox {...props} />;
    case 'library':
      return <LibraryToolbox {...props} />;
  }
};
