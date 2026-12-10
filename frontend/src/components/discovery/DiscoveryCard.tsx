import React from 'react';
import { Play, Pause, Plus, Check, Disc, Loader2 } from 'lucide-react';
import type { AudioPreviewTrack, DiscoveryItem } from '@/types/models';
import { MachinedCard, StatusChip, TapeDeckButton } from '@/components/ui';
import type { StatusTone } from '@/components/ui';
import { ArtistNameLink } from './ArtistNameLink';

export interface DiscoveryCardProps {
  item: DiscoveryItem;
  isRequested: boolean;
  isProcessing: boolean;
  isPlayingThis: boolean;
  onOpen: (item: DiscoveryItem) => void;
  onRequest: (e: React.MouseEvent, item: DiscoveryItem) => void;
  onPlay: (track: AudioPreviewTrack) => void;
  onOpenArtist: (discoveryId: string) => void;
  className?: string;
}

interface ReleaseBadgeMeta {
  tone: StatusTone;
  label: string;
}

function formatSpineDate(releaseDate: string | null | undefined): string | null {
  if (!releaseDate) return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(releaseDate);
  const date = match
    ? new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
    : new Date(releaseDate);
  if (Number.isNaN(date.getTime())) return releaseDate;

  const includeYear = date.getFullYear() !== new Date().getFullYear();
  return new Intl.DateTimeFormat(undefined, {
    month: 'short',
    day: 'numeric',
    ...(includeYear ? { year: 'numeric' } : {}),
  })
    .format(date)
    .toUpperCase();
}

function getReleaseStatusMeta(
  releaseStatus: string | null | undefined,
  releaseDate: string | null | undefined
): ReleaseBadgeMeta | null {
  const formattedDate = formatSpineDate(releaseDate);
  switch (releaseStatus) {
    case 'upcoming':
      return {
        tone: 'info',
        label: formattedDate ? `OUT SOON · ${formattedDate}` : 'OUT SOON',
      };
    case 'missing':
      return {
        tone: 'attention',
        label: formattedDate ? `NEW · ${formattedDate}` : 'NEW',
      };
    case 'partial':
      return { tone: 'attention', label: 'PARTLY HERE' };
    default:
      return null;
  }
}

