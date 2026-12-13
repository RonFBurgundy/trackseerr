import React from 'react';
import type { AlbumItem, ArtistItem, TrackItem } from '@/types/models';
import { AlbumDialogs } from './AlbumDialogs';
import { ArtistDialogs } from './ArtistDialogs';
import { TrackDialogs } from './TrackDialogs';
import type { AlbumToolboxHost, ArtistToolboxHost, TrackToolboxHost } from './hosts';
import type { UseToolboxReturn } from './useToolbox';

/** The dialogs for one entity, chosen by `entity` so each branch is fully typed. */
export type ToolboxDialogsProps =
  | { entity: 'album'; item: AlbumItem; host: AlbumToolboxHost; toolbox: UseToolboxReturn }
  | { entity: 'artist'; item: ArtistItem; host: ArtistToolboxHost; toolbox: UseToolboxReturn }
  | { entity: 'track'; item: TrackItem; host: TrackToolboxHost; toolbox: UseToolboxReturn };

/** The one place the dialogs opened by tools are rendered; only the open one is mounted. */
export const ToolboxDialogs: React.FC<ToolboxDialogsProps> = (props) => {
  switch (props.entity) {
    case 'album':
      return <AlbumDialogs album={props.item} host={props.host} toolbox={props.toolbox} />;
    case 'artist':
      return <ArtistDialogs artist={props.item} host={props.host} toolbox={props.toolbox} />;
    case 'track':
      return <TrackDialogs track={props.item} host={props.host} toolbox={props.toolbox} />;
  }
};
