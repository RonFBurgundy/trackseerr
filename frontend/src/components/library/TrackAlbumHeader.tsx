import React from 'react';
import { ChevronDown, ChevronRight, Disc3 } from 'lucide-react';
import type { TrackItem } from '@/types/models';
import { CoverImage } from './CoverImage';
import { sizedArtUrl } from './artSrc';

export interface TrackAlbumHeaderProps {
  track: TrackItem;
  collapsed: boolean;
  onToggle: () => void;
  onOpenAlbum: (albumId: string) => void;
  onOpenArtist: (artistId: string) => void;
}

/** Desktop group header for an album in the Tracks tab's Albums view. */
export const TrackAlbumHeader: React.FC<TrackAlbumHeaderProps> = React.memo(
  ({ track, collapsed, onToggle, onOpenAlbum, onOpenArtist }) => {
    const albumTitle = track.album_title || 'Unknown Album';
    const ChevronIcon = collapsed ? ChevronRight : ChevronDown;

    const metaParts: React.ReactNode[] = [];
    if (track.artist_name) {
      metaParts.push(
        track.artist_id ? (
          <button
            key="artist"
            type="button"
            onClick={() => {
              if (track.artist_id) onOpenArtist(track.artist_id);
            }}
            className="min-w-0 truncate text-left hover:text-white hover:underline"
            title={`Open artist: ${track.artist_name}`}
            aria-label={`Open artist ${track.artist_name}`}
          >
            {track.artist_name}
          </button>
        ) : (
          <span key="artist" className="min-w-0 truncate">
            {track.artist_name}
          </span>
        )
      );
    }
    if (track.year) {
      metaParts.push(
        <span key="year" className="tabular-nums shrink-0">
          {track.year}
        </span>
      );
    }
    if (track.genre) {
      metaParts.push(
        <span key="genre" className="min-w-0 truncate">
          {track.genre}
        </span>
      );
    }

    return (
      <div className="flex min-h-[64px] items-center gap-3 border-t border-obsidian-borderDefault border-b border-b-[#1c1c1c] bg-obsidian-surface px-3 py-2">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={!collapsed}
          aria-label={collapsed ? `Expand ${albumTitle}` : `Collapse ${albumTitle}`}
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 transition-colors hover:bg-obsidian-elevated hover:text-white focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-amber"
        >
          <ChevronIcon className="h-4 w-4" aria-hidden="true" />
        </button>

        <CoverImage
          src={track.album_cover_url ? sizedArtUrl(track.album_cover_url, 250) : null}
          alt=""
          width={48}
          height={48}
          loading="lazy"
          decoding="async"
          className="h-12 w-12 shrink-0 rounded-[3px] object-cover"
          fallback={
            <div
              className="flex h-12 w-12 shrink-0 items-center justify-center rounded-[3px] bg-obsidian-elevated text-neutral-600"
              aria-hidden="true"
            >
              <Disc3 className="h-5 w-5" />
            </div>
          }
        />

        <div className="min-w-0 flex-1">
          <div className="min-w-0 truncate">
            {track.album_id && track.album_title ? (
              <button
                type="button"
                onClick={() => {
                  if (track.album_id) onOpenAlbum(track.album_id);
                }}
                className="max-w-full truncate text-left text-sm font-bold text-white hover:underline"
                title={`Open album: ${track.album_title}`}
                aria-label={`Open album ${track.album_title}`}
              >
                {track.album_title}
              </button>
            ) : (
              <span className="text-sm font-bold text-white">{albumTitle}</span>
            )}
          </div>

          {metaParts.length > 0 && (
            <div className="mt-0.5 flex min-w-0 items-center gap-1.5 text-xs text-neutral-400">
              {metaParts.map((part, idx) => (
                <React.Fragment key={idx}>
                  {idx > 0 && (
                    <span className="shrink-0 text-neutral-600" aria-hidden="true">
                      ·
                    </span>
                  )}
                  {part}
                </React.Fragment>
              ))}
            </div>
          )}
        </div>
      </div>
    );
  }
);
TrackAlbumHeader.displayName = 'TrackAlbumHeader';
