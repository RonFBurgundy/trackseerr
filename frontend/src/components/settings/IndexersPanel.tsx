import React, { useId, useState } from 'react';
import { Trash2, Plus, Save, X, ChevronDown } from 'lucide-react';
import { TapeDeckButton, MachinedCard, TactileSwitch, ConfirmDangerButton, ActionBar } from '@/components/ui';
import type { IndexerItem, MediaManagementSettings } from '@/types/models';
import { useIndexerDraft, seedingDraftToPayload } from '@/hooks/useIndexerDraft';
import { useProwlarrGuideOpen } from '@/hooks/useProwlarrGuideOpen';
import { IndexerSeedingFields } from './IndexerSeedingFields';
import { saveIndexer, deleteIndexer, testIndexer } from '@/services/settingsService';
import { compactInputClass, compactLabelClass } from './formClasses';

export interface IndexersPanelProps {
  indexers: IndexerItem[];
  /** Media management settings, used for the global seed limits shown as placeholders. */
  media?: MediaManagementSettings | null;
  reload: () => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

export const IndexersPanel: React.FC<IndexersPanelProps> = ({ indexers, media, reload, onToast }) => {
  const draft = useIndexerDraft();
  const { editingId, name, url, apiKey, indexerType, seeding, packScan, priority, enabled } = draft;
  const editing = indexers.find((i) => i.id === editingId) ?? null;
  const showSeeding = indexerType === 'torznab';
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [guideOpen, setGuideOpen] = useProwlarrGuideOpen(indexers.length === 0);
  const guideId = useId();

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !url.trim()) return;
    const seedPayload = showSeeding ? seedingDraftToPayload(seeding) : {};
    if (seedPayload === null) {
      onToast('Seeding values must be non-negative numbers (whole numbers for minutes and seeders)', 'error');
      return;
    }
    setIsSaving(true);
    try {
      await saveIndexer({
        ...(editing ? { id: editing.id } : {}),
        name: name.trim(),
        host_url: url.trim(),
        api_key: apiKey.trim(),
        indexer_type: indexerType,
        categories: editing ? editing.categories : undefined,
        enabled,
        priority,
        ...(showSeeding ? { pack_scan: packScan } : {}),
        ...seedPayload,
      });
      const wasEditing = editing !== null;
      draft.reset();
      await reload();
      onToast(wasEditing ? 'Indexer updated' : 'Indexer registered');
    } catch {
      onToast('Failed to save indexer', 'error');
    } finally {
      setIsSaving(false);
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await deleteIndexer(id);
      await reload();
      onToast('Indexer removed');
    } catch {
      onToast('Failed to delete indexer', 'error');
    }
  };

  const handleTest = async (indexer: IndexerItem) => {
    try {
      const res = await testIndexer({
        id: indexer.id,
        indexer_type: indexer.indexer_type,
        host_url: indexer.host_url,
        api_key: indexer.api_key,
        categories: indexer.categories,
      });
      onToast(res.success ? 'Indexer responded OK' : `Indexer error: ${res.message}`, res.success ? 'ok' : 'error');
    } catch {
      onToast('Test indexer failed', 'error');
    }
  };

  return (
    <div className="space-y-6">
      <MachinedCard className="w-full p-3 sm:p-4">
        <button
          type="button"
          aria-expanded={guideOpen}
          aria-controls={guideId}
          onClick={() => setGuideOpen(!guideOpen)}
          className="w-full flex items-center justify-between gap-3 text-left"
        >
          <span className="flex items-center gap-3 min-w-0">
            <h4 className="text-xs font-bold uppercase font-mono text-white">Sync from Prowlarr (recommended)</h4>
            {!guideOpen && (
              <span className="text-[11px] text-neutral-500 hidden sm:inline truncate">
                Set up in Prowlarr → Settings → Apps → Lidarr
              </span>
            )}
          </span>
          <ChevronDown
            className={`h-4 w-4 shrink-0 text-neutral-400 transition-transform ${guideOpen ? 'rotate-180' : ''}`}
          />
        </button>
        {guideOpen && (
          <div id={guideId} className="mt-3 space-y-2 text-xs text-neutral-300">
            <p>Prowlarr sends its music indexers to TrackSeerr for you. You set this up in Prowlarr, not here.</p>
            <ol className="list-decimal pl-5 space-y-1 sm:columns-2 sm:gap-6">
              <li className="break-inside-avoid">
                In Prowlarr, open <strong>Settings → Apps</strong> and click <strong>+</strong>.
              </li>
              <li className="break-inside-avoid">
                Choose <strong>Lidarr</strong> (TrackSeerr speaks the Lidarr language).
              </li>
              <li className="break-inside-avoid">
                <strong>Prowlarr Server</strong>: the address TrackSeerr uses to reach Prowlarr, e.g.{' '}
                <code className="font-mono text-[#e5a00d]">http://prowlarr:9696</code>.
              </li>
              <li className="break-inside-avoid">
                <strong>Lidarr Server</strong>: your TrackSeerr core address, e.g.{' '}
                <code className="font-mono text-[#e5a00d]">http://trackseerr:5250</code> (two-container setup:{' '}
                <code className="font-mono text-[#e5a00d]">http://trackseerr-core:5251</code>; the public Requests
                container won&apos;t work).
              </li>
              <li className="break-inside-avoid">
                <strong>API Key</strong>: your TrackSeerr API key from <strong>Settings → General → Security</strong>.
              </li>
              <li className="break-inside-avoid">
                Leave <strong>Sync Level</strong> on <strong>Full Sync</strong>, click <strong>Test</strong>,{' '}
                <strong>Save</strong>, then <strong>Sync App Indexers</strong>.
              </li>
            </ol>
            <p className="text-[11px] text-neutral-500">
              Synced indexers appear in the list below and stay up to date. Prowlarr only sends indexers with music
              categories.
            </p>
          </div>
        )}
      </MachinedCard>

      {indexers.length === 0 ? (
        <p className="text-xs font-mono text-neutral-500 py-4">
          No indexers yet. Sync them from Prowlarr (above) or add one by hand (below).
        </p>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 content-start">
          {indexers.map((idx) => (
            <MachinedCard key={idx.id} className={`p-3 sm:p-4 flex items-center justify-between gap-3 ${idx.enabled ? '' : 'opacity-60'}`}>
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="font-bold text-sm text-white">{idx.name}</span>
                  <span className="px-1.5 py-0.5 rounded-[2px] bg-[#1a1a1a] text-[10px] font-mono uppercase text-[#e5a00d]">
                    {idx.indexer_type}
                  </span>
                  <span className="px-1.5 py-0.5 rounded-[2px] bg-[#1a1a1a] text-[10px] font-mono uppercase text-neutral-300">
                    P{idx.priority}
                  </span>
                  {idx.pack_scan !== 'off' && (
                    <span className="px-1.5 py-0.5 rounded-[2px] bg-[#1a1a1a] text-[10px] font-mono uppercase text-[#e5a00d]">
                      Packs
                    </span>
                  )}
                  {!idx.enabled && (
                    <span className="px-1.5 py-0.5 rounded-[2px] bg-[#1a1a1a] text-[10px] font-mono uppercase text-neutral-500">
                      Disabled
                    </span>
                  )}
                </div>
                <p className="text-xs text-neutral-400 font-mono mt-1 truncate max-w-xs">{idx.host_url}</p>
              </div>
              <div className="flex items-center gap-2">
                <TapeDeckButton size="sm" onClick={() => draft.startEdit(idx)}>
                  Edit
                </TapeDeckButton>
                <TapeDeckButton size="sm" onClick={() => void handleTest(idx)}>
                  Test
                </TapeDeckButton>
                <ConfirmDangerButton
                  onConfirm={() => void handleDelete(idx.id)}
                  icon={<Trash2 className="h-3 w-3" />}
                  ariaLabel="Delete indexer"
                  confirmLabel="Confirm Delete"
                />
              </div>
            </MachinedCard>
          ))}
        </div>
      )}

      <MachinedCard className="p-3 sm:p-5 max-w-xl">
        <h4 className="text-xs font-bold uppercase font-mono text-white mb-4">{editing ? `Edit Indexer (${editing.name})` : 'Add an indexer by hand (Torznab / Newznab)'}</h4>
        <form onSubmit={handleAdd} className="space-y-4">
          <div>
            <label htmlFor="indexer-name" className={compactLabelClass}>Name</label>
            <input id="indexer-name" name="name"
              type="text"
              required
              value={name}
              onChange={(e) => draft.setName(e.target.value)}
              placeholder="e.g. Redacted Torznab"
              className={compactInputClass}
            />
          </div>
          <div>
            <label htmlFor="indexer-url" className={compactLabelClass}>URL</label>
            <input id="indexer-url" name="url"
              type="url"
              required
              value={url}
              onChange={(e) => draft.setUrl(e.target.value)}
              placeholder="https://indexer.example.com/torznab"
              className={compactInputClass}
            />
            <p className="text-[10px] font-mono text-neutral-500 mt-1">
              Only for indexers you don&apos;t manage in Prowlarr. Paste the indexer&apos;s Torznab or Newznab address, without /api.
            </p>
          </div>
          <div>
            <label htmlFor="indexer-api-key" className={compactLabelClass}>API Key</label>
            <input id="indexer-api-key" name="api-key" type="password" autoComplete="off" value={apiKey} onChange={(e) => draft.setApiKey(e.target.value)} className={compactInputClass} />
          </div>
          <div>
            <label htmlFor="indexer-priority" className={compactLabelClass}>Priority</label>
            <input
              id="indexer-priority"
              name="priority"
              type="number"
              min={1}
              max={50}
              step={1}
              required
              value={priority}
              onChange={(e) => draft.setPriority(Number(e.target.value))}
              className={compactInputClass}
            />
            <p className="text-[10px] font-mono text-neutral-500 mt-1">
              1 = most preferred. Only breaks ties between otherwise equal releases; a better release from a
              lower-priority indexer still wins.
            </p>
          </div>
          <TactileSwitch id="indexer-enabled" name="enabled" label="Enabled" checked={enabled} onChange={draft.setEnabled} />
          {showSeeding && (
            <>
              <IndexerSeedingFields
                value={seeding}
                onChange={draft.setSeedingField}
                globalSeedRatio={media?.seed_ratio_limit}
                globalSeedTimeMinutes={media?.seed_time_limit_minutes}
              />
              <div>
                <label htmlFor="indexer-pack-scan" className={compactLabelClass}>Index packs</label>
                <select
                  id="indexer-pack-scan"
                  name="pack-scan"
                  value={packScan}
                  onChange={(e) => draft.setPackScan(e.target.value as IndexerItem['pack_scan'])}
                  className={compactInputClass}
                >
                  <option value="off">Off</option>
                  <option value="auto">Packs only (recommended)</option>
                  <option value="all">Every torrent</option>
                </select>
                <p className="text-[10px] font-mono text-neutral-500 mt-1">
                  TrackSeerr reads the file list inside pack and pool torrents from this indexer, so songs buried in them can be found and downloaded on their own. Needs qBittorrent.
                </p>
              </div>
            </>
          )}
          <ActionBar align="end" className="pt-2">
            {editing && (
              <TapeDeckButton type="button" size="sm" onClick={draft.reset} icon={<X className="h-3.5 w-3.5" />}>
                Cancel
              </TapeDeckButton>
            )}
            <TapeDeckButton
              type="submit"
              size="sm"
              variant="amber"
              disabled={isSaving}
              icon={editing ? <Save className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
            >
              Save Indexer
            </TapeDeckButton>
          </ActionBar>
        </form>
      </MachinedCard>
    </div>
  );
};
