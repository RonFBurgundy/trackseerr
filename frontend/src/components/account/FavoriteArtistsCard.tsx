import React, { useState } from 'react';
import { Loader2, Plus, X } from 'lucide-react';
import {
  MachinedCard,
  SegmentedChoice,
  StatusChip,
  TactileSwitch,
  TapeDeckButton,
  type StatusTone,
} from '@/components/ui';
import { PickArtistsModal, type PickStep } from '@/components/discovery/PickArtistsModal';
import { useFavoriteArtists, useFavoriteRatingStatuses } from '@/hooks/useFavoriteArtists';
import { useTasteSettings } from '@/hooks/useTasteSettings';
import type { FavoriteArtistsUpdate, FavoriteRatingStatus } from '@/services/accountService';

export interface FavoriteArtistsCardProps {
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
}

const STAR_OPTIONS = [1, 2, 3, 4, 5].map((n) => ({ id: String(n), label: String(n) }));

interface ChipView {
  tone: StatusTone;
  text: string;
  title?: string;
}

function chipFor(row: FavoriteRatingStatus, serverName: string): ChipView {
  switch (row.status) {
    case 'sent':
      return { tone: 'success', text: 'Sent', title: `Rating set on ${serverName}` };
    case 'not_on_server':
      return { tone: 'off', text: `Not on ${serverName}`, title: row.detail || undefined };
    case 'no_account':
      return {
        tone: 'attention',
        text: `Link your ${serverName} account`,
        title: row.detail || 'Add your sign-in under Server logins on this page',
      };
    case 'failed':
      return { tone: 'error', text: 'Failed', title: row.detail || undefined };
    default:
      return { tone: 'neutral', text: row.status, title: row.detail || undefined };
  }
}

export const FavoriteArtistsCard: React.FC<FavoriteArtistsCardProps> = ({ onToast }) => {
  const favorites = useFavoriteArtists();
  const { data, isLoading, isSaving, error, save } = favorites;
  const [modalOpen, setModalOpen] = useState<boolean>(false);
  const [modalStep, setModalStep] = useState<PickStep>('artists');
  const taste = useTasteSettings();
  const openModal = (step: PickStep): void => {
    setModalStep(step);
    setModalOpen(true);
  };

  const servers = data?.rating_servers ?? [];
  const showStars = servers.some((s) => s.stars);
  const sharing = data?.share_ratings ?? false;
  const artists = data?.artists ?? [];
  const statuses = useFavoriteRatingStatuses(sharing, data);
  const serverNameById = new Map(servers.map((s) => [s.server_id, s.name]));
  const statusesByArtist = new Map<string, FavoriteRatingStatus[]>();
  for (const row of statuses) {
    const key = row.artist_name.toLowerCase();
    statusesByArtist.set(key, [...(statusesByArtist.get(key) ?? []), row]);
  }

  const apply = async (next: FavoriteArtistsUpdate['artists'], share: boolean | null): Promise<void> => {
    if (next.length === 0) {
      onToast?.('Keep at least one artist, or add others first', 'error');
      return;
    }
    const ok = await save(next, share);
    if (!ok) onToast?.('Could not save your picks', 'error');
  };

  return (
    <MachinedCard className="p-3 sm:p-6 space-y-4">
      <div>
        <h3 className="text-sm font-bold uppercase tracking-wider">Favourite artists</h3>
        <p className="text-tiny text-neutral-400 mt-1">
          These shape your For Me page and your mixes.
        </p>
      </div>

      {isLoading && !data ? (
        <div className="flex items-center gap-2 text-xs font-mono text-[var(--text-muted)]">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          Loading
        </div>
      ) : (
        <>
          {error && !data && <p className="text-xs font-mono text-[var(--status-error)]">{error}</p>}
          {artists.length === 0 ? (
            <p className="text-xs text-neutral-400">You have not picked any artists yet.</p>
          ) : (
            <ul className="space-y-2">
              {artists.map((artist, index) => {
                const rows = statusesByArtist.get(artist.name.toLowerCase()) ?? [];
                return (
                  <li
                    key={artist.deezer_id || artist.name}
                    className="flex flex-wrap items-center gap-2 rounded-[3px] border border-[#222222] bg-[#0d0d0d] px-2 py-1.5"
                  >
                    <span className="min-w-0 flex-1 truncate text-compact font-semibold text-white" title={artist.name}>
                      {artist.name}
                    </span>
                    {sharing && rows.map((row) => {
                      const serverName = serverNameById.get(row.server_id) ?? 'server';
                      const chip = chipFor(row, serverName);
                      return (
                        <StatusChip key={row.server_id} tone={chip.tone} title={chip.title}>
                          {chip.text}
                        </StatusChip>
                      );
                    })}
                    {showStars && (
                      <SegmentedChoice
                        options={STAR_OPTIONS}
                        value={String(artist.rating)}
                        disabled={isSaving}
                        ariaLabel={`Stars for ${artist.name}`}
                        name={`stars-${index}`}
                        onChange={(id) =>
                          void apply(
                            artists.map((a) => (a === artist ? { ...a, rating: Number(id) } : a)),
                            null
                          )
                        }
                      />
                    )}
                    <TapeDeckButton
                      type="button"
                      size="sm"
                      disabled={isSaving}
                      aria-label={`Remove ${artist.name}`}
                      icon={<X className="h-3.5 w-3.5" />}
                      onClick={() => void apply(artists.filter((a) => a !== artist), null)}
                    />
                  </li>
                );
              })}
            </ul>
          )}

          <TapeDeckButton
            type="button"
            size="sm"
            onClick={() => openModal('artists')}
            icon={<Plus className="h-3.5 w-3.5" />}
          >
            Add artists
          </TapeDeckButton>

          <div className="flex flex-wrap items-center gap-3">
            <span className="text-xs text-neutral-300">
              Genres: {taste.data?.liked_genres.length ?? 0} liked · {taste.data?.hidden_genres.length ?? 0} hidden
            </span>
            <TapeDeckButton type="button" size="sm" onClick={() => openModal('genres')}>
              Edit genres
            </TapeDeckButton>
          </div>

          {servers.length > 0 && (
            <div className="space-y-1">
              <TactileSwitch
                id="account-share-favorite-ratings"
                name="share_ratings"
                label={`Also tell ${servers.map((s) => s.name).join(', ')} you like these`}
                checked={sharing}
                disabled={isSaving || artists.length === 0}
                onChange={(next) => void apply(artists, next)}
              />
              <p className="text-tiny text-neutral-400 max-w-prose">
                Sets a rating on your own account there so its own mixes lean your way. Nothing else is changed.
                {showStars ? '' : ' It marks them as favourites.'}
              </p>
            </div>
          )}
        </>
      )}

      <PickArtistsModal
        isOpen={modalOpen}
        onClose={() => setModalOpen(false)}
        favorites={favorites}
        mode="edit"
        onToast={onToast}
        initialStep={modalStep}
        onGenresSaved={() => void taste.reload()}
      />
    </MachinedCard>
  );
};
