import React, { useEffect, useState } from 'react';
import { Loader2, Lock, Plus, Save, X } from 'lucide-react';
import { ActionBar, ConfirmDialog, ListRow, type ListRowAction, MachinedCard, PageLoader, StatusChip, TactileSwitch, TapeDeckButton } from '@/components/ui';
import { compactInputClass, compactLabelClass } from '@/components/settings/formClasses';
import { AdvancedSetting } from '@/components/settings/AdvancedSetting';
import { useMediaServerList } from '@/hooks/useMediaServerList';
import { errorMessage } from '@/services/apiClient';
import { deleteMediaServer, saveMediaServer, setLoginMediaServer, testMediaServer } from '@/services/mediaServerService';
import type { MediaServerItem, MediaServerKind, MediaServerPayload } from '@/types/mediaServer';

export interface MediaServerListProps {
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
  onServersChange?: (servers: MediaServerItem[]) => void;
  showAdvanced?: boolean;
}

const URL_PLACEHOLDERS: Record<MediaServerKind, string> = {
  plex: 'http://plex:32400',
  subsonic: 'http://navidrome:4533',
  jellyfin: 'http://jellyfin:8096',
};

function toMediaServerKind(value: string): MediaServerKind {
  if (value === 'subsonic' || value === 'jellyfin') return value;
  return 'plex';
}

function itemToTestPayload(item: MediaServerItem): MediaServerPayload {
  return {
    id: item.id,
    kind: item.kind,
    name: item.name,
    url: item.url,
    username: item.username,
    password: item.password,
    api_key: item.api_key,
    music_section: item.music_section,
    verify_ssl: item.verify_ssl,
    link_url: item.link_url,
    enabled: item.enabled,
    use_refresh: item.use_refresh,
    use_playlists: item.use_playlists,
    use_users: item.use_users,
    use_scrobbles: item.use_scrobbles,
    use_ratings: item.use_ratings,
    use_rating_issues: item.use_rating_issues,
    rating_issue_max_stars: item.rating_issue_max_stars,
    rating_issue_existing: item.rating_issue_existing,
    rating_issue_clear_on_fix: item.rating_issue_clear_on_fix,
    rating_issue_albums: item.rating_issue_albums,
    sort_order: item.sort_order,
  };
}

