import React, { useId, useState } from 'react';
import { Plus, Save, X, ChevronDown } from 'lucide-react';
import { TapeDeckButton, MachinedCard, TactileSwitch, ActionBar, ListRow, StatusChip, ConfirmDialog } from '@/components/ui';
import type { IndexerItem, MediaManagementSettings } from '@/types/models';
import { useIndexerDraft, seedingDraftToPayload } from '@/hooks/useIndexerDraft';
import { useProwlarrGuideOpen } from '@/hooks/useProwlarrGuideOpen';
import { IndexerSeedingFields } from './IndexerSeedingFields';
import { AdvancedSetting } from './AdvancedSetting';
import { SettingHelp } from './SettingHelp';
import { saveIndexer, deleteIndexer, testIndexer } from '@/services/settingsService';
import { compactInputClass, compactLabelClass } from './formClasses';

export interface IndexersPanelProps {
  indexers: IndexerItem[];
  /** Media management settings, used for the global seed limits shown as placeholders. */
  media?: MediaManagementSettings | null;
  reload: () => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  showAdvanced?: boolean;
  onShowAdvancedChange?: (next: boolean) => void;
}

export const IndexersPanel: React.FC<IndexersPanelProps> = ({
  indexers,
  media,
  reload,
  onToast,
  showAdvanced = false,
  onShowAdvancedChange,
}) => {
  const draft = useIndexerDraft();
  const { editingId, name, url, apiKey, indexerType, seeding, packScan, priority, enabled } = draft;
  const editing = indexers.find((i) => i.id === editingId) ?? null;
  const showSeeding = indexerType === 'torznab';
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [confirmDelete, setConfirmDelete] = useState<IndexerItem | null>(null);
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
              <span className="text-tiny text-neutral-500 hidden sm:inline truncate">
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
            <p className="text-tiny text-neutral-500">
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
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 content-start">
          {indexers.map((idx) => (
            <ListRow
              key={idx.id}
              as="div"
              title={idx.name}
              titleText={idx.name}
              subtitle={<span className="font-mono">{idx.host_url}</span>}
              tone={idx.enabled ? 'default' : 'dim'}
              chips={
                <>
                  <StatusChip tone="neutral">{idx.indexer_type}</StatusChip>
                  <StatusChip tone="neutral">P{idx.priority}</StatusChip>
                  {idx.pack_scan !== 'off' && <StatusChip tone="neutral">Packs</StatusChip>}
                  {!idx.enabled && <StatusChip tone="off">Disabled</StatusChip>}
                </>
              }
              primaryActionKey="edit"
              actions={[
                { key: 'edit', label: 'Edit', onSelect: () => draft.startEdit(idx) },
                { key: 'test', label: 'Test', onSelect: () => void handleTest(idx) },
                { key: 'delete', label: 'Delete', variant: 'danger', onSelect: () => setConfirmDelete(idx) },
              ]}
            />
          ))}
        </div>
      )}

      <ConfirmDialog
        isOpen={confirmDelete !== null}
        title={confirmDelete ? `Delete ${confirmDelete.name}?` : 'Delete?'}
        confirmLabel="Delete"
        onConfirm={() => {
          if (confirmDelete) void handleDelete(confirmDelete.id);
          setConfirmDelete(null);
        }}
        onCancel={() => setConfirmDelete(null)}
      >
        This removes it from TrackSeerr.
      </ConfirmDialog>

      <MachinedCard className="p-3 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#222222] pb-3 mb-4">
          <h4 className="text-xs font-bold uppercase font-mono text-white">
            {editing ? `Edit Indexer (${editing.name})` : 'Add an indexer by hand (Torznab / Newznab)'}
          </h4>
          {onShowAdvancedChange && (
            <TactileSwitch
              checked={showAdvanced}
              onChange={onShowAdvancedChange}
              label="Show advanced"
              name="show_advanced"
            />
          )}
        </div>
        <form onSubmit={handleAdd} className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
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
          <div className="col-span-full">
            <label htmlFor="indexer-url" className={compactLabelClass}>URL</label>
            <input id="indexer-url" name="url"
              type="url"
              required
              value={url}
              onChange={(e) => draft.setUrl(e.target.value)}
              placeholder="https://indexer.example.com/torznab"
              className={compactInputClass}
            />
            <SettingHelp more="Paste the indexer's Torznab or Newznab address, without /api.">
              Only for indexers you don&apos;t manage in Prowlarr.
            </SettingHelp>
          </div>
          <div>
            <label htmlFor="indexer-api-key" className={compactLabelClass}>API Key</label>
            <input id="indexer-api-key" name="api-key" type="password" autoComplete="off" value={apiKey} onChange={(e) => draft.setApiKey(e.target.value)} className={compactInputClass} />
          </div>
          <AdvancedSetting show={showAdvanced} className="col-span-full">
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
            <SettingHelp more="Only breaks ties between otherwise equal releases; a better release from a lower-priority indexer still wins.">
              1 = most preferred.
            </SettingHelp>
          </AdvancedSetting>
          {showSeeding && (
            <>
              <AdvancedSetting show={showAdvanced} className="col-span-full">
                <IndexerSeedingFields
                  value={seeding}
                  onChange={draft.setSeedingField}
                  globalSeedRatio={media?.seed_ratio_limit}
                  globalSeedTimeMinutes={media?.seed_time_limit_minutes}
                />
              </AdvancedSetting>
              <AdvancedSetting show={showAdvanced} className="col-span-full">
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
                <SettingHelp more="Needs qBittorrent. Lets TrackSeerr find and download individual songs buried inside pack and pool torrents.">
                  Read file lists inside pack torrents from this indexer.
                </SettingHelp>
              </AdvancedSetting>
            </>
          )}
          <div className="col-span-full pt-1">
            <TactileSwitch id="indexer-enabled" name="enabled" label="Enabled" checked={enabled} onChange={draft.setEnabled} />
          </div>
          <ActionBar align="end" className="col-span-full pt-2">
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
