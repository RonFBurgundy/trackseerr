import React, { useEffect, useId, useState } from 'react';
import { ArrowRight, ExternalLink, Loader2, Save } from 'lucide-react';
import { ConfirmDialog, TapeDeckButton, MachinedCard, TactileSwitch, ActionBar } from '@/components/ui';
import type { MediaManagementSettings } from '@/types/models';
import type { Schema } from '@/types/apiSchema';
import { updateMediaManagementSettings, testMusicBrainzMirror } from '@/services/settingsService';
import { getAcoustidContributions } from '@/services/libraryService';
import { routeToHash, settingsRouteFor } from '@/hooks/useAppRoute';
import { ApiError } from '@/services/apiClient';
import { AdvancedSetting } from './AdvancedSetting';
import { SettingHelp } from './SettingHelp';
import { inputClass, labelClass } from './formClasses';
import { SecretKeyField, useSecretDraft, type SecretDraft } from './SecretKeyField';

export interface MetadataSourcesPanelProps {
  settings: MediaManagementSettings | null;
  onChange: React.Dispatch<React.SetStateAction<MediaManagementSettings | null>>;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  showAdvanced: boolean;
  onShowAdvancedChange?: (next: boolean) => void;
}

type ConcertKeyField = 'ticketmaster_api_key' | 'seatgeek_client_id' | 'edmtrain_api_key';

const FALLBACK_SWITCHES = [
  { key: 'deezer_fallback_enabled', fromEnvKey: 'deezer_fallback_enabled_from_env', label: 'Deezer fallback', env: 'DEEZER_FALLBACK' },
  { key: 'itunes_fallback_enabled', fromEnvKey: 'itunes_fallback_enabled_from_env', label: 'iTunes fallback', env: 'ITUNES_FALLBACK' },
] as const;