export const DiscoveryCard: React.FC<DiscoveryCardProps> = React.memo(({
  item,
  isRequested,
  isProcessing,
  isPlayingThis,
  onOpen,
  onRequest,
  onPlay,
  onOpenArtist,
  className = '',
}) => {
  const isArtist = item.type === 'artist';
  const isInLibrary = Boolean(item.status === 'in_library' || item.status === 'available');
  const displayTitle = isArtist ? (item.title || item.artist || '') : item.title;
  const releaseBadge = getReleaseStatusMeta(item.release_status, item.release_date);
  const showSpine = !isInLibrary && !isRequested && !isProcessing && Boolean(releaseBadge);

  return (
    <MachinedCard
      interactive
      onClick={() => onOpen(item)}
      className={`group flex flex-col overflow-hidden ${className}`}
    >
      {/* Artwork with optional left release spine, overlay transport controls, and status badges */}
      <div className="relative aspect-square w-full bg-[#1c1c1c] overflow-hidden flex">
        {showSpine && releaseBadge && (
          <StatusChip
            tone={releaseBadge.tone}
            solid
            title={item.release_date ?? undefined}
            className="w-[18px] sm:w-5 h-full shrink-0 rounded-none border-0 border-r border-black/35 px-0 justify-center overflow-hidden"
          >
            <span className="[writing-mode:vertical-rl] rotate-180 uppercase font-mono text-[10px] sm:text-[11px] tracking-wider whitespace-nowrap leading-none">
              {releaseBadge.label}
            </span>
          </StatusChip>
        )}

        <div className="relative flex-1 min-w-0 h-full overflow-hidden">
          {item.cover_url ? (
            <img
              src={item.cover_url}
              alt={displayTitle}
              className="w-full h-full object-cover transition-transform duration-300 group-hover:scale-105"
              loading="lazy"
              decoding="async"
              onError={(e) => {
                (e.currentTarget as HTMLImageElement).src = '/placeholder.svg';
              }}
            />
          ) : (
            <div className="w-full h-full flex items-center justify-center bg-[#151515]">
              <Disc className="h-10 w-10 text-neutral-600" />
            </div>
          )}

          {/* Top-left Status Badges (non-spine statuses) */}
          {isInLibrary ? (
            <span className="absolute top-2 left-2 px-2 py-0.5 rounded-[2px] text-micro font-mono font-bold bg-emerald-500/90 text-black flex items-center gap-1 shadow-md z-10">
              <Check className="h-3 w-3" /> In Library
            </span>
          ) : isRequested ? (
            <span className="absolute top-2 left-2 px-2 py-0.5 rounded-[2px] text-micro font-mono font-bold bg-[#e5a00d]/90 text-black shadow-md z-10">
              Requested
            </span>
          ) : isProcessing ? (
            <span className="absolute top-2 left-2 px-2 py-0.5 rounded-[2px] text-micro font-mono font-bold bg-info-500/90 text-white flex items-center gap-1 shadow-md z-10">
              <span className="w-1.5 h-1.5 rounded-full bg-white animate-ping" /> Processing
            </span>
          ) : null}

          {/* 30s Preview Key Overlay */}
          {!isArtist && item.preview_url && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onPlay({
                  id: item.id,
                  title: item.title,
                  artist: item.artist ?? '',
                  cover_url: item.cover_url ?? undefined,
                  preview_url: item.preview_url!,
                });
              }}
              className="absolute bottom-2 left-2 inline-flex h-9 w-9 items-center justify-center rounded-[3px] bg-black/80 hover:bg-[#e5a00d] text-white hover:text-black border border-[#2a2a2a] shadow-lg transition-colors z-10"
              aria-label="Toggle 30s preview"
            >
              {isPlayingThis ? (
                <Pause className="h-3.5 w-3.5" />
              ) : (
                <Play className="h-3.5 w-3.5 fill-current" />
              )}
            </button>
          )}
        </div>
      </div>

      {/* Info & Action */}
      <div className="p-3 flex flex-col flex-1 justify-between gap-2">
        <div className="min-w-0">
          <h3 className="font-bold text-xs sm:text-sm text-white truncate" title={displayTitle}>
            {displayTitle}
          </h3>
          {!isArtist && item.artist && (
            <p className="flex min-w-0 text-tiny sm:text-xs text-neutral-400">
              <ArtistNameLink name={item.artist} discoveryId={item.artist_discovery_id} onOpen={onOpenArtist} />
            </p>
          )}
        </div>

        {!isArtist && (
          isInLibrary ? (
            <TapeDeckButton
              size="sm"
              variant="default"
              disabled
              className="w-full text-emerald-400 border-emerald-500/30 bg-emerald-950/20"
              icon={<Check className="h-3.5 w-3.5" />}
            >
              In Library
            </TapeDeckButton>
          ) : isRequested ? (
            <TapeDeckButton
              size="sm"
              variant="default"
              disabled
              className="w-full text-[#e5a00d] border-[#e5a00d]/30"
              icon={<Check className="h-3.5 w-3.5" />}
            >
              Requested
            </TapeDeckButton>
          ) : isProcessing ? (
            <TapeDeckButton
              size="sm"
              variant="default"
              disabled
              className="w-full text-info-400 border-info-500/30"
              icon={<Loader2 className="h-3.5 w-3.5 animate-spin" />}
            >
              Processing
            </TapeDeckButton>
          ) : (
            <TapeDeckButton
              size="sm"
              variant="amber"
              onClick={(e) => onRequest(e, item)}
              className="w-full"
              icon={<Plus className="h-3.5 w-3.5" />}
            >
              Request
            </TapeDeckButton>
          )
        )}
      </div>
    </MachinedCard>
  );
});

DiscoveryCard.displayName = 'DiscoveryCard';
