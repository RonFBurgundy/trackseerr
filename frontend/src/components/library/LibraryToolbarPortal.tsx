import React from 'react';
import { createPortal } from 'react-dom';
import type { ListSortDir } from '@/types/activity';
import type { LibrarySortOption } from '@/hooks/useLibraryCatalog';

export interface LibraryToolbarPortalProps {
  /** The `display: contents` slot owned by the page toolbar; null until it mounts. */
  slot: HTMLElement | null;
  children: React.ReactNode;
}

/** Renders a panel's controls (select mode, sort) inside the page's single toolbar row. */
export const LibraryToolbarPortal: React.FC<LibraryToolbarPortalProps> = ({ slot, children }) =>
  slot ? createPortal(children, slot) : null;

export interface LibrarySelectAction {
  active: boolean;
  toggle: () => void;
}

export interface LibrarySortAction {
  options: ReadonlyArray<LibrarySortOption>;
  sortKey: string;
  sortDir: ListSortDir;
  onChange: (key: string, dir: ListSortDir) => void;
}