export const MediaServerList: React.FC<MediaServerListProps> = ({ onToast, onServersChange, showAdvanced = false }) => {
  const draft = useMediaServerList();
  const {
    servers,
    isLoading,
    error,
    reload,
    editingId,
    kind,
    name,
    url,
    linkUrl,
    username,
    password,
    apiKey,
    musicSection,
    enabled,
    useRefresh,
    usePlaylists,
    useUsers,
    useScrobbles,
    useRatings,
    useRatingIssues,
    ratingIssueMaxStars,
    ratingIssueExisting,
    ratingIssueClearOnFix,
    ratingIssueAlbums,
  } = draft;

  const editing = servers.find((s) => s.id === editingId) ?? null;
  const isLocked = editing?.locked ?? false;
  const [isSaving, setIsSaving] = useState<boolean>(false);
  const [isTestingDraft, setIsTestingDraft] = useState<boolean>(false);
  const [testingId, setTestingId] = useState<string | null>(null);
  const [loginUpdatingId, setLoginUpdatingId] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<MediaServerItem | null>(null);

  useEffect(() => {
    onServersChange?.(servers);
  }, [servers, onServersChange]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (editing && !name.trim()) return;
    setIsSaving(true);
    try {
      await saveMediaServer(draft.toPayload(editing));
      draft.reset();
      await reload();
      onToast('Media server saved');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to save media server'), 'error');
    } finally {
      setIsSaving(false);
    }
  };

  const handleDelete = async (id: string) => {
    try {
      await deleteMediaServer(id);
      if (editingId === id) draft.reset();
      await reload();
      onToast('Media server removed');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to delete media server'), 'error');
    }
  };

  const handleTestCard = async (item: MediaServerItem) => {
    setTestingId(item.id);
    try {
      const res = await testMediaServer(itemToTestPayload(item));
      onToast(res.message || (res.ok ? 'Connected' : 'Connection failed'), res.ok ? 'ok' : 'error');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Connection test failed'), 'error');
    } finally {
      setTestingId(null);
    }
  };

  const handleTestDraft = async () => {
    setIsTestingDraft(true);
    try {
      const res = await testMediaServer(draft.toPayload(editing));
      onToast(res.message || (res.ok ? 'Connected' : 'Connection failed'), res.ok ? 'ok' : 'error');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Connection test failed'), 'error');
    } finally {
      setIsTestingDraft(false);
    }
  };

  const handleSetLogin = async (id: string) => {
    setLoginUpdatingId(id);
    try {
      await setLoginMediaServer(id);
      await reload();
      onToast('Plex sign-in server updated');
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Failed to update Plex sign-in server'), 'error');
    } finally {
      setLoginUpdatingId(null);
    }
  };

  if (isLoading) {
    return <PageLoader message="Loading media servers" />;
  }

  return (
    <div className="space-y-6">
      {error && (
        <p role="alert" className="text-xs font-mono text-red-300">
          {error}
        </p>
      )}

      {servers.length === 0 ? (
        <p className="text-xs font-mono text-neutral-500 py-4">
          No media servers yet. Trackseerr still manages your library without one.
        </p>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 content-start">
          {servers.map((srv) => {
            const actions: ListRowAction[] = [
              { key: 'edit', label: 'Edit', onSelect: () => draft.startEdit(srv) },
              {
                key: 'test',
                label: 'Test',
                disabled: testingId === srv.id,
                onSelect: () => void handleTestCard(srv),
              },
            ];
            if (srv.kind === 'plex' && !srv.is_login) {
              actions.push({
                key: 'login',
                label: 'Use for sign-in',
                disabled: loginUpdatingId === srv.id,
                onSelect: () => void handleSetLogin(srv.id),
              });
            }
            if (!srv.locked) {
              actions.push({
                key: 'delete',
                label: 'Delete',
                variant: 'danger',
                onSelect: () => setConfirmDelete(srv),
              });
            }

            return (
              <ListRow
                key={srv.id}
                as="div"
                title={srv.name}
                titleText={srv.name}
                subtitle={<span className="font-mono">{srv.url}</span>}
                tone={srv.enabled ? 'default' : 'dim'}
                chips={
                  <>
                    <StatusChip tone="neutral">{srv.kind}</StatusChip>
                    {srv.is_login && <StatusChip tone="neutral">Sign-in</StatusChip>}
                    {srv.locked && (
                      <StatusChip tone="neutral" title="Set by environment variables">
                        Env
                      </StatusChip>
                    )}
                    {!srv.enabled && <StatusChip tone="off">Disabled</StatusChip>}
                  </>
                }
                primaryActionKey="edit"
                actions={actions}
              />
            );
          })}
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
        <h4 className="text-xs font-bold uppercase font-mono text-white mb-4">
          {editing ? `Edit media server (${editing.name})` : 'Add media server'}
        </h4>

        {isLocked && (
          <p className="flex items-start gap-2 text-xs font-mono text-amber-300 mb-4" role="note">
            <Lock className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>
              Set by environment variables. You can rename it, turn it off or change what it&apos;s used for here.
            </span>
          </p>
        )}

        <form onSubmit={(e) => void handleSave(e)} className="grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
          <div>
            <label htmlFor="ms-kind" className={compactLabelClass}>
              Server type
            </label>
            <select
              id="ms-kind"
              name="kind"
              value={kind}
              disabled={editing !== null}
              onChange={(e) => draft.setKind(toMediaServerKind(e.target.value))}
              className={compactInputClass}
            >
              <option value="plex">Plex</option>
              <option value="subsonic">Subsonic API (Navidrome, Gonic, Airsonic)</option>
              <option value="jellyfin">Jellyfin</option>
            </select>
          </div>

          <div>
            <label htmlFor="ms-name" className={compactLabelClass}>
              Name
            </label>
            <input
              id="ms-name"
              name="name"
              type="text"
              required={Boolean(editing)}
              value={name}
              onChange={(e) => draft.setName(e.target.value)}
              placeholder="Leave empty for an automatic name"
              className={compactInputClass}
              autoComplete="off"
            />
          </div>

          <fieldset disabled={isLocked} className="col-span-full m-0 min-w-0 border-0 p-0 grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3">
            <div className="col-span-full">
              <label htmlFor="ms-url" className={compactLabelClass}>
                Server URL
              </label>
              <input
                id="ms-url"
                name="url"
                type="text"
                value={url}
                onChange={(e) => draft.setUrl(e.target.value)}
                placeholder={URL_PLACEHOLDERS[kind]}
                className={compactInputClass}
                autoComplete="off"
              />
            </div>

            {kind !== 'plex' && (
              <div className="col-span-full">
                <label htmlFor="ms-link-url" className={compactLabelClass}>
                  Link address
                </label>
                <input
                  id="ms-link-url"
                  name="link_url"
                  type="text"
                  value={linkUrl}
                  onChange={(e) => draft.setLinkUrl(e.target.value)}
                  placeholder="https://music.example.com"
                  className={compactInputClass}
                  autoComplete="off"
                />
                <p className="mt-1 text-xs text-neutral-500">
                  Optional. The address people use to open this server from Open in&hellip; links. Leave blank to use the server address above.
                </p>
              </div>
            )}

            {kind === 'plex' && (
              <>
                <div>
                  <label htmlFor="ms-plex-token" className={compactLabelClass}>
                    Plex token
                  </label>
                  <input
                    id="ms-plex-token"
                    name="api_key"
                    type="password"
                    value={apiKey}
                    onChange={(e) => draft.setApiKey(e.target.value)}
                    placeholder="Leave masked to keep the saved token"
                    className={compactInputClass}
                    autoComplete="new-password"
                  />
                </div>
                <AdvancedSetting show={showAdvanced}>
                  <label htmlFor="ms-music-section" className={compactLabelClass}>
                    Music library name (optional)
                  </label>
                  <input
                    id="ms-music-section"
                    name="music_section"
                    type="text"
                    value={musicSection}
                    onChange={(e) => draft.setMusicSection(e.target.value)}
                    placeholder="Music"
                    className={compactInputClass}
                    autoComplete="off"
                  />
                </AdvancedSetting>
              </>
            )}

            {kind === 'subsonic' && (
              <>
                <div>
                  <label htmlFor="ms-subsonic-user" className={compactLabelClass}>
                    Username
                  </label>
                  <input
                    id="ms-subsonic-user"
                    name="username"
                    type="text"
                    value={username}
                    onChange={(e) => draft.setUsername(e.target.value)}
                    className={compactInputClass}
                    autoComplete="off"
                  />
                </div>
                <div>
                  <label htmlFor="ms-password" className={compactLabelClass}>
                    Password
                  </label>
                  <input
                    id="ms-password"
                    name="password"
                    type="password"
                    value={password}
                    onChange={(e) => draft.setPassword(e.target.value)}
                    placeholder="Leave masked to keep the saved password"
                    className={compactInputClass}
                    autoComplete="new-password"
                  />
                </div>
                <AdvancedSetting show={showAdvanced}>
                  <label htmlFor="ms-subsonic-api-key" className={compactLabelClass}>
                    API key (optional, instead of a password)
                  </label>
                  <input
                    id="ms-subsonic-api-key"
                    name="api_key"
                    type="password"
                    value={apiKey}
                    onChange={(e) => draft.setApiKey(e.target.value)}
                    placeholder="Only for servers that support OpenSubsonic API keys"
                    className={compactInputClass}
                    autoComplete="new-password"
                  />
                </AdvancedSetting>
                <p className="col-span-full text-tiny font-mono text-neutral-500 max-w-prose">
                  Each user can save their own login on the Account page so their playlists go to their own account. Navidrome sends plays to Last.fm and ListenBrainz itself.
                </p>
              </>
            )}

            {kind === 'jellyfin' && (
              <>
                <div>
                  <label htmlFor="ms-jellyfin-api-key" className={compactLabelClass}>
                    API key
                  </label>
                  <input
                    id="ms-jellyfin-api-key"
                    name="api_key"
                    type="password"
                    value={apiKey}
                    onChange={(e) => draft.setApiKey(e.target.value)}
                    placeholder="Jellyfin Dashboard > API Keys. Leave masked to keep the saved key"
                    className={compactInputClass}
                    autoComplete="new-password"
                  />
                </div>
                <AdvancedSetting show={showAdvanced}>
                  <label htmlFor="ms-jellyfin-user" className={compactLabelClass}>
                    Default account (optional)
                  </label>
                  <input
                    id="ms-jellyfin-user"
                    name="username"
                    type="text"
                    value={username}
                    onChange={(e) => draft.setUsername(e.target.value)}
                    placeholder="Used when a playlist has no sync target; defaults to the first administrator"
                    className={compactInputClass}
                    autoComplete="off"
                  />
                </AdvancedSetting>
                <p className="col-span-full text-tiny font-mono text-neutral-500 max-w-prose">
                  Playlists are created per Jellyfin user: pick sync targets on each playlist. Changing the URL requires
                  entering the API key again.
                </p>
              </>
            )}
          </fieldset>

          <div className="col-span-full grid grid-cols-1 gap-3 lg:grid-cols-2 2xl:grid-cols-3 pt-1">
            <TactileSwitch id="ms-enabled" name="enabled" label="Enabled" checked={enabled} onChange={draft.setEnabled} />
            <TactileSwitch
              id="ms-use-refresh"
              name="use_refresh"
              label="Refresh library after imports"
              checked={useRefresh}
              onChange={draft.setUseRefresh}
            />
            <TactileSwitch
              id="ms-use-playlists"
              name="use_playlists"
              label="Push playlists"
              checked={usePlaylists}
              onChange={draft.setUsePlaylists}
            />
            {kind !== 'subsonic' && (
              <>
                <TactileSwitch
                  id="ms-use-users"
                  name="use_users"
                  label="Import users"
                  checked={useUsers}
                  onChange={draft.setUseUsers}
                />
                <TactileSwitch
                  id="ms-use-scrobbles"
                  name="use_scrobbles"
                  label="Read play history"
                  checked={useScrobbles}
                  onChange={draft.setUseScrobbles}
                />
              </>
            )}
            <div className="space-y-1">
              <TactileSwitch
                id="ms-use-ratings"
                name="use_ratings"
                label="Users can send favourite artists as ratings"
                checked={useRatings}
                onChange={draft.setUseRatings}
              />
              <p className="text-tiny text-neutral-400">
                Off by default. Users choose whether to share; it only changes their own account.
              </p>
            </div>
            {(kind === 'plex' || kind === 'subsonic') && (
              <div className="space-y-1">
                <TactileSwitch
                  id="ms-use-rating-issues"
                  name="use_rating_issues"
                  label="Turn low star ratings into issues"
                  checked={useRatingIssues}
                  onChange={draft.setUseRatingIssues}
                />
                <p className="text-tiny text-neutral-400">
                  {kind === 'plex'
                    ? "Checks each user's Plex star ratings every hour. A song rated at or below the limit shows up in Issues."
                    : 'Checks star ratings every hour for each user who saved their own login for this server. A song rated at or below the limit shows up in Issues.'}
                </p>
                {useRatingIssues && (
                  <div className="space-y-2 pt-2">
                    <div>
                      <label htmlFor="ms-rating-issue-max-stars" className="block text-tiny uppercase tracking-wider text-neutral-400 mb-1">
                        Flag songs rated
                      </label>
                      <select
                        id="ms-rating-issue-max-stars"
                        name="rating_issue_max_stars"
                        value={ratingIssueMaxStars}
                        onChange={(e) => draft.setRatingIssueMaxStars(Number(e.target.value))}
                        className="w-full h-9 px-3 bg-[#0a0a0a] border border-[#2a2a2a] rounded-[3px] text-compact text-white focus:outline-none focus:border-[#e5a00d]"
                      >
                        <option value={1}>1 star or less</option>
                        <option value={2}>2 stars or less</option>
                        <option value={3}>3 stars or less</option>
                        <option value={4}>4 stars or less</option>
                        <option value={5}>5 stars or less</option>
                      </select>
                    </div>
                    <div className="space-y-1">
                      <TactileSwitch
                        id="ms-rating-issue-existing"
                        name="rating_issue_existing"
                        label="Include songs already rated"
                        checked={ratingIssueExisting}
                        onChange={draft.setRatingIssueExisting}
                      />
                      <p className="text-tiny text-neutral-400">
                        Off: only ratings made from now on are flagged.
                      </p>
                    </div>
                    <div className="space-y-1">
                      <TactileSwitch
                        id="ms-rating-issue-albums"
                        name="rating_issue_albums"
                        label="Include album ratings"
                        checked={ratingIssueAlbums}
                        onChange={draft.setRatingIssueAlbums}
                      />
                      <p className="text-tiny text-neutral-400">
                        A whole album rated at or below the limit opens one issue for the album. Off by default: an album rating often means taste, not a bad copy.
                      </p>
                    </div>
                    <div className="space-y-1">
                      <TactileSwitch
                        id="ms-rating-issue-clear-on-fix"
                        name="rating_issue_clear_on_fix"
                        label="Clear the star when the issue is fixed"
                        checked={ratingIssueClearOnFix}
                        onChange={draft.setRatingIssueClearOnFix}
                      />
                      <p className="text-tiny text-neutral-400">
                        Removes the user&apos;s low rating {kind === 'plex' ? 'in Plex' : 'on this server'} once the issue is resolved, so the replaced song starts fresh.
                      </p>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          <ActionBar align="end" className="col-span-full pt-2">
            {editing && (
              <TapeDeckButton type="button" size="sm" onClick={draft.reset} icon={<X className="h-3.5 w-3.5" />}>
                Cancel
              </TapeDeckButton>
            )}
            <TapeDeckButton
              type="button"
              size="sm"
              disabled={isTestingDraft}
              onClick={() => void handleTestDraft()}
              icon={isTestingDraft ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
            >
              Test
            </TapeDeckButton>
            <TapeDeckButton
              type="submit"
              size="sm"
              variant="amber"
              disabled={isSaving}
              icon={editing ? <Save className="h-3.5 w-3.5" /> : <Plus className="h-3.5 w-3.5" />}
            >
              Save
            </TapeDeckButton>
          </ActionBar>
        </form>
      </MachinedCard>
    </div>
  );
};
