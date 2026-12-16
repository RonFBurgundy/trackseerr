import React, { useState } from 'react';
import { Trash2, Plus, Save, X } from 'lucide-react';
import { TapeDeckButton, MachinedCard, TactileSwitch, ActionBar, ListRow, StatusChip, ConfirmDialog } from '@/components/ui';
import type { DownloadClientItem } from '@/types/models';
import { saveClientSettings, deleteClientSettings, testClientConnection } from '@/services/settingsService';
import { ApiError } from '@/services/apiClient';
import { useClientDraft, toDriverType, type SlskdNumericKey } from '@/hooks/useClientDraft';
import { AdvancedSetting } from './AdvancedSetting';
import { SettingHelp } from './SettingHelp';
import { compactInputClass, compactLabelClass } from './formClasses';

export interface ClientsPanelProps {
  clients: DownloadClientItem[];
  reload: () => Promise<void>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  showAdvanced?: boolean;
  onShowAdvancedChange?: (next: boolean) => void;
}

interface TestStatus {
  ok: boolean;
  message: string;
}

function errorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

const SLSKD_NUMERIC_FIELDS: ReadonlyArray<{ key: SlskdNumericKey; label: string; hint: string }> = [
  { key: 'max_peer_queue', label: 'Max peer queue', hint: 'Skip peers with a longer queue; 0 = off. Default 50.' },
  { key: 'min_upload_speed_kbps', label: 'Min upload speed (KB/s)', hint: 'Skip slower peers. Default 0.' },
  { key: 'search_timeout', label: 'Search timeout (s)', hint: 'How long a search collects results. Default 12.' },
  { key: 'min_search_interval', label: 'Min search interval (s)', hint: 'Pause between searches. Default 5.' },
  { key: 'queue_timeout_minutes', label: 'Queue timeout (min)', hint: 'Give up on a download still queued remotely. Default 15.' },
  { key: 'stall_minutes', label: 'Stall time (min)', hint: 'Flag a download with no progress. Default 15.' },
  { key: 'missing_minutes', label: 'Missing time (min)', hint: 'Give up when slskd no longer lists it. Default 10.' },
];

