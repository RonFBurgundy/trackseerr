import React from 'react';
import type { AlbumItem } from '@/types/models';
import { OverflowMenu } from '@/components/ui';
import { ToolboxDialogs } from './ToolboxDialogs';
import type { ToolContext } from './tools';
import { useToolbox, type ToolboxHost } from './useToolbox';

export interface ToolboxProps {
  entity: 'album';
  item: AlbumItem | null;
  context: ToolContext;
  host: ToolboxHost;
  /** Accessible name of the trigger. */
  label: string;
  /** Small trigger for overlaying art tiles. */
  compact?: boolean;
  /** Replaces the three-dot trigger icon. */
  triggerIcon?: React.ReactNode;
  className?: string;
}

/**
 * The ⋯ toolbox: a grouped OverflowMenu plus every dialog its tools open. The same component serves the artist page
 * cards, the album window header and the Library tiles, so they all show the same menu.
 */
export const Toolbox: React.FC<ToolboxProps> = ({
  entity,
  item,
  context,
  host,
  label,
  compact = false,
  triggerIcon,
  className,
}) => {
  const toolbox = useToolbox(entity, item, context, host);
  return (
    <>
      <OverflowMenu items={toolbox.items} label={label} compact={compact} triggerIcon={triggerIcon} className={className} />
      {item !== null && <ToolboxDialogs album={item} host={host} toolbox={toolbox} />}
    </>
  );
};
