import React, { useId, useState } from 'react';
import { Loader2, RefreshCw, Save } from 'lucide-react';
import { TapeDeckButton, MachinedCard, TactileSwitch, ActionBar, FormField, MonitorOptionSelect } from '@/components/ui';
import type { MediaManagementSettings, SeedCompleteAction } from '@/types/models';
import { useDownloadClientRoots } from '@/hooks/useDownloadClientRoots';
import { updateMediaManagementSettings } from '@/services/settingsService';
import { NamingFormatsEditor } from '@/components/naming/NamingFormatsEditor';
import { ApiError } from '@/services/apiClient';
import { RecycleBinSection } from './RecycleBinSection';
import { TagOptionsSection } from './TagOptionsSection';
import { AdvancedSetting } from './AdvancedSetting';
import { SettingHelp } from './SettingHelp';
import { inputClass, labelClass } from './formClasses';

export interface MediaFoldersPanelProps {
  settings: MediaManagementSettings | null;
  onChange: React.Dispatch<React.SetStateAction<MediaManagementSettings | null>>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  showAdvanced: boolean;
  onShowAdvancedChange?: (next: boolean) => void;
}

/** Root Folders & Naming (formerly the "Media" tab). */
export const MediaFoldersPanel: React.FC<MediaFoldersPanelProps> = ({
  settings,
  onChange,
  onToast,
  showAdvanced,
  onShowAdvancedChange,
}) => {
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const rootId = useId();
  const stagingId = useId();
  const inboxId = useId();
  const importModeId = useId();
  const hardlinkTagsId = useId();
  const seedActionId = useId();
  const scanMonitorId = useId();
  const addMonitorId = useId();
  const roots = useDownloadClientRoots();
  const [saveWarnings, setSaveWarnings] = useState<string[]>([]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!settings) return;
    setIsSaving(true);
    try {
      // library_mode is owned by /api/settings/library-manager; the media PUT ignores (and logs) it.
      const {
        library_mode: _libraryMode,
        acoustid_api_key: _serverKey,
        acoustid_user_key: _serverUserKey,
        mb_mirror_url: _mbMirrorUrl,
        import_fingerprint: _importFingerprint,
        effective_recycle_bin_path: _effRecycle,
        effective_quarantine_folder_path: _effQuarantine,
        warnings: _warnings,
        ...rest
      } = settings;
      const updated = await updateMediaManagementSettings(rest);
      onChange(updated);
      setSaveWarnings(updated.warnings ?? []);
      onToast('Media management settings saved');
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Failed to save media management settings', 'error');
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <MachinedCard className="p-3 sm:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#222222] pb-3">
        <div>
          <h4 className="text-sm font-bold uppercase font-mono text-white">Root Folders &amp; Naming</h4>
          <p className="text-xs text-neutral-400 font-mono mt-0.5">
            Configure library paths, naming templates, and audio tagging
          </p>
        </div>
        {onShowAdvancedChange && (
          <TactileSwitch
            checked={showAdvanced}
            onChange={onShowAdvancedChange}
            label="Show advanced"
            name="show_advanced"
          />
        )}
      </div>

      <div>
      <form onSubmit={handleSave} className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
        <div className="col-span-full">
          <label htmlFor={rootId} className={labelClass}>Root Music Folder</label>
          <input
            id={rootId}
            name="root_folder_path"
            type="text"
            value={settings?.root_folder_path || ''}
            onChange={(e) => onChange((prev) => (prev ? { ...prev, root_folder_path: e.target.value } : null))}
            placeholder="/data/media/music"
            className={`${inputClass} font-mono`}
          />
        </div>

        <div className="col-span-full space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className={labelClass}>Download folders (read from your clients)</span>
            <TapeDeckButton
              type="button"
              size="sm"
              aria-label="Re-read download folders from clients"
              title="Re-read from clients"
              onClick={() => void roots.refresh()}
              disabled={roots.loading}
              icon={<RefreshCw className={`h-4 w-4 ${roots.loading ? 'animate-spin' : ''}`} />}
            />
          </div>
          <SettingHelp more="If a client sees a different path than TrackSeerr, add a remote path mapping to that client.">
            Finished downloads are imported from the folders each download client reports.
          </SettingHelp>
          {roots.error && (
            <p role="alert" className="text-tiny font-mono text-[#ef4444]">{roots.error}</p>
          )}
          {!roots.error && !roots.loading && roots.clients.length === 0 && (
            <p className="text-tiny font-mono text-neutral-500">No download clients configured.</p>
          )}
          <ul className="space-y-1.5">
            {roots.clients.map((c) => (
              <li key={c.client_id} className="px-2 py-1.5 rounded-[3px] border border-[#222222] bg-[#0d0d0d]">
                <div className="text-tiny font-mono font-bold text-neutral-300">{c.name}</div>
                {c.folders && c.folders.length > 0
                  ? c.folders.map((f) => (
                      <div key={`${f.client_path}|${f.local_path}`}>
                        {f.client_path !== f.local_path ? (
                          <>
                            <div className="text-tiny font-mono text-white break-all">{f.client_path}</div>
                            <div className="text-tiny font-mono text-neutral-400 break-all">{`→ ${f.local_path}`}</div>
                          </>
                        ) : (
                          <div className="text-tiny font-mono text-white break-all">{f.local_path}</div>
                        )}
                        {!f.found && (
                          <div className="text-tiny font-mono text-[#e5a00d] break-words">
                            TrackSeerr can&apos;t see this folder. If the client runs elsewhere, add a remote path mapping in Clients.
                          </div>
                        )}
                      </div>
                    ))
                  : c.roots.map((r) => (
                      <div key={r} className="text-tiny font-mono text-white break-all">{r}</div>
                    ))}
                {c.error && (
                  <div className="text-tiny font-mono text-[#e5a00d] break-words">
                    Could not read download folder: {c.error}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>

        <AdvancedSetting show={showAdvanced} className="col-span-full">
          <div>
            <label htmlFor={stagingId} className={labelClass}>Extra import folder</label>
            <input
              id={stagingId}
              name="staging_folder_path"
              type="text"
              value={settings?.staging_folder_path || ''}
              onChange={(e) => onChange((prev) => (prev ? { ...prev, staging_folder_path: e.target.value } : null))}
              placeholder="Optional"
              className={`${inputClass} font-mono`}
            />
            <SettingHelp more="Set this only to also allow imports from another folder. It can never be inside your library.">
              Optional. Download folders are read from each download client automatically.
            </SettingHelp>
          </div>
        </AdvancedSetting>

        <div className="col-span-full space-y-4">
          <div>
            <label htmlFor={inboxId} className={labelClass}>Inbox folder</label>
            <input
              id={inboxId}
              name="inbox_folder_path"
              type="text"
              value={settings?.inbox_folder_path || ''}
              onChange={(e) => onChange((prev) => (prev ? { ...prev, inbox_folder_path: e.target.value } : null))}
              placeholder="Optional, for example /inbox"
              className={`${inputClass} font-mono`}
            />
            <SettingHelp more="Files there go through the same matching, tagging and naming as downloads. Folders that don't clearly match one album wait for Manual import. It can never be inside your library.">
              For CD rips and music you bought. Checked every 15 minutes.
            </SettingHelp>
          </div>

          <div className="flex flex-col justify-end">
            <div className="flex items-center justify-between pb-2">
              <span className="text-xs font-mono text-neutral-300">Import the inbox automatically</span>
              <TactileSwitch
                checked={settings?.inbox_auto_import ?? true}
                onChange={(val) =>
                  onChange((prev) => (prev ? { ...prev, inbox_auto_import: val } : null))
                }
                disabled={!settings?.inbox_folder_path?.trim()}
                ariaLabel="Import the inbox automatically"
              />
            </div>
            <SettingHelp>
              Off: every inbox folder waits for Manual import.
            </SettingHelp>
          </div>
        </div>

        <div className="col-span-full">
          <NamingFormatsEditor
            value={{
              artist_folder_format: settings?.artist_folder_format || '',
              standard_track_format: settings?.standard_track_format || '',
              multi_disc_track_format: settings?.multi_disc_track_format || '',
              compilation_track_format: settings?.compilation_track_format || '',
            }}
            context={{
              root_folder_path: settings?.root_folder_path,
              colon_replacement_format: settings?.colon_replacement_format,
              replace_illegal_characters: settings?.replace_illegal_characters,
              rename_artist_folders: settings?.rename_artist_folders,
              remix_credit: settings?.remix_credit,
              featured_artists: settings?.featured_artists,
              compilation_artist_folder: settings?.compilation_artist_folder,
            }}
            onChange={(patch) => onChange((prev) => (prev ? { ...prev, ...patch } : null))}
            showAdvanced={showAdvanced}
            compilationExtras={
              <>
                <AdvancedSetting show={showAdvanced}>
                  <div className="flex flex-col justify-end">
                    <div className="flex items-center justify-between pb-2">
                      <span className="text-xs font-mono text-neutral-300">Keep compilations together</span>
                      <TactileSwitch
                        checked={settings?.keep_compilations_together ?? false}
                        onChange={(val) =>
                          onChange((prev) => (prev ? { ...prev, keep_compilations_together: val } : null))
                        }
                        ariaLabel="Keep compilations together"
                      />
                    </div>
                    <SettingHelp>
                      Off: each song is filed under its own artist unless you monitor the compilation yourself.
                    </SettingHelp>
                  </div>
                </AdvancedSetting>

                <AdvancedSetting show={showAdvanced}>
                  <div className="flex flex-col justify-end">
                    <div className="flex items-center justify-between pb-2">
                      <span className="text-xs font-mono text-neutral-300">Name compilations by series or label</span>
                      <TactileSwitch
                        checked={settings?.compilation_album_artist === 'series_label'}
                        onChange={(val) =>
                          onChange((prev) =>
                            prev ? { ...prev, compilation_album_artist: val ? 'series_label' : 'various' } : null
                          )
                        }
                        ariaLabel="Name compilations by series or label"
                      />
                    </div>
                    <SettingHelp more="Each song keeps its own artist. Run Retag to apply.">
                      On: compilations get their series, film or game, or label as album artist (UKF Drum &amp; Bass, Rocky IV, OWSLA) instead of Various Artists.
                    </SettingHelp>
                  </div>
                </AdvancedSetting>
              </>
            }
          />
        </div>

        <div className="col-span-full space-y-4 pt-3 border-t border-[#1f1f1f]">
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2 items-start">
            <div>
              <label htmlFor={importModeId} className={labelClass}>Import mode (torrents)</label>
              <select
                id={importModeId}
                name="import_mode"
                value={settings?.import_mode || 'move'}
                onChange={(e) =>
                  onChange((prev) =>
                    prev ? { ...prev, import_mode: e.target.value as 'move' | 'hardlink' | 'copy' } : null
                  )
                }
                className={inputClass}
              >
                <option value="move">Move</option>
                <option value="hardlink">Hardlink</option>
                <option value="copy">Copy</option>
              </select>
              <SettingHelp>
                Usenet and Soulseek downloads are always moved &mdash; nothing seeds from them.
              </SettingHelp>
              {settings?.seed_rule_conflict && (settings?.import_mode ?? 'move') === 'move' && (
                <p
                  role="alert"
                  className="mt-1.5 px-2 py-1.5 rounded-[3px] border border-[#e5a00d]/50 bg-[#e5a00d]/10 text-tiny font-mono text-[#e5a00d]"
                >
                  Move breaks seeding for indexers with seed rules &mdash; use Hardlink or Copy.
                </p>
              )}
            </div>

            <div>
              <label htmlFor={seedActionId} className={labelClass}>When seeding is done</label>
              <select
                id={seedActionId}
                name="seed_complete_action"
                value={settings?.seed_complete_action ?? 'keep'}
                onChange={(e) => {
                  const v = e.target.value;
                  const action: SeedCompleteAction = v === 'remove' || v === 'remove_and_delete' ? v : 'keep';
                  onChange((prev) => (prev ? { ...prev, seed_complete_action: action } : null));
                }}
                className={inputClass}
              >
                <option value="keep">Keep seeding</option>
                <option value="remove">Remove torrent (keep files)</option>
                <option value="remove_and_delete">Remove torrent and its files</option>
              </select>
              <SettingHelp more="Never in Move mode, and never while files wait for manual import.">
                Files are only deleted once the seed goal is met and your library has its own copy.
              </SettingHelp>
              {settings?.seed_complete_action === 'remove_and_delete' && (settings.import_mode ?? 'move') === 'move' && (
                <p
                  role="alert"
                  className="mt-1.5 px-2 py-1.5 rounded-[3px] border border-[#e5a00d]/50 bg-[#e5a00d]/10 text-tiny font-mono text-[#e5a00d]"
                >
                  In Move mode the library holds the only copy, so files are never deleted &mdash; the torrent is removed only.
                </p>
              )}
            </div>
          </div>

          {settings?.import_mode === 'hardlink' && (
            <AdvancedSetting show={showAdvanced}>
              <div>
                <label htmlFor={hardlinkTagsId} className={labelClass}>Tagging hardlinked torrent files</label>
                <select
                  id={hardlinkTagsId}
                  name="torrent_hardlink_tags"
                  value={settings.torrent_hardlink_tags ?? 'copy_and_tag'}
                  onChange={(e) =>
                    onChange((prev) =>
                      prev
                        ? { ...prev, torrent_hardlink_tags: e.target.value === 'keep_hardlink' ? 'keep_hardlink' : 'copy_and_tag' }
                        : null
                    )
                  }
                  className={inputClass}
                >
                  <option value="copy_and_tag">Write tags (temporary copy while seeding)</option>
                  <option value="keep_hardlink">Keep hardlink (don&apos;t write tags)</option>
                </select>
                <SettingHelp more="The copy's extra space is freed once seeding cleanup removes the torrent.">
                  Writing tags into a hardlink would change the torrent&apos;s data and break seeding, so TrackSeerr writes tags to a separate copy.
                </SettingHelp>
              </div>
            </AdvancedSetting>
          )}

          <div className="pt-3 border-t border-[#1f1f1f] space-y-3">
            <h5 className="text-xs font-bold uppercase font-mono text-white">Audio Tagging</h5>
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
              <div className="flex items-center justify-between gap-3 py-1">
                <span className="text-xs font-mono text-neutral-300">Normalize Audio Tags</span>
                <TactileSwitch
                  checked={settings?.write_audio_tags ?? true}
                  onChange={(val) => onChange((prev) => (prev ? { ...prev, write_audio_tags: val } : null))}
                  ariaLabel="Write Tags"
                />
              </div>
              <div className="flex items-center justify-between gap-3 py-1">
                <span className="text-xs font-mono text-neutral-300">Embed Artwork</span>
                <TactileSwitch
                  checked={settings?.embed_artwork ?? true}
                  onChange={(val) => onChange((prev) => (prev ? { ...prev, embed_artwork: val } : null))}
                  ariaLabel="Embed Artwork"
                />
              </div>
            </div>
            <TagOptionsSection settings={settings} onChange={onChange} showAdvanced={showAdvanced} />
          </div>
        </div>

        <div className="col-span-full">
          <RecycleBinSection settings={settings} onChange={onChange} onToast={onToast} warnings={saveWarnings} />
        </div>

        {showAdvanced && (
          <div className="col-span-full pt-2 border-t border-[#1f1f1f] space-y-3">
            <div>
              <h5 className="text-xs font-bold uppercase font-mono text-white">Monitoring</h5>
              <p className="text-tiny text-neutral-400 font-mono mt-0.5">
                &ldquo;Existing tracks&rdquo; monitors exactly the tracks you have files for; every other track and album stays unmonitored until you choose it.
              </p>
            </div>
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
              <AdvancedSetting show={showAdvanced}>
                <FormField label="Artists found by library scan" htmlFor={scanMonitorId}>
                  <MonitorOptionSelect
                    id={scanMonitorId}
                    value={settings?.scan_monitor_option ?? 'existing'}
                    onChange={(v) => onChange((prev) => (prev ? { ...prev, scan_monitor_option: v } : null))}
                  />
                </FormField>
              </AdvancedSetting>
              <AdvancedSetting show={showAdvanced}>
                <FormField label="Artists added manually" htmlFor={addMonitorId}>
                  <MonitorOptionSelect
                    id={addMonitorId}
                    value={settings?.add_monitor_option ?? 'existing'}
                    onChange={(v) => onChange((prev) => (prev ? { ...prev, add_monitor_option: v } : null))}
                  />
                </FormField>
              </AdvancedSetting>
            </div>

            <AdvancedSetting show={showAdvanced}>
              <div className="flex flex-col justify-end pt-1">
                <div className="flex items-center justify-between pb-1">
                  <span className="text-xs font-mono text-neutral-300">Keep the same song from more than one release</span>
                  <TactileSwitch
                    name="allow_multiple_editions"
                    checked={settings?.allow_multiple_editions ?? false}
                    onChange={(val) => onChange((prev) => (prev ? { ...prev, allow_multiple_editions: val } : null))}
                    ariaLabel="Keep the same song from more than one release"
                  />
                </div>
                <SettingHelp>
                  Off: a song you already own on one release is not downloaded again for another.
                </SettingHelp>
              </div>
            </AdvancedSetting>
          </div>
        )}

        <ActionBar align="end" className="pt-3 col-span-full">
          <TapeDeckButton
            type="submit"
            variant="amber"
            size="md"
            disabled={isSaving}
            icon={isSaving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          >
            Save Media Settings
          </TapeDeckButton>
        </ActionBar>
      </form>
      </div>
    </MachinedCard>
  );
};