export const ClientsPanel: React.FC<ClientsPanelProps> = ({
  clients,
  reload,
  onToast,
  showAdvanced = false,
  onShowAdvancedChange,
}) => {
  const draft = useClientDraft();
  const { type } = draft;
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isTesting, setIsTesting] = useState<boolean>(false);
  // The serialized payload that last passed a form Test; any field change makes it stale.
  const [testedKey, setTestedKey] = useState<string | null>(null);
  const [status, setStatus] = useState<TestStatus | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<DownloadClientItem | null>(null);

  const payload = draft.toPayload();
  const payloadKey = JSON.stringify(payload);
  // A disabled client may be saved untested (the backend skips the test when disabled).
  const testPassed = !draft.enabled || (testedKey !== null && testedKey === payloadKey);
  const editing = draft.editingId ? clients.find((c) => c.id === draft.editingId) : undefined;

  const resetForm = () => {
    draft.reset();
    setTestedKey(null);
    setStatus(null);
  };

  const handleStartEdit = (client: DownloadClientItem) => {
    draft.startEdit(client);
    setTestedKey(null);
    setStatus(null);
  };

  const handleFormTest = async () => {
    setIsTesting(true);
    const key = payloadKey;
    try {
      const res = await testClientConnection(payload);
      const message = res.success ? 'Connection verified' : `Connection failed: ${res.message}`;
      setStatus({ ok: res.success, message });
      setTestedKey(res.success ? key : null);
      onToast(res.success ? 'Connection verified!' : message, res.success ? 'ok' : 'error');
    } catch (err) {
      const message = errorMessage(err, 'Connection test error');
      setStatus({ ok: false, message });
      setTestedKey(null);
      onToast(message, 'error');
    } finally {
      setIsTesting(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!draft.name.trim() || !testPassed) return;
    setIsSaving(true);
    const wasEditing = draft.editingId !== null;
    try {
      await saveClientSettings(payload);
      resetForm();
      await reload();
      onToast(wasEditing ? 'Download client saved' : 'Download client added');
    } catch (err) {
      onToast(errorMessage(err, wasEditing ? 'Failed to save client' : 'Failed to add client'), 'error');
    } finally {
      setIsSaving(false);
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await deleteClientSettings(id);
      if (draft.editingId === id) resetForm();
      await reload();
      onToast('Client deleted');
    } catch {
      onToast('Failed to delete client', 'error');
    }
  };

  const handleCardTest = async (client: DownloadClientItem) => {
    try {
      const res = await testClientConnection({ ...client, id: client.id });
      onToast(res.success ? 'Connection verified!' : `Connection failed: ${res.message}`, res.success ? 'ok' : 'error');
    } catch (err) {
      onToast(errorMessage(err, 'Connection test error'), 'error');
    }
  };

  return (
    <div className="space-y-6">
      {clients.length === 0 ? (
        <p className="text-xs font-mono text-neutral-500 py-4">No download clients configured yet.</p>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 content-start">
          {clients.map((c) => (
            <ListRow
              key={c.id}
              as="div"
              title={c.name}
              titleText={c.name}
              subtitle={<span className="font-mono">{c.host_url}</span>}
              tone={c.enabled ? 'default' : 'dim'}
              chips={
                <>
                  <StatusChip tone="neutral">{c.driver_type}</StatusChip>
                  <StatusChip tone="neutral">P{c.priority}</StatusChip>
                  {!c.enabled && <StatusChip tone="off">Disabled</StatusChip>}
                </>
              }
              primaryActionKey="edit"
              actions={[
                { key: 'edit', label: 'Edit', onSelect: () => handleStartEdit(c) },
                { key: 'test', label: 'Test', onSelect: () => void handleCardTest(c) },
                { key: 'delete', label: 'Delete', variant: 'danger', onSelect: () => setConfirmDelete(c) },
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
            {draft.editingId ? `Edit Download Client (${editing?.name ?? draft.name})` : 'Add Download Client'}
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
        <form onSubmit={handleSave} className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          <div>
            <label htmlFor="client-name" className={compactLabelClass}>Name</label>
            <input
              id="client-name"
              name="name"
              type="text"
              required
              value={draft.name}
              onChange={(e) => draft.setName(e.target.value)}
              placeholder="e.g. Local BitTorrent"
              className={compactInputClass}
            />
          </div>
          <div>
            <label htmlFor="client-type" className={compactLabelClass}>Type</label>
            <select
              id="client-type"
              name="type"
              value={type}
              disabled={draft.editingId !== null}
              onChange={(e) => draft.setType(toDriverType(e.target.value))}
              className={compactInputClass}
            >
              <option value="slskd">slskd</option>
              <option value="sabnzbd">SABnzbd</option>
              <option value="qbittorrent">qBittorrent</option>
              <option value="transmission">Transmission</option>
              <option value="deluge">Deluge</option>
              <option value="rtorrent">rTorrent / ruTorrent</option>
              <option value="nzbget">NZBGet</option>
            </select>
          </div>

          <div className="col-span-full">
            <label htmlFor="client-host" className={compactLabelClass}>Host URL</label>
            <input
              id="client-host"
              name="host_url"
              type="url"
              required
              value={draft.hostUrl}
              onChange={(e) => draft.setHostUrl(e.target.value)}
              placeholder="http://localhost:8080"
              className={compactInputClass}
            />
          </div>

          {(type === 'transmission' || type === 'rtorrent') && (
            <AdvancedSetting show={showAdvanced} className="col-span-full">
              <label htmlFor="client-rpc-path" className={compactLabelClass}>RPC Path</label>
              <input
                id="client-rpc-path"
                name="rpc_path"
                type="text"
                value={draft.rpcPath}
                onChange={(e) => draft.setRpcPath(e.target.value)}
                placeholder={type === 'rtorrent' ? '/RPC2' : '/transmission/rpc'}
                className={compactInputClass}
              />
            </AdvancedSetting>
          )}

          {(type === 'sabnzbd' || type === 'slskd') && (
            <div>
              <label htmlFor="client-api-key" className={compactLabelClass}>
                API Key {type === 'slskd' && <span className="text-[#e5a00d]">*</span>}
              </label>
              <input
                id="client-api-key"
                name="api_key"
                type="password"
                required={type === 'slskd'}
                value={draft.apiKey}
                onChange={(e) => draft.setApiKey(e.target.value)}
                placeholder={type === 'slskd' ? 'slskd API key' : 'SABnzbd API key'}
                autoComplete="new-password"
                className={compactInputClass}
              />
              {type === 'slskd' && (
                <p className="text-micro font-mono text-neutral-500 mt-1">
                  slskd → Options → web.authentication.api_keys (role readwrite)
                </p>
              )}
            </div>
          )}

          {type === 'slskd' && (
            <AdvancedSetting show={showAdvanced} className="col-span-full">
              <fieldset className="space-y-2 border border-[#2a2a2a] rounded-[4px] p-2.5">
                <legend className="px-1 text-micro font-mono uppercase tracking-wider text-neutral-400">Soulseek tuning</legend>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  {SLSKD_NUMERIC_FIELDS.map((f) => (
                    <div key={f.key}>
                      <label htmlFor={`client-slskd-${f.key}`} className={compactLabelClass}>{f.label}</label>
                      <input
                        id={`client-slskd-${f.key}`}
                        name={f.key}
                        type="number"
                        min={0}
                        step={1}
                        inputMode="numeric"
                        value={draft.slskd[f.key]}
                        onChange={(e) => draft.setSlskdField(f.key, e.target.value)}
                        className={compactInputClass}
                      />
                      <SettingHelp>{f.hint}</SettingHelp>
                    </div>
                  ))}
                </div>
                <div>
                  <label htmlFor="client-slskd-ignored-users" className={compactLabelClass}>Ignored users</label>
                  <input
                    id="client-slskd-ignored-users"
                    name="ignored_users"
                    type="text"
                    value={draft.slskd.ignored_users}
                    onChange={(e) => draft.setSlskdField('ignored_users', e.target.value)}
                    placeholder="user1, user2"
                    autoComplete="off"
                    className={compactInputClass}
                  />
                  <SettingHelp>Comma-separated Soulseek usernames never downloaded from. Default none.</SettingHelp>
                </div>
                <div>
                  <TactileSwitch
                    id="client-slskd-rescan-shares"
                    name="rescan_shares_after_changes"
                    label="Rescan my shares after library changes"
                    checked={draft.rescanShares}
                    onChange={draft.setRescanShares}
                  />
                  <SettingHelp>Keeps what other Soulseek users see in step with your library. Waits until imports settle and runs at most every 30 minutes.</SettingHelp>
                </div>
              </fieldset>
            </AdvancedSetting>
          )}

          {(type === 'qbittorrent' || type === 'transmission' || type === 'rtorrent' || type === 'nzbget') && (
            <div>
              <label htmlFor="client-username" className={compactLabelClass}>
                Username {type === 'nzbget' && <span className="text-[#e5a00d]">*</span>}
              </label>
              <input
                id="client-username"
                name="username"
                type="text"
                required={type === 'nzbget'}
                value={draft.username}
                onChange={(e) => draft.setUsername(e.target.value)}
                placeholder="Username"
                autoComplete="username"
                className={compactInputClass}
              />
            </div>
          )}

          {(type === 'qbittorrent' ||
            type === 'transmission' ||
            type === 'rtorrent' ||
            type === 'deluge' ||
            type === 'nzbget') && (
            <div>
              <label htmlFor="client-password" className={compactLabelClass}>
                Password {(type === 'deluge' || type === 'nzbget') && <span className="text-[#e5a00d]">*</span>}
              </label>
              <input
                id="client-password"
                name="password"
                type="password"
                required={type === 'deluge' || type === 'nzbget'}
                value={draft.password}
                onChange={(e) => draft.setPassword(e.target.value)}
                placeholder="Password"
                autoComplete="current-password"
                className={compactInputClass}
              />
            </div>
          )}

          {(type === 'sabnzbd' ||
            type === 'qbittorrent' ||
            type === 'transmission' ||
            type === 'rtorrent' ||
            type === 'deluge' ||
            type === 'nzbget') && (
            <div>
              <label htmlFor="client-category" className={compactLabelClass}>
                {type === 'deluge' || type === 'rtorrent' ? 'Label' : type === 'transmission' ? 'Category / Label' : 'Category'}
              </label>
              <input
                id="client-category"
                name="category"
                type="text"
                value={draft.category}
                onChange={(e) => draft.setCategory(e.target.value)}
                placeholder="e.g. trackseerr"
                className={compactInputClass}
              />
            </div>
          )}

          <AdvancedSetting show={showAdvanced} className="col-span-full">
            <fieldset className="space-y-2 border border-[#2a2a2a] rounded-[4px] p-2.5">
              <legend className="px-1 text-micro font-mono uppercase tracking-wider text-neutral-400">Remote path mappings</legend>
              <SettingHelp more="The client's path is replaced with TrackSeerr's path when importing.">
                Only needed when the download client sees a different folder than TrackSeerr (e.g. a seedbox or another container).
              </SettingHelp>
              {draft.pathMappings.map((m, i) => (
                <div key={i} className="grid grid-cols-1 sm:grid-cols-[1fr_1fr_auto] gap-2 items-end">
                  <div>
                    <label htmlFor={`client-map-remote-${i}`} className={compactLabelClass}>Client path</label>
                    <input
                      id={`client-map-remote-${i}`}
                      name="remote_path"
                      type="text"
                      value={m.remote_path}
                      onChange={(e) => draft.updatePathMapping(i, 'remote_path', e.target.value)}
                      placeholder="/home/user/downloads"
                      autoComplete="off"
                      className={`${compactInputClass} font-mono`}
                    />
                  </div>
                  <div>
                    <label htmlFor={`client-map-local-${i}`} className={compactLabelClass}>TrackSeerr path</label>
                    <input
                      id={`client-map-local-${i}`}
                      name="local_path"
                      type="text"
                      value={m.local_path}
                      onChange={(e) => draft.updatePathMapping(i, 'local_path', e.target.value)}
                      placeholder="/mnt/seedbox"
                      autoComplete="off"
                      className={`${compactInputClass} font-mono`}
                    />
                  </div>
                  <TapeDeckButton
                    type="button"
                    size="sm"
                    aria-label="Remove path mapping"
                    title="Remove path mapping"
                    onClick={() => draft.removePathMapping(i)}
                    icon={<Trash2 className="h-4 w-4" />}
                  />
                </div>
              ))}
              <TapeDeckButton type="button" size="sm" onClick={draft.addPathMapping} icon={<Plus className="h-4 w-4" />}>
                Add mapping
              </TapeDeckButton>
            </fieldset>
          </AdvancedSetting>

          <AdvancedSetting show={showAdvanced} className="col-span-full">
            <label htmlFor="client-priority" className={compactLabelClass}>Priority</label>
            <input
              id="client-priority"
              name="priority"
              type="number"
              min={1}
              max={50}
              step={1}
              required
              value={draft.priority}
              onChange={(e) => draft.setPriority(Number(e.target.value))}
              className={compactInputClass}
            />
            <SettingHelp more="Grabs go to the highest-priority enabled client for their protocol; equal priorities take turns, and if one fails the next is tried.">
              1 = most preferred.
            </SettingHelp>
          </AdvancedSetting>
          <div className="col-span-full pt-1">
            <TactileSwitch id="client-enabled" name="enabled" label="Enabled" checked={draft.enabled} onChange={draft.setEnabled} />
          </div>

          <ActionBar align="end" className="col-span-full pt-2">
            {draft.editingId && (
              <TapeDeckButton type="button" size="sm" onClick={resetForm} icon={<X className="h-3.5 w-3.5" />}>
                Cancel
              </TapeDeckButton>
            )}
            <TapeDeckButton type="button" size="sm" disabled={isTesting || isSaving} onClick={() => void handleFormTest()}>
              {isTesting ? 'Testing...' : 'Test'}
            </TapeDeckButton>
            <TapeDeckButton
              type="submit"
              size="sm"
              variant="amber"
              disabled={isSaving || !testPassed}
              icon={draft.editingId ? <Save className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
            >
              {draft.editingId ? 'Save' : 'Add Client'}
            </TapeDeckButton>
          </ActionBar>
          {status && (!status.ok || testPassed) && (
            <p
              role="status"
              className={`col-span-full text-xs font-mono ${status.ok ? 'text-[#22c55e]' : 'text-[#ef4444]'}`}
            >
              {status.message}
            </p>
          )}
        </form>
      </MachinedCard>
    </div>
  );
};
