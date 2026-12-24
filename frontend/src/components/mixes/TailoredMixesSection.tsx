import React, { useEffect, useState } from 'react';
import { Plus } from 'lucide-react';
import { useTailoredMixes } from '@/hooks/useTailoredMixes';
import { useTasteSettings } from '@/hooks/useTasteSettings';
import { useFavoriteArtists } from '@/hooks/useFavoriteArtists';
import { settingsRouteFor } from '@/hooks/useAppRoute';
import type { AppRoute } from '@/hooks/useAppRoute';
import { getScrobbleConfig } from '@/services/scrobbleService';
import { PickArtistsModal } from '@/components/discovery/PickArtistsModal';
import { TasteSetupLine } from '@/components/discovery/TasteSetupLine';
import { TapeDeckButton, ActionBar, CassetteLoader } from '@/components/ui';
import { MixCard } from './MixCard';
import { NewMixForm } from './NewMixForm';

export interface TailoredMixesSectionProps {
  isAdmin: boolean;
  /** Lets the "not enough listening history" prompt open Settings, Scrobbling. Omit to hide that line. */
  onNavigate?: (route: AppRoute) => void;
}

/** The server's stable 409 detail when a non-radio mix has no listening history to draw on. */
const NO_HISTORY_MESSAGE = 'Not enough listening history';

export const TailoredMixesSection: React.FC<TailoredMixesSectionProps> = ({ isAdmin, onNavigate }) => {
  const m = useTailoredMixes(isAdmin);
  const [showNew, setShowNew] = useState<boolean>(false);
  const favorites = useFavoriteArtists();
  const taste = useTasteSettings();
  const suggestedGenres = taste.data?.suggested_genres;
  const [pickerOpen, setPickerOpen] = useState<boolean>(false);
  const [lbConnected, setLbConnected] = useState<boolean | null>(null);
  const needsHistory = Boolean(m.error?.includes(NO_HISTORY_MESSAGE));

  useEffect(() => {
    if (!needsHistory || lbConnected !== null) return;
    let cancelled = false;
    getScrobbleConfig()
      .then((cfg) => {
        if (!cancelled) setLbConnected(cfg.listenbrainz_connected);
      })
      .catch(() => {
        // Unknown state: leave the ListenBrainz line out rather than guess.
        if (!cancelled) setLbConnected(true);
      });
    return () => {
      cancelled = true;
    };
  }, [needsHistory, lbConnected]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-4">
        <ActionBar bay className="p-1.5">
          <TapeDeckButton size="sm" variant="amber" onClick={() => setShowNew(true)} icon={<Plus className="h-3.5 w-3.5" />}>
            New Mix
          </TapeDeckButton>
        </ActionBar>
        {isAdmin && (
          <select
            id="tailored-mixes-user"
            name="tailored-mixes-user"
            aria-label="Select user"
            value={m.selectedUserId ?? ''}
            onChange={(e) => m.setSelectedUserId(e.target.value || undefined)}
            className="bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-2.5 py-1.5 min-h-[36px] sm:min-h-0 text-compact sm:text-sm text-white focus:outline-none focus:border-[#e5a00d]"
          >
            <option value="">My mixes</option>
            {m.users.map((u) => (
              <option key={u.user_id} value={u.user_id}>
                {u.username}
              </option>
            ))}
          </select>
        )}
      </div>

      {needsHistory && (
        <div className="space-y-2">
          <TasteSetupLine
            showPicks={favorites.data !== null && favorites.data.artists.length === 0}
            showListenBrainz={lbConnected === false && Boolean(onNavigate)}
            onPickArtists={() => setPickerOpen(true)}
            onSetupListenBrainz={() => onNavigate?.(settingsRouteFor('requests', 'scrobbling'))}
          />
          <p className="text-xs font-mono text-neutral-400">
            This mix needs some listening history first.{' '}
            <button type="button" onClick={m.clearError} className="underline underline-offset-2 hover:text-white">
              Dismiss
            </button>
          </p>
        </div>
      )}

      <PickArtistsModal
        isOpen={pickerOpen}
        onClose={() => setPickerOpen(false)}
        favorites={favorites}
        mode={favorites.data?.onboarding_done ? 'edit' : 'onboarding'}
      />

      {m.error && !needsHistory && (
        <div
          role="alert"
          className="flex items-center gap-2 bg-[#161616] border border-[#ef4444] rounded-[4px] px-4 py-2.5 text-xs font-mono text-[#ef4444]"
        >
          <span className="flex-1">{m.error}</span>
          <button type="button" onClick={m.clearError} className="min-h-[36px] sm:min-h-0 px-2 uppercase">
            Dismiss
          </button>
        </div>
      )}

      {showNew && <NewMixForm onCreate={m.create} onCancel={() => setShowNew(false)} />}

      {m.isLoading && (
        <div className="py-16">
          <CassetteLoader size="md" />
        </div>
      )}

      {!m.isLoading && m.mixes.length === 0 && (
        <div className="text-center py-16 text-neutral-500 font-mono text-sm">
          No tailored mixes yet. Click &apos;New Mix&apos; to create one.
        </div>
      )}

      {!m.isLoading && m.mixes.length > 0 && (
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
          {m.mixes.map((mix) => (
            <MixCard
              key={mix.id}
              mix={mix}
              suggestedGenres={suggestedGenres}
              result={m.results[mix.id]}
              preview={m.previews[mix.id]}
              isBusy={m.busyIds.has(mix.id)}
              isGenerating={m.generatingIds.has(mix.id)}
              onUpdate={m.update}
              onDelete={m.remove}
              onPreview={m.preview}
              onGenerate={m.generate}
            />
          ))}
        </div>
      )}
    </div>
  );
};