export const MetadataSourcesPanel: React.FC<MetadataSourcesPanelProps> = ({
  settings,
  onChange,
  onToast,
  showAdvanced,
  onShowAdvancedChange,
}) => {
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const mbMirrorId = useId();
  const acoustidKeyId = useId();
  const acoustidUserKeyId = useId();
  const importFingerprintId = useId();
  const mbFromEnv = settings?.mb_mirror_url_from_env ?? false;
  const [isTestingMb, setIsTestingMb] = useState<boolean>(false);
  const [confirmRemoveKey, setConfirmRemoveKey] = useState<boolean>(false);
  const [removingKey, setRemovingKey] = useState<boolean>(false);
  const acoustidKey = useSecretDraft(settings?.acoustid_api_key);
  const keyConfigured = acoustidKey.configured;

  const [confirmRemoveUserKey, setConfirmRemoveUserKey] = useState<boolean>(false);
  const [removingUserKey, setRemovingUserKey] = useState<boolean>(false);
  const acoustidUserKey = useSecretDraft(settings?.acoustid_user_key);
  const userKeyConfigured = acoustidUserKey.configured;

  const tmKeyId = useId();
  const seatgeekKeyId = useId();
  const edmtrainKeyId = useId();
  const ticketmasterKey = useSecretDraft(settings?.ticketmaster_api_key);
  const seatgeekKey = useSecretDraft(settings?.seatgeek_client_id);
  const edmtrainKey = useSecretDraft(settings?.edmtrain_api_key);
  const [concertRemove, setConcertRemove] = useState<ConcertKeyField | null>(null);
  const [removingConcertKey, setRemovingConcertKey] = useState<boolean>(false);
  const concertKeys: Record<ConcertKeyField, { secret: SecretDraft; label: string }> = {
    ticketmaster_api_key: { secret: ticketmasterKey, label: 'Ticketmaster API key' },
    seatgeek_client_id: { secret: seatgeekKey, label: 'SeatGeek client ID' },
    edmtrain_api_key: { secret: edmtrainKey, label: 'Edmtrain API key' },
  };

  const [contributions, setContributions] = useState<Schema<'AcoustidContributionsResponse'> | null>(null);
  const [loadingContributions, setLoadingContributions] = useState<boolean>(false);

  useEffect(() => {
    let active = true;
    const loadContributions = async () => {
      setLoadingContributions(true);
      try {
        const res = await getAcoustidContributions();
        if (active) {
          setContributions(res);
        }
      } catch {
        if (active) {
          setContributions(null);
        }
      } finally {
        if (active) {
          setLoadingContributions(false);
        }
      }
    };

    if (userKeyConfigured) {
      void loadContributions();
    } else {
      setContributions(null);
    }

    return () => {
      active = false;
    };
  }, [userKeyConfigured]);

  const handleRemoveKey = async (): Promise<void> => {
    setRemovingKey(true);
    try {
      // An explicit empty string clears the stored key server-side.
      const updated = await updateMediaManagementSettings({ acoustid_api_key: '' });
      onChange((prev) => (prev ? { ...prev, acoustid_api_key: updated.acoustid_api_key ?? '', import_fingerprint: updated.import_fingerprint } : updated));
      acoustidKey.setDraft(null);
      setConfirmRemoveKey(false);
      onToast('AcoustID key removed');
    } catch {
      onToast('Failed to remove AcoustID key', 'error');
    } finally {
      setRemovingKey(false);
    }
  };

  const handleRemoveUserKey = async (): Promise<void> => {
    setRemovingUserKey(true);
    try {
      // An explicit empty string clears the stored key server-side.
      const updated = await updateMediaManagementSettings({ acoustid_user_key: '' });
      onChange((prev) => (prev ? { ...prev, acoustid_user_key: updated.acoustid_user_key ?? '' } : updated));
      acoustidUserKey.setDraft(null);
      setConfirmRemoveUserKey(false);
      setContributions(null);
      onToast('AcoustID user key removed');
    } catch {
      onToast('Failed to remove AcoustID user key', 'error');
    } finally {
      setRemovingUserKey(false);
    }
  };

  const handleRemoveConcertKey = async (): Promise<void> => {
    if (!concertRemove) return;
    const field = concertRemove;
    setRemovingConcertKey(true);
    try {
      // An explicit empty string clears the stored key server-side.
      const updated = await updateMediaManagementSettings({ [field]: '' });
      onChange((prev) => (prev ? { ...prev, [field]: updated[field] ?? '' } : updated));
      concertKeys[field].secret.setDraft(null);
      setConcertRemove(null);
      onToast(`${concertKeys[field].label} removed`);
    } catch {
      onToast(`Failed to remove ${concertKeys[field].label}`, 'error');
    } finally {
      setRemovingConcertKey(false);
    }
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!settings) return;
    setIsSaving(true);
    try {
      const payload: Partial<MediaManagementSettings> = {
        import_fingerprint: settings.import_fingerprint,
        import_link_musicbrainz: settings.import_link_musicbrainz,
      };
      if (!mbFromEnv) {
        payload.mb_mirror_url = settings.mb_mirror_url;
      }
      if (acoustidKey.draft !== null) {
        payload.acoustid_api_key = acoustidKey.draft;
      }
      if (acoustidUserKey.draft !== null) {
        payload.acoustid_user_key = acoustidUserKey.draft;
      }
      for (const field of Object.keys(concertKeys) as ConcertKeyField[]) {
        const draft = concertKeys[field].secret.draft;
        if (draft !== null) payload[field] = draft;
      }
      const updated = await updateMediaManagementSettings(payload);
      onChange(updated);
      acoustidKey.setDraft(null);
      acoustidUserKey.setDraft(null);
      for (const { secret } of Object.values(concertKeys)) secret.setDraft(null);
      onToast('Metadata sources saved');
    } catch (err) {
      onToast(err instanceof ApiError ? err.message : 'Failed to save metadata sources', 'error');
    } finally {
      setIsSaving(false);
    }
  };

  return (
    <MachinedCard className="p-3 sm:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#222222] pb-3">
        <div>
          <h4 className="text-sm font-bold uppercase tracking-wider font-mono text-white">Metadata Sources</h4>
          <p className="text-xs text-neutral-400 font-mono mt-1">
            Where TrackSeerr looks up artists, albums and tracks, and identifies files by their audio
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

      <form onSubmit={handleSave} className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
        {showAdvanced && (
          <div className="col-span-full space-y-3">
            <div>
              <h5 className="text-xs font-bold uppercase font-mono text-white">MusicBrainz server</h5>
              <p className="text-tiny text-neutral-400 font-mono mt-0.5">
                Where TrackSeerr looks up artists, albums and tracks. Leave the default, or point it at your own mirror.
              </p>
            </div>
            <AdvancedSetting show={showAdvanced}>
              <div>
                <label htmlFor={mbMirrorId} className={labelClass}>Server address</label>
                <div className="flex items-stretch gap-2">
                  <input
                    id={mbMirrorId}
                    name="mb_mirror_url"
                    type="text"
                    autoComplete="off"
                    spellCheck={false}
                    disabled={mbFromEnv}
                    value={settings?.mb_mirror_url ?? ''}
                    onChange={(e) => {
                      const v = e.target.value;
                      onChange((prev) => (prev ? { ...prev, mb_mirror_url: v } : prev));
                    }}
                    placeholder="https://api.brainzmash.cc"
                    className={`${inputClass} font-mono`}
                  />
                  <TapeDeckButton
                    type="button"
                    size="sm"
                    disabled={isTestingMb || !(settings?.mb_mirror_url ?? '').trim()}
                    onClick={async () => {
                      const value = (settings?.mb_mirror_url ?? '').trim();
                      setIsTestingMb(true);
                      try {
                        const res = await testMusicBrainzMirror(value);
                        if (res.online) {
                          onToast('MusicBrainz server is reachable');
                        } else {
                          onToast(`Could not use that server: ${res.error ?? 'no answer'}`, 'error');
                        }
                      } catch (err) {
                        onToast(err instanceof ApiError ? err.message : 'Test failed', 'error');
                      } finally {
                        setIsTestingMb(false);
                      }
                    }}
                    icon={isTestingMb ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
                  >
                    Test
                  </TapeDeckButton>
                </div>
                {mbFromEnv ? (
                  <SettingHelp more="Remove it from your container settings to change the server here.">
                    Set by the MUSICBRAINZ_URL environment variable.
                  </SettingHelp>
                ) : (
                  <SettingHelp>
                    Example: http://192.168.1.10:5000 &mdash; adding /ws/2 is fine.
                  </SettingHelp>
                )}
              </div>
            </AdvancedSetting>
          </div>
        )}

        <div className="col-span-full pt-3 border-t border-[#1f1f1f] space-y-4">
          <div>
            <h5 className="text-xs font-bold uppercase font-mono text-white">Audio fingerprinting</h5>
            <p className="text-tiny text-neutral-400 font-mono mt-0.5">
              Identify downloads by their audio via AcoustID when tags are not enough.
            </p>
          </div>
          <SecretKeyField
            id={acoustidKeyId}
            name="acoustid_api_key"
            label="AcoustID API key"
            placeholder="Application API key"
            secret={acoustidKey}
            onRemove={() => setConfirmRemoveKey(true)}
          >
            <SettingHelp>
              {acoustidKey.masked ? 'A key is configured; click the field to replace it. ' : ''}
              Get a free application key at acoustid.org/new-application
            </SettingHelp>
          </SecretKeyField>
          <AdvancedSetting show={showAdvanced}>
            <SecretKeyField
              id={acoustidUserKeyId}
              name="acoustid_user_key"
              label="AcoustID user key"
              placeholder="User key"
              secret={acoustidUserKey}
              onRemove={() => setConfirmRemoveUserKey(true)}
            >
              <SettingHelp
                more={
                  <>
                    Get yours at{' '}
                    <a
                      href="https://acoustid.org/api-key"
                      target="_blank"
                      rel="noopener noreferrer"
                      className="text-[var(--accent-amber)] hover:underline inline-flex items-center gap-0.5"
                    >
                      acoustid.org/api-key
                      <ExternalLink className="h-3 w-3" aria-hidden="true" />
                    </a>
                    .
                  </>
                }
              >
                {acoustidUserKey.masked ? 'A key is configured; click the field to replace it. ' : ''}
                Lets TrackSeerr submit fingerprints of files that have MusicBrainz IDs to AcoustID, credited to you.
              </SettingHelp>
              {userKeyConfigured && (
                <div className="mt-2 text-tiny font-mono text-neutral-400 flex flex-wrap items-center gap-2">
                  <span>
                    {loadingContributions
                      ? 'Loading contributions\u2026'
                      : `Submitted ${contributions?.counts?.pending ?? 0} \u00B7 imported ${contributions?.counts?.imported ?? 0} \u00B7 skipped ${contributions?.counts?.skipped ?? 0}`}
                  </span>
                  <span className="text-neutral-600">&middot;</span>
                  <a
                    href={routeToHash(settingsRouteFor('system', 'tasks'))}
                    className="text-[var(--accent-amber)] hover:underline inline-flex items-center gap-1"
                  >
                    Run &ldquo;AcoustID Contribution&rdquo; from the Tasks page
                    <ArrowRight className="h-3 w-3" aria-hidden="true" />
                  </a>
                </div>
              )}
            </SecretKeyField>
          </AdvancedSetting>
          <div className="space-y-4">
            <div>
              <label htmlFor={importFingerprintId} className={labelClass}>Fingerprint on import</label>
              <select
                id={importFingerprintId}
                name="import_fingerprint"
                value={settings?.import_fingerprint ?? 'all'}
                disabled={!keyConfigured}
                onChange={(e) => {
                  const v = e.target.value;
                  const mode: 'off' | 'unsure' | 'all' = v === 'off' || v === 'unsure' ? v : 'all';
                  onChange((prev) => (prev ? { ...prev, import_fingerprint: mode } : null));
                }}
                className={inputClass}
              >
                <option value="all">Every import</option>
                <option value="unsure">Only when tags are unsure</option>
                <option value="off">Off</option>
              </select>
              <SettingHelp more="Only when tags are unsure checks just the files whose tags don't clearly match.">
                Every import listens to each downloaded song and stops a wrong song before it reaches your library (about a second per song).
                {!keyConfigured ? ' Add an AcoustID API key to enable this.' : ''}
              </SettingHelp>
            </div>
            <div>
              <div className="flex items-center justify-between gap-3">
                <span className="text-xs font-mono text-neutral-300">Link to MusicBrainz after import</span>
                <TactileSwitch
                  checked={settings?.import_link_musicbrainz ?? true}
                  onChange={(val) => onChange((prev) => (prev ? { ...prev, import_link_musicbrainz: val } : null))}
                  ariaLabel="Link to MusicBrainz after import"
                  name="import_link_musicbrainz"
                />
              </div>
              <SettingHelp more="Certain matches link on their own; the rest wait in Not on MusicBrainz.">
                When a download lands on an album that isn&apos;t linked to MusicBrainz yet, find its match straight away.
              </SettingHelp>
            </div>
          </div>
        </div>

        <div className="col-span-full pt-3 border-t border-[#1f1f1f] space-y-4">
          <div>
            <h5 className="text-xs font-bold uppercase font-mono text-white">Fallback sources</h5>
            <p className="text-tiny text-neutral-400 font-mono mt-0.5">
              Used only when MusicBrainz and ListenBrainz have no answer. Deezer&apos;s open API ends in January 2027.
            </p>
          </div>
          {FALLBACK_SWITCHES.map(({ key, fromEnvKey, label, env }) => {
            const fromEnv = settings?.[fromEnvKey] ?? false;
            return (
              <div key={key}>
                <div className="flex items-center justify-between gap-3">
                  <span className="text-xs font-mono text-neutral-300">{label}</span>
                  <TactileSwitch
                    checked={settings?.[key] ?? true}
                    onChange={(val) => onChange((prev) => (prev ? { ...prev, [key]: val } : null))}
                    ariaLabel={label}
                    name={key}
                    disabled={fromEnv}
                    title={fromEnv ? `Set by the ${env} environment variable` : undefined}
                  />
                </div>
                <SettingHelp>
                  {fromEnv
                    ? `Set by the ${env} environment variable.`
                    : 'Used only when MusicBrainz and ListenBrainz have no answer. Deezer\u2019s open API ends in January 2027.'}
                </SettingHelp>
              </div>
            );
          })}
        </div>

        <div className="col-span-full pt-3 border-t border-[#1f1f1f] space-y-4">
          <div>
            <h5 className="text-xs font-bold uppercase font-mono text-white">Concert listings</h5>
            <p className="text-tiny text-neutral-400 font-mono mt-0.5">
              Keys for the services that list upcoming shows. A service without a key is skipped.
            </p>
          </div>
          <SecretKeyField
            id={tmKeyId}
            name="ticketmaster_api_key"
            label="Ticketmaster API key"
            placeholder="Consumer key"
            secret={ticketmasterKey}
            onRemove={() => setConcertRemove('ticketmaster_api_key')}
          >
            <SettingHelp>
              {ticketmasterKey.masked ? 'A key is configured; click the field to replace it. ' : ''}
              Free key at{' '}
              <a
                href="https://developer.ticketmaster.com"
                target="_blank"
                rel="noopener noreferrer"
                className="text-[#e599cf] hover:underline inline-flex items-center gap-0.5"
              >
                developer.ticketmaster.com
                <ExternalLink className="h-3 w-3" aria-hidden="true" />
              </a>
            </SettingHelp>
          </SecretKeyField>
          <SecretKeyField
            id={seatgeekKeyId}
            name="seatgeek_client_id"
            label="SeatGeek client ID"
            placeholder="Client ID"
            secret={seatgeekKey}
            onRemove={() => setConcertRemove('seatgeek_client_id')}
          >
            <SettingHelp>
              {seatgeekKey.masked ? 'A key is configured; click the field to replace it. ' : ''}
              Optional
            </SettingHelp>
          </SecretKeyField>
          <SecretKeyField
            id={edmtrainKeyId}
            name="edmtrain_api_key"
            label="Edmtrain API key"
            placeholder="API key"
            secret={edmtrainKey}
            onRemove={() => setConcertRemove('edmtrain_api_key')}
          >
            <SettingHelp>
              {edmtrainKey.masked ? 'A key is configured; click the field to replace it. ' : ''}
              Optional
            </SettingHelp>
          </SecretKeyField>
        </div>

        <ActionBar align="end" className="pt-3 col-span-full">
          <TapeDeckButton
            type="submit"
            variant="amber"
            size="md"
            disabled={isSaving}
            icon={isSaving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          >
            Save
          </TapeDeckButton>
        </ActionBar>
      </form>

      <ConfirmDialog
        isOpen={confirmRemoveKey}
        title="Remove AcoustID key?"
        confirmLabel="Remove key"
        onConfirm={() => void handleRemoveKey()}
        onCancel={() => setConfirmRemoveKey(false)}
        busy={removingKey}
      >
        <p>Fingerprint identification stops until a new key is added.</p>
      </ConfirmDialog>
      <ConfirmDialog
        isOpen={confirmRemoveUserKey}
        title="Remove AcoustID user key?"
        confirmLabel="Remove user key"
        onConfirm={() => void handleRemoveUserKey()}
        onCancel={() => setConfirmRemoveUserKey(false)}
        busy={removingUserKey}
      >
        <p>TrackSeerr will stop submitting fingerprints credited to your AcoustID account.</p>
      </ConfirmDialog>
      <ConfirmDialog
        isOpen={concertRemove !== null}
        title={concertRemove ? `Remove ${concertKeys[concertRemove].label}?` : 'Remove key?'}
        confirmLabel="Remove key"
        onConfirm={() => void handleRemoveConcertKey()}
        onCancel={() => setConcertRemove(null)}
        busy={removingConcertKey}
      >
        <p>Listings from this service stop until a new key is added.</p>
      </ConfirmDialog>
    </MachinedCard>
  );
};
