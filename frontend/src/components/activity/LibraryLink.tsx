import React from 'react';
import { routeToHash } from '@/hooks/useAppRoute';
import { orDash } from '@/components/lists';

export interface LibraryLinkProps {
  kind: 'artist' | 'album';
  /** Library id (Lidarr id in Lidarr mode, native id otherwise); without it the text renders unlinked. */
  id: string | null | undefined;
  label: string | null | undefined;
  /** Album links open this instead of navigating to Library (work queues show the album on top). */
  onOpenAlbum?: (albumId: string) => void;
}

/** Name that deep-links to the library artist / album view when its id is known. */
export const LibraryLink: React.FC<LibraryLinkProps> = ({ kind, id, label, onOpenAlbum }) => {
  if (!id || !label || !label.trim()) return <>{orDash(label)}</>;
  if (kind === 'album' && onOpenAlbum) {
    return (
      <button
        type="button"
        onClick={() => onOpenAlbum(id)}
        className="text-left hover:text-[var(--accent-amber)] hover:underline"
        title="Open album"
      >
        {label}
      </button>
    );
  }
  const href =
    kind === 'artist'
      ? routeToHash({ tab: 'library', sub: 'artists', detail: { artistId: id } })
      : routeToHash({ tab: 'library', sub: 'albums', detail: { albumId: id } });
  return (
    <a href={href} className="hover:text-[var(--accent-amber)] hover:underline" title={`Open ${kind} in library`}>
      {label}
    </a>
  );
};
