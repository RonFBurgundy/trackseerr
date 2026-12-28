import React, { useState, useEffect, useMemo } from 'react';
import {
  RefreshCw,
  Plus,
  Play,
  Trash2,
  FileText,
  Link as LinkIcon,
  Loader2,
  Headphones,
  AlertCircle,
  History,
  Sparkles,
  TrendingUp,
  FileUp,
  ListMusic,
  ChevronDown,
} from 'lucide-react';
import type { Schema } from '@/types/apiSchema';
import type { DiscoveryItem, DiscoveryStatus, Playlist, User } from '@/types/models';
import { parseTrackCount } from '@/lib/trackCount';
import { formatTimestamp } from '@/lib';
import type { ImportPlaylistPayload } from '@/services/playlistService';
import { setPlaylistServers } from '@/services/playlistService';
import type { MediaServerItem, MediaServerLinksGroup, MediaServerType } from '@/types/mediaServer';
import {
  TabStrip,
  ActionBar,
  TapeDeckButton,
  MachinedCard,
  ObsidianModal,
  TactileSwitch,
  StatusChip,
  OverflowMenu,
  ConfirmDialog,
  MonitorModeSelect,
  CassetteLoader,
  ToastBanner,
  type OverflowMenuItem,
} from '@/components/ui';
import { PlaylistTracksModal } from '@/components/playlists/PlaylistTracksModal';
import { PageFrame } from '@/components/layout';
import { LIST_MONITOR_MODES, PLAYLIST_MONITOR_MODE_HELP, type ListMonitorMode } from '@/types/importLists';

/** Album and artist modes add to the library without a quota, so the server only accepts them from admins. */
const NON_ADMIN_MONITOR_MODES: ReadonlyArray<ListMonitorMode> = ['track', 'none'];
/** Without the auto-request permission a playlist can only list its missing tracks. */
const LIST_ONLY_MODES: ReadonlyArray<ListMonitorMode> = ['none'];
import { PlexPlaylistsSection } from '@/components/plex';
import { ListeningPlaylistModal } from '@/components/listening';
import {
  MissingTracksModal,
  MatchOverridesModal,
  SmartCollectionModal,
  SmartCollectionCardActions,
  FeaturedChartsTab,
  M3uImportTab,
} from '@/components/playlists';
import { useMissingTracks } from '@/hooks/useMissingTracks';
import { useServerUserLinks } from '@/hooks/useServerUserLinks';
import { useToast } from '@/hooks/useToast';
import { useLibraryManager } from '@/hooks/useLibraryManager';
import { consumePendingImport, buildBookmarkletCode } from '@/services/bookmarkletImport';
import {
  AUTO_REQUEST_DENIED_REASON,
  LISTENING_PROVIDER_LABELS,
  isListeningService,
} from '@/types/listening';
import { errorMessage } from '@/services/apiClient';
import { isSmartCollection } from '@/types/smartCollections';

const PLAYLIST_SERVICE_LABELS: Readonly<Record<string, string>> = {
  spotify: 'Spotify',
  deezer: 'Deezer',
  youtube_music: 'YouTube Music',
};

const SMART_LIDARR_HINT = 'Smart collections need TrackSeerr as the library manager (Settings \u2192 Library)';
import type { AppRoute } from '@/hooks/useAppRoute';
import { TailoredMixesSection } from '@/components/mixes';
import { NoMediaServerNote, ServerPlaylistsSection } from '@/components/mediaServer';

export interface PlaylistsViewProps {
  /** Opens another page (used by the Mixes prompt that points to ListenBrainz setup). */
  onNavigate?: (route: AppRoute) => void;
  playlists: Playlist[];
  users: User[];
  playlistServers?: MediaServerItem[];
  enabledServers?: MediaServerItem[];
  currentUserId?: string;
  onSync: () => Promise<void>;
  onToggleTarget: (playlistId: number | string, userIds: string[]) => Promise<void>;
  onImport: (payload: ImportPlaylistPayload) => Promise<Schema<'PlaylistRecord'> | null>;
  onToggleActive?: (playlistId: number | string, active: boolean) => Promise<void>;
  onSetMonitorMode?: (playlist: Playlist, mode: ListMonitorMode) => Promise<void>;
  /** Admin or holder of the auto-request permission: may pick track mode and turn on auto-request. */
  canAutoRequest?: boolean;
  onSetAutoRequest?: (playlist: Playlist, autoRequest: boolean) => Promise<void>;
  /** Reload the playlists after one was created or synced. */
  onPlaylistsChanged?: () => Promise<void>;
  onDelete?: (playlistId: number | string) => Promise<void>;
  isLoading?: boolean;
  isAdmin?: boolean;
  /** False when no media server is connected: playlist push, Plex playlists and mixes are hidden. */
  hasMediaServer?: boolean;
  /** Which server receives playlists; Plex-only sections (Plex playlists) show for `plex` alone. */
  serverType?: MediaServerType;
  /** Name used in generic copy ("Plex", "Subsonic server", "Jellyfin server"). */
  serverLabel?: string;
  /** False when playlists can only go to one account (Subsonic): per-user sync targets are hidden. */
  canTargetUsers?: boolean;
  /** False when the server has no mixes (Subsonic): the Mixes section is hidden. */
  mixesEnabled?: boolean;
  /** Request a catalog song found through a playlist's Fix panel. */
  onRequestItem?: (item: DiscoveryItem) => Promise<DiscoveryStatus | void>;
  /** IDs of discovery items requested during this session. */
  requestedIds?: ReadonlyMap<string, DiscoveryStatus>;
}

interface TargetPillsProps {
  users: User[];
  playlist: Playlist;
  isAdmin: boolean;
  currentUserId?: string;
  onToggle: (userIdStr: string) => void;
}

const TargetPills: React.FC<TargetPillsProps> = ({
  users,
  playlist,
  isAdmin,
  currentUserId,
  onToggle,
}) => {
  return (
    <div className="flex flex-wrap gap-1.5">
      {users.map((u) => {
        const uIdStr = String(u.id);
        const isTarget = playlist.targets.includes(uIdStr);
        const canEdit = isAdmin || u.id === currentUserId;

        return (
          <button
            key={u.id}
            type="button"
            disabled={!canEdit}
            onClick={() => onToggle(uIdStr)}
            className={`target-pill px-2.5 py-1 rounded-[3px] text-xs font-mono transition-all ${
              isTarget
                ? 'bg-[#e5a00d]/20 border border-[#e5a00d] text-[#e5a00d]'
                : 'bg-[#121212] border border-[#222222] text-neutral-500 hover:text-neutral-300'
            } ${!canEdit ? 'cursor-default opacity-80' : 'cursor-pointer'}`}
          >
            {u.username}
          </button>
        );
      })}
    </div>
  );
};

interface SyncTargetsSectionProps {
  playlist: Playlist;
  users: User[];
  serverLinks: MediaServerLinksGroup[];
  isAdmin: boolean;
  currentUserId?: string;
  serverLabel: string;
  isOpen: boolean;
  onToggleOpen: () => void;
  onToggleTarget: (userIdStr: string) => void;
}

const SyncTargetsSection: React.FC<SyncTargetsSectionProps> = ({
  playlist,
  users,
  serverLinks,
  isAdmin,
  currentUserId,
  serverLabel,
  isOpen,
  onToggleOpen,
  onToggleTarget,
}) => {
  const assignedCount = users.filter((u) => playlist.targets.includes(String(u.id))).length;
  const containerId = `pl-targets-${playlist.id}`;
  const showByServer = isAdmin && serverLinks.length > 1;

  const renderPills = () => {
    if (!showByServer) {
      return (
        <TargetPills
          users={users}
          playlist={playlist}
          isAdmin={isAdmin}
          currentUserId={currentUserId}
          onToggle={onToggleTarget}
        />
      );
    }
    const usersById = new Map(users.map((u) => [String(u.id), u]));
    const linkedIds = new Set<string>();
    for (const group of serverLinks) {
      for (const lu of group.users) {
        linkedIds.add(lu.user_id);
      }
    }
    const otherUsers = users.filter((u) => !linkedIds.has(String(u.id)));
    return (
      <div className="space-y-2.5">
        {serverLinks.map((group) => {
          const groupUsers = group.users
            .map((lu) => usersById.get(lu.user_id))
            .filter((u): u is User => u !== undefined);
          return (
            <div key={group.server_id} className="space-y-1">
              <span className="block text-micro uppercase tracking-wider text-neutral-400 font-mono">
                {group.server_name}
              </span>
              {groupUsers.length > 0 ? (
                <TargetPills
                  users={groupUsers}
                  playlist={playlist}
                  isAdmin={isAdmin}
                  currentUserId={currentUserId}
                  onToggle={onToggleTarget}
                />
              ) : (
                <p className="text-tiny font-mono text-neutral-500">No linked users</p>
              )}
            </div>
          );
        })}
        {otherUsers.length > 0 && (
          <div className="space-y-1">
            <span className="block text-micro uppercase tracking-wider text-neutral-400 font-mono">
              Other users
            </span>
            <TargetPills
              users={otherUsers}
              playlist={playlist}
              isAdmin={isAdmin}
              currentUserId={currentUserId}
              onToggle={onToggleTarget}
            />
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="space-y-2 pt-3 border-t border-[#1f1f1f]">
      {users.length > 1 ? (
        <>
          <button
            type="button"
            aria-expanded={isOpen}
            aria-controls={containerId}
            onClick={onToggleOpen}
            className="w-full min-h-[44px] flex items-center justify-between text-left rounded-[3px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
          >
            <span className="text-micro uppercase tracking-wider text-neutral-400 font-mono">
              Sync Targets
            </span>
            <div className="flex items-center gap-1.5">
              <span className="text-tiny font-mono text-neutral-500">
                {assignedCount} of {users.length} users
              </span>
              <ChevronDown
                className={`h-4 w-4 text-neutral-400 transition-transform duration-150 ${
                  isOpen ? 'rotate-180' : ''
                }`}
              />
            </div>
          </button>
          {playlist.targets.length === 0 && (
            <p className="text-tiny font-mono text-[#e5a00d]">
              Not pushed to {serverLabel} — no users assigned
            </p>
          )}
          {isOpen && <div id={containerId}>{renderPills()}</div>}
        </>
      ) : (
        <>
          <span className="text-micro uppercase tracking-wider text-neutral-400 font-mono">
            Sync Targets
          </span>
          {playlist.targets.length === 0 && (
            <p className="text-tiny font-mono text-[#e5a00d]">
              Not pushed to {serverLabel} — no users assigned
            </p>
          )}
          {renderPills()}
        </>
      )}
    </div>
  );
};

interface ServerPillsProps {
  servers: MediaServerItem[];
  excludedServerIds: readonly string[];
  onToggle: (serverId: string) => void;
}

const ServerPills: React.FC<ServerPillsProps> = ({
  servers,
  excludedServerIds,
  onToggle,
}) => {
  return (
    <div className="flex flex-wrap gap-1.5">
      {servers.map((s) => {
        const isIncluded = !excludedServerIds.includes(s.id);
        return (
          <button
            key={s.id}
            type="button"
            onClick={() => onToggle(s.id)}
            className={`target-pill px-2.5 py-1 rounded-[3px] text-xs font-mono transition-all cursor-pointer ${
              isIncluded
                ? 'bg-[#e5a00d]/20 border border-[#e5a00d] text-[#e5a00d]'
                : 'bg-[#121212] border border-[#222222] text-neutral-500 hover:text-neutral-300'
            }`}
          >
            {s.name}
          </button>
        );
      })}
    </div>
  );
};

interface SyncServersSectionProps {
  playlist: Playlist;
  servers: MediaServerItem[];
  excludedServerIds: readonly string[];
  isOpen: boolean;
  onToggleOpen: () => void;
  onToggleServer: (serverId: string) => void;
}

const SyncServersSection: React.FC<SyncServersSectionProps> = ({
  playlist,
  servers,
  excludedServerIds,
  isOpen,
  onToggleOpen,
  onToggleServer,
}) => {
  const includedCount = servers.filter((s) => !excludedServerIds.includes(s.id)).length;
  const containerId = `pl-servers-${playlist.id}`;
  const serverNames = new Map(servers.map((s) => [s.id, s.name]));
  const serverStates = playlist.server_states ?? [];

  return (
    <div className="space-y-2 pt-3 border-t border-[#1f1f1f]">
      <button
        type="button"
        aria-expanded={isOpen}
        aria-controls={containerId}
        onClick={onToggleOpen}
        className="w-full min-h-[44px] flex items-center justify-between text-left rounded-[3px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
      >
        <span className="text-micro uppercase tracking-wider text-neutral-400 font-mono">
          Servers
        </span>
        <div className="flex items-center gap-1.5">
          <span className="text-tiny font-mono text-neutral-500">
            {includedCount} of {servers.length} servers
          </span>
          <ChevronDown
            className={`h-4 w-4 text-neutral-400 transition-transform duration-150 ${
              isOpen ? 'rotate-180' : ''
            }`}
          />
        </div>
      </button>
      {isOpen && (
        <div id={containerId} className="space-y-2">
          <ServerPills
            servers={servers}
            excludedServerIds={excludedServerIds}
            onToggle={onToggleServer}
          />
          {serverStates.length > 0 && (
            <div className="space-y-0.5">
              {serverStates.map((st) => {
                const name = serverNames.get(st.server_id) ?? st.server_id;
                const isSkipped = st.status === 'skipped';
                const isError =
                  !isSkipped && (st.status === 'error' || st.status === 'failed' || Boolean(st.error));
                const text = isSkipped
                  ? st.error
                    ? `${name}: skipped — ${st.error}`
                    : `${name}: skipped`
                  : isError
                    ? `${name}: failed — ${st.error || st.status}`
                    : `${name}: ${st.matched ?? 0} matched, ${st.missing ?? 0} missing`;
                return (
                  <p
                    key={st.server_id}
                    className={`text-tiny font-mono ${
                      isError ? 'text-[var(--status-error)]' : 'text-neutral-400'
                    }`}
                  >
                    {text}
                  </p>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
};

const SyncPlaylistsPanel: React.FC<PlaylistsViewProps> = ({
  playlists,
  users,
  playlistServers = [],
  currentUserId,
  onSync,
  onToggleTarget,
  onImport,
  onToggleActive,
  onSetMonitorMode,
  canAutoRequest = false,
  onSetAutoRequest,
  onPlaylistsChanged,
  onDelete,
  isLoading = false,
  isAdmin = false,
  hasMediaServer = true,
  serverLabel = 'Plex',
  canTargetUsers = true,
  onRequestItem,
  requestedIds,
}) => {
  const { toast, showToast } = useToast();
  const [isSmartModalOpen, setIsSmartModalOpen] = useState<boolean>(false);
  const [editingCollectionId, setEditingCollectionId] = useState<string | undefined>(undefined);
  const [isSyncing, setIsSyncing] = useState<boolean>(false);
  const [isImportModalOpen, setIsImportModalOpen] = useState<boolean>(false);
  const [importTab, setImportTab] = useState<
    'link' | 'featured' | 'paste' | 'm3u' | 'listening' | 'helper'
  >('link');
  const [isListeningModalOpen, setIsListeningModalOpen] = useState<boolean>(false);
  const [playlistName, setPlaylistName] = useState<string>('');
  const [playlistUrl, setPlaylistUrl] = useState<string>('');
  const [pastedTracks, setPastedTracks] = useState<string>('');
  const [isSubmittingImport, setIsSubmittingImport] = useState<boolean>(false);
  const [importError, setImportError] = useState<string | null>(null);
  const bookmarkletCode = buildBookmarkletCode();

  const libraryManager = useLibraryManager(Boolean(isAdmin));
  const lidarrMode = libraryManager.state?.mode === 'lidarr';
  const missingHook = useMissingTracks({ isAdmin });
  const serverLinksHook = useServerUserLinks(Boolean(isAdmin));
  const [selectedMissingPlaylistId, setSelectedMissingPlaylistId] = useState<string | null>(null);
  const [selectedMissingPlaylistName, setSelectedMissingPlaylistName] = useState<string>('');
  const [tracksModalPlaylist, setTracksModalPlaylist] = useState<{ id: string; name: string } | null>(null);
  const [confirmDeletePlaylist, setConfirmDeletePlaylist] = useState<{ id: string; name: string } | null>(null);
  const [isOverridesModalOpen, setIsOverridesModalOpen] = useState<boolean>(false);
  const [openTargets, setOpenTargets] = useState<ReadonlySet<string>>(new Set());
  const [openServers, setOpenServers] = useState<ReadonlySet<string>>(new Set());
  const [optimisticTargets, setOptimisticTargets] = useState<Record<string, string[]>>({});
  const [optimisticExcludes, setOptimisticExcludes] = useState<Record<string, string[]>>({});

  useEffect(() => {
    setOptimisticExcludes({});
  }, [playlists]);

  const selectedMissingTracks = useMemo(
    () => (selectedMissingPlaylistId ? missingHook.missingTracks.filter((t) => t.playlist_id === selectedMissingPlaylistId) : []),
    [missingHook.missingTracks, selectedMissingPlaylistId]
  );

  useEffect(() => {
    const pending = consumePendingImport();
    if (pending) {
      setImportTab('link');
      setIsImportModalOpen(true);
      if (pending.url) {
        setPlaylistUrl(pending.url);
        setImportError(null);
      } else if (pending.error) {
        setPlaylistUrl('');
        setImportError(pending.error);
      }
    }
  }, []);

  // Non-admins may only target themselves (the server rejects other users with 403).
  const targetUsers = isAdmin ? users : users.filter((u) => u.id === currentUserId);

  const handleSyncClick = async () => {
    setIsSyncing(true);
    try {
      await onSync();
    } finally {
      setIsSyncing(false);
    }
  };

  const handleTargetClick = async (playlist: Playlist, userIdStr: string) => {
    const plId = String(playlist.id);
    const existing = optimisticTargets[plId] ?? playlist.targets;
    const updated = existing.includes(userIdStr)
      ? existing.filter((id) => id !== userIdStr)
      : [...existing, userIdStr];
    setOptimisticTargets((prev) => ({ ...prev, [plId]: updated }));
    try {
      await onToggleTarget(playlist.id, updated);
      setOptimisticTargets((prev) => {
        if (prev[plId] !== updated) return prev;
        const next = { ...prev };
        delete next[plId];
        return next;
      });
    } catch (err: unknown) {
      setOptimisticTargets((prev) => {
        const next = { ...prev };
        delete next[plId];
        return next;
      });
      await onPlaylistsChanged?.();
      showToast(errorMessage(err, 'Could not update playlist users'), 'error');
    }
  };

  const handleServerClick = async (playlist: Playlist, serverId: string) => {
    const plId = String(playlist.id);
    const existing = optimisticExcludes[plId] ?? playlist.excluded_servers ?? [];
    const updated = existing.includes(serverId)
      ? existing.filter((id) => id !== serverId)
      : [...existing, serverId];
    setOptimisticExcludes((prev) => ({ ...prev, [plId]: updated }));
    try {
      await setPlaylistServers(playlist.id, updated);
      await onPlaylistsChanged?.();
    } catch (err: unknown) {
      setOptimisticExcludes((prev) => {
        const next = { ...prev };
        delete next[plId];
        return next;
      });
      await onPlaylistsChanged?.();
      showToast(errorMessage(err, 'Could not update playlist servers'), 'error');
    }
  };

  const openTracksForCreated = (created: Schema<'PlaylistRecord'> | null) => {
    if (created?.subscribed) {
      showToast('Added to your playlists (already synced by another user)');
    }
    if (created && parseTrackCount(created.tracks_json)) {
      setTracksModalPlaylist({ id: created.id, name: created.name });
    }
  };

  const handleImportSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (importTab === 'paste' && !playlistName.trim()) return;

    setIsSubmittingImport(true);
    try {
      if (importTab === 'link') {
        openTracksForCreated(await onImport({ source: 'link', url: playlistUrl.trim() }));
      } else {
        const tracks = pastedTracks
          .split('\n')
          .map((l) => l.trim())
          .filter(Boolean);
        await onImport({ source: 'tracks', name: playlistName.trim(), tracks });
      }
      setIsImportModalOpen(false);
      setPlaylistName('');
      setPlaylistUrl('');
      setPastedTracks('');
    } catch (err) {
      showToast(errorMessage(err, 'Could not add the playlist'), 'error');
    } finally {
      setIsSubmittingImport(false);
    }
  };

  return (
    <PageFrame
      bodyClassName="space-y-6"
      actions={
        <div className="flex items-center justify-between gap-2 min-w-0">
          <div className="tape-transport-bay p-1.5 flex items-center gap-1.5 shrink-0">
            {isAdmin && (
              <TapeDeckButton
                size="sm"
                variant="amber"
                onClick={handleSyncClick}
                disabled={isSyncing}
                aria-label={isSyncing ? 'Syncing playlists' : 'Sync playlists'}
                title="Sync playlists"
                collapseLabel
                icon={
                  isSyncing ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )
                }
              >
                {isSyncing ? 'Syncing...' : 'Sync Playlists'}
              </TapeDeckButton>
            )}

            {isAdmin && (
              <TapeDeckButton
                size="sm"
                onClick={() => {
                  setEditingCollectionId(undefined);
                  setIsSmartModalOpen(true);
                }}
                disabled={lidarrMode}
                aria-label={lidarrMode ? SMART_LIDARR_HINT : 'Create smart collection'}
                title={lidarrMode ? SMART_LIDARR_HINT : 'Create smart collection'}
                collapseLabel
                icon={<Sparkles className="h-3.5 w-3.5 text-[#e5a00d]" />}
              >
                Smart collection
              </TapeDeckButton>
            )}

            <TapeDeckButton
              size="sm"
              onClick={() => setIsImportModalOpen(true)}
              aria-label="Add playlist"
              title="Add playlist"
              collapseLabel
              icon={<Plus className="h-3.5 w-3.5" />}
            >
              Add Playlist
            </TapeDeckButton>

            {isAdmin && (
              <TapeDeckButton
                size="sm"
                onClick={() => {
                  void missingHook.loadOverrides();
                  setIsOverridesModalOpen(true);
                }}
                aria-label="Match Memory overrides"
                title="Match Memory overrides"
                collapseLabel
                icon={<History className="h-3.5 w-3.5 text-[#e5a00d]" />}
              >
                Match Memory
              </TapeDeckButton>
            )}
          </div>

          <div className="text-xs text-neutral-400 font-mono truncate">{playlists.length} Configured Playlists</div>
        </div>
      }
    >
      {toast && <ToastBanner message={toast.message} tone={toast.tone} />}

      {/* Loading state */}
      {isLoading && playlists.length === 0 && (
        <div className="py-16">
          <CassetteLoader size="md" />
        </div>
      )}

      {/* Playlists Grid */}
      {!isLoading && playlists.length === 0 && (
        <div className="text-center py-16 text-neutral-500 font-mono text-sm">
          No playlists configured yet. Click 'Add Playlist' to begin.
        </div>
      )}

      {playlists.length > 0 && (
        <div aria-label="Playlists" className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4 content-start">
          {playlists.map((pl) => {
            const missingCount = missingHook.missingCountByPlaylist[pl.id] || 0;
            const canDelete =
              (isAdmin || (currentUserId != null && String(pl.creator_id) === String(currentUserId))) &&
              Boolean(onDelete);
            const menuItems: OverflowMenuItem[] = [];
            if (isAdmin && missingCount > 0) {
              menuItems.push({
                key: 'missing',
                label: `Missing songs (${missingCount})`,
                icon: <AlertCircle className="h-3.5 w-3.5" />,
                onSelect: () => {
                  setSelectedMissingPlaylistId(pl.id);
                  setSelectedMissingPlaylistName(pl.name);
                },
              });
            }
            if (canDelete) {
              menuItems.push({
                key: 'delete',
                label: 'Delete playlist',
                icon: <Trash2 className="h-3.5 w-3.5" />,
                onSelect: () => setConfirmDeletePlaylist({ id: pl.id, name: pl.name }),
              });
            }

            return (
              <MachinedCard key={pl.id} className="p-3 sm:p-4 flex flex-col justify-between gap-4">
                <div>
                  <div className="flex items-start justify-between gap-2 mb-2">
                    <StatusChip tone="neutral">
                      {isSmartCollection(pl)
                        ? 'Smart collection'
                        : isListeningService(pl.service)
                        ? LISTENING_PROVIDER_LABELS[pl.service]
                        : PLAYLIST_SERVICE_LABELS[pl.service] || pl.service}
                    </StatusChip>
                    {onToggleActive && (
                      <div className="flex items-center gap-2">
                        {isSmartCollection(pl) && (
                          <StatusChip tone={pl.enabled ? 'info' : 'neutral'}>
                            {pl.enabled ? 'Auto-update' : 'One-time'}
                          </StatusChip>
                        )}
                        <TactileSwitch
                          checked={pl.enabled}
                          onChange={(val) => onToggleActive(pl.id, val)}
                          ariaLabel={
                            isSmartCollection(pl)
                              ? `Auto-update ${pl.name}`
                              : `Playlist ${pl.name} active`
                          }
                          title={isSmartCollection(pl) ? `Auto-update ${pl.name}` : undefined}
                        />
                      </div>
                    )}
                  </div>

                  <h4 className="font-bold text-sm sm:text-base text-white truncate" title={pl.name}>
                    {pl.name}
                  </h4>

                  <div className="flex items-center gap-3 text-xs text-neutral-400 font-mono mt-2">
                    <span>{pl.sync_status}</span>
                    {parseTrackCount(pl.tracks_json) !== null && (
                      <span>{`\u00b7 ${parseTrackCount(pl.tracks_json)} tracks`}</span>
                    )}
                    {isAdmin && missingCount > 0 && (
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedMissingPlaylistId(pl.id);
                          setSelectedMissingPlaylistName(pl.name);
                        }}
                        title={`View ${missingCount} missing track${missingCount === 1 ? '' : 's'}`}
                        className="focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] rounded-[3px]"
                      >
                        <StatusChip tone="attention">{missingCount} missing</StatusChip>
                      </button>
                    )}
                  </div>

                  {pl.last_synced_at && (
                    <p className="text-micro text-neutral-500 font-mono mt-1">
                      Last sync: {formatTimestamp(pl.last_synced_at)}
                    </p>
                  )}
                </div>

              {isListeningService(pl.service) ? (
                <div className="space-y-1.5 pt-3 border-t border-[#1f1f1f]">
                  {canAutoRequest && onSetAutoRequest ? (
                    <TactileSwitch
                      id={`pl-auto-${pl.id}`}
                      name={`auto-request-${pl.id}`}
                      label="Auto-request missing tracks"
                      checked={pl.auto_request}
                      onChange={(val) => void onSetAutoRequest(pl, val)}
                    />
                  ) : (
                    <p className="text-tiny font-mono text-neutral-500">
                      {pl.auto_request ? 'Auto-request is on, but you no longer have permission.' : AUTO_REQUEST_DENIED_REASON}
                    </p>
                  )}
                </div>
              ) : isSmartCollection(pl) ? null : (
                onSetMonitorMode && (
                  <div className="space-y-1.5 pt-3 border-t border-[#1f1f1f]">
                    <label
                      htmlFor={`pl-mode-${pl.id}`}
                      className="text-micro uppercase tracking-wider text-neutral-400 font-mono"
                    >
                      Monitor mode
                    </label>
                    <MonitorModeSelect
                      id={`pl-mode-${pl.id}`}
                      compact
                      allowedModes={isAdmin ? LIST_MONITOR_MODES : canAutoRequest ? NON_ADMIN_MONITOR_MODES : LIST_ONLY_MODES}
                      value={pl.monitor_mode}
                      onChange={(m) => void onSetMonitorMode(pl, m)}
                    />
                    <p className="text-tiny font-mono text-neutral-500">{PLAYLIST_MONITOR_MODE_HELP[pl.monitor_mode]}</p>
                    {!isAdmin && !canAutoRequest && (
                      <p className="text-tiny font-mono text-neutral-500">{AUTO_REQUEST_DENIED_REASON}</p>
                    )}
                  </div>
                )
              )}

              {/* Target Users Assignment: only meaningful when a media server receives the playlist */}
              {hasMediaServer && !canTargetUsers && (
                <p className="pt-3 border-t border-[#1f1f1f] text-tiny font-mono text-neutral-500">
                  Pushed to the configured {serverLabel} account.
                </p>
              )}
              {hasMediaServer && canTargetUsers && (
                <SyncTargetsSection
                  playlist={{ ...pl, targets: optimisticTargets[String(pl.id)] ?? pl.targets }}
                  users={targetUsers}
                  serverLinks={serverLinksHook.groups}
                  isAdmin={isAdmin}
                  currentUserId={currentUserId}
                  serverLabel={serverLabel}
                  isOpen={openTargets.has(String(pl.id))}
                  onToggleOpen={() => {
                    const plIdStr = String(pl.id);
                    setOpenTargets((prev) => {
                      const next = new Set(prev);
                      if (next.has(plIdStr)) {
                        next.delete(plIdStr);
                      } else {
                        next.add(plIdStr);
                      }
                      return next;
                    });
                  }}
                  onToggleTarget={(userIdStr) => handleTargetClick(pl, userIdStr)}
                />
              )}

              {hasMediaServer && isAdmin && playlistServers.length > 1 && (
                <SyncServersSection
                  playlist={pl}
                  servers={playlistServers}
                  excludedServerIds={optimisticExcludes[String(pl.id)] ?? pl.excluded_servers ?? []}
                  isOpen={openServers.has(String(pl.id))}
                  onToggleOpen={() => {
                    const plIdStr = String(pl.id);
                    setOpenServers((prev) => {
                      const next = new Set(prev);
                      if (next.has(plIdStr)) {
                        next.delete(plIdStr);
                      } else {
                        next.add(plIdStr);
                      }
                      return next;
                    });
                  }}
                  onToggleServer={(serverId) => void handleServerClick(pl, serverId)}
                />
              )}

                {/* Actions */}
                <div className="flex items-center justify-between pt-2 border-t border-[#1f1f1f]">
                  {isSmartCollection(pl) ? (
                    isAdmin ? (
                      <SmartCollectionCardActions
                        playlist={pl}
                        onEdit={(id) => {
                          setEditingCollectionId(id);
                          setIsSmartModalOpen(true);
                        }}
                        editDisabled={lidarrMode}
                        onPlaylistsChanged={onPlaylistsChanged ?? onSync}
                        onToast={showToast}
                      />
                    ) : (
                      <span />
                    )
                  ) : !isListeningService(pl.service) ? (
                    <TapeDeckButton
                      size="xs"
                      onClick={() => setTracksModalPlaylist({ id: pl.id, name: pl.name })}
                      icon={<ListMusic className="h-3.5 w-3.5" />}
                      title={`View the tracks in ${pl.name}`}
                    >
                      Tracks
                    </TapeDeckButton>
                  ) : (
                    <span />
                  )}
                  {menuItems.length > 0 && <OverflowMenu label={`Actions for ${pl.name}`} items={menuItems} />}
                </div>
              </MachinedCard>
            );
          })}
        </div>
      )}

      {/* Add / Import Playlist Modal */}
      <ObsidianModal
        isOpen={isImportModalOpen}
        onClose={() => setIsImportModalOpen(false)}
        title="Add Playlist"
        subtitle="Import music tracks from streaming playlists or text"
      >
        <div className="space-y-4">
          <TabStrip fill>
            <TapeDeckButton
              size="sm"
              active={importTab === 'link'}
              onClick={() => setImportTab('link')}
              icon={<LinkIcon className="h-3.5 w-3.5" />}
            >
              By Link
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              active={importTab === 'featured'}
              onClick={() => setImportTab('featured')}
              icon={<TrendingUp className="h-3.5 w-3.5" />}
            >
              Featured
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              active={importTab === 'paste'}
              onClick={() => setImportTab('paste')}
              icon={<FileText className="h-3.5 w-3.5" />}
            >
              Paste Tracks
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              active={importTab === 'm3u'}
              onClick={() => setImportTab('m3u')}
              icon={<FileUp className="h-3.5 w-3.5" />}
            >
              Upload .m3u
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              active={importTab === 'listening'}
              onClick={() => setImportTab('listening')}
              icon={<Headphones className="h-3.5 w-3.5" />}
            >
              My Listening
            </TapeDeckButton>
            <TapeDeckButton
              size="sm"
              active={importTab === 'helper'}
              onClick={() => setImportTab('helper')}
              icon={<Play className="h-3.5 w-3.5" />}
            >
              1-Click Helper
            </TapeDeckButton>
          </TabStrip>

          {importTab === 'featured' && (
            <FeaturedChartsTab
              enabled={importTab === 'featured'}
              onSubscribe={async (chart) => {
                openTracksForCreated(await onImport({ source: 'link', url: chart.url_or_id, service: chart.service }));
                setIsImportModalOpen(false);
              }}
            />
          )}

          {importTab === 'm3u' && (
            <M3uImportTab
              onSubmit={async (name, content) => {
                await onImport({ source: 'm3u', name, content });
                setIsImportModalOpen(false);
              }}
            />
          )}

          {importTab !== 'featured' && importTab !== 'm3u' && (
            <form onSubmit={handleImportSubmit} className="space-y-4">
            {importTab === 'paste' && (
              <div>
              <label
                htmlFor="import-playlist-name"
                className="block text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1"
              >
                Playlist Name
              </label>
              <input
                id="import-playlist-name"
                name="playlist-name"
                type="text"
                required
                value={playlistName}
                onChange={(e) => setPlaylistName(e.target.value)}
                placeholder="e.g. Synthwave Night Drive"
                className="w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d]"
              />
              </div>
            )}

            {importTab === 'link' && (
              <div className="space-y-2">
                {importError && (
                  <div
                    role="alert"
                    className="p-2.5 bg-red-950/40 border border-red-800/50 rounded-[3px] text-xs font-mono text-red-300"
                  >
                    {importError}
                  </div>
                )}
                <div>
                  <label
                    htmlFor="import-playlist-url"
                    className="block text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1"
                  >
                    Playlist URL (Spotify, Deezer or YouTube Music)
                  </label>
                  <input
                    id="import-playlist-url"
                    name="playlist-url"
                    type="url"
                    required
                    value={playlistUrl}
                    onChange={(e) => {
                      setPlaylistUrl(e.target.value);
                      if (importError) setImportError(null);
                    }}
                    placeholder="https://open.spotify.com/playlist/..., https://www.deezer.com/playlist/... or https://music.youtube.com/playlist?list=..."
                    className="w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white focus:outline-none focus:border-[#e5a00d]"
                  />
                  <p className="text-tiny text-neutral-500 font-mono mt-1">
                    Keyless Spotify: No Spotify API Key Needed!
                  </p>
                  <p className="text-tiny text-neutral-500 font-mono mt-1">
                    YouTube Music playlists must be Public or Unlisted (Share &rarr; set visibility). Liked Music and private playlists can&apos;t be read.
                  </p>
                </div>
              </div>
            )}

            {importTab === 'paste' && (
              <div>
                <label
                  htmlFor="import-playlist-tracks"
                  className="block text-xs uppercase font-mono tracking-wider text-neutral-300 mb-1"
                >
                  Tracks (one per line: Artist - Title)
                </label>
                <textarea
                  id="import-playlist-tracks"
                  name="playlist-tracks"
                  rows={6}
                  required
                  value={pastedTracks}
                  onChange={(e) => setPastedTracks(e.target.value)}
                  placeholder={`Kavinsky - Nightcall\nGunship - Tech Noir\nCarpenter Brut - Turbo Killer`}
                  className="w-full bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] px-3 py-2 text-sm text-white font-mono focus:outline-none focus:border-[#e5a00d]"
                />
              </div>
            )}

            {importTab === 'listening' && (
              <div className="p-3 bg-[#161616] border border-[#222222] rounded-[3px] space-y-3 text-xs text-neutral-300 font-mono">
                <p>
                  Build a playlist from your own Last.fm or ListenBrainz account: loved tracks, top tracks or
                  generated playlists such as Weekly Jams. Missing tracks are listed only unless you opt in to
                  requesting them.
                </p>
                <TapeDeckButton
                  size="sm"
                  variant="amber"
                  onClick={() => {
                    setIsImportModalOpen(false);
                    setIsListeningModalOpen(true);
                  }}
                  icon={<Headphones className="h-3.5 w-3.5" />}
                >
                  Choose From Listening
                </TapeDeckButton>
              </div>
            )}

            {importTab === 'helper' && (
              <div className="p-3 bg-[#161616] border border-[#222222] rounded-[3px] space-y-3 text-xs text-neutral-300 font-mono">
                <div>
                  <p className="font-bold text-[#e5a00d]">1-Click Browser Bookmarklet</p>
                  <p className="mt-1 text-neutral-400">
                    Drag this helper to your bookmarks toolbar to instantly export any playlist
                    from Spotify Web Player or Deezer directly into TrackSeerr with 1 click.
                  </p>
                </div>
                <div className="pt-1 pb-1">
                  <a
                    href={bookmarkletCode}
                    draggable
                    onClick={(e) => e.preventDefault()}
                    className="inline-flex items-center gap-2 px-3 py-2 rounded-[3px] bg-[#1f1f1f] border border-[#383838] border-b-[#111111] text-xs font-semibold uppercase tracking-wider text-white hover:text-[#e5a00d] cursor-grab active:cursor-grabbing shadow-[0_2px_0_#050505] transition-colors"
                    title="Drag this button to your browser bookmarks toolbar"
                  >
                    <Play className="h-3.5 w-3.5 text-[#e5a00d]" />
                    Send to TrackSeerr
                  </a>
                </div>
                <div className="space-y-1">
                  <p className="text-micro text-neutral-500 uppercase tracking-wider font-semibold">
                    Or copy bookmarklet URL:
                  </p>
                  <div className="p-2 bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] text-tiny select-all break-all text-neutral-300">
                    {bookmarkletCode}
                  </div>
                </div>
              </div>
            )}

            {importTab !== 'helper' && importTab !== 'listening' && (
              <ActionBar align="end" className="pt-2">
                <TapeDeckButton
                  type="submit"
                  variant="amber"
                  size="md"
                  disabled={isSubmittingImport}
                  icon={
                    isSubmittingImport ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <Plus className="h-4 w-4" />
                    )
                  }
                >
                  {isSubmittingImport ? 'Importing...' : 'Add Playlist'}
                </TapeDeckButton>
              </ActionBar>
            )}
          </form>
        )}
        </div>
      </ObsidianModal>

      <ListeningPlaylistModal
        isOpen={isListeningModalOpen}
        onClose={() => setIsListeningModalOpen(false)}
        canAutoRequest={canAutoRequest}
        onCreated={onPlaylistsChanged ?? onSync}
      />

      <SmartCollectionModal
        open={isSmartModalOpen}
        onClose={() => {
          setIsSmartModalOpen(false);
          setEditingCollectionId(undefined);
        }}
        onSaved={onPlaylistsChanged ?? onSync}
        collectionId={editingCollectionId}
        users={users}
        currentUserId={currentUserId}
        canTargetUsers={canTargetUsers}
        serverLabel={serverLabel}
      />

      <PlaylistTracksModal
        isOpen={tracksModalPlaylist !== null}
        onClose={() => setTracksModalPlaylist(null)}
        playlistId={tracksModalPlaylist?.id ?? null}
        playlistName={tracksModalPlaylist?.name ?? ''}
        isAdmin={isAdmin}
        requestedIds={requestedIds}
        onToast={showToast}
        onTracksChanged={() => {
          void missingHook.reload();
        }}
        onRequest={
          onRequestItem ??
          (async () => {
            throw new Error('Requesting is not available here');
          })
        }
        onOpenMissing={
          isAdmin
            ? () => {
                if (!tracksModalPlaylist) return;
                setSelectedMissingPlaylistId(tracksModalPlaylist.id);
                setSelectedMissingPlaylistName(tracksModalPlaylist.name);
                setTracksModalPlaylist(null);
              }
            : undefined
        }
      />

      <MissingTracksModal
        isOpen={selectedMissingPlaylistId !== null}
        onClose={() => setSelectedMissingPlaylistId(null)}
        playlistName={selectedMissingPlaylistName}
        tracks={selectedMissingTracks}
        onSearch={missingHook.searchTracks}
        onMatch={missingHook.matchTrack}
        onOpenOverrides={() => {
          void missingHook.loadOverrides();
          setIsOverridesModalOpen(true);
        }}
        overridesCount={missingHook.overrides.length}
        isAdmin={isAdmin}
        lidarrMode={lidarrMode}
        onRefresh={() => void missingHook.reload()}
        onToast={showToast}
      />

      <MatchOverridesModal
        isOpen={isOverridesModalOpen}
        onClose={() => setIsOverridesModalOpen(false)}
        overrides={missingHook.overrides}
        loading={missingHook.loadingOverrides}
        onDelete={missingHook.deleteOverride}
        onReload={missingHook.loadOverrides}
      />

      <ConfirmDialog
        isOpen={confirmDeletePlaylist !== null}
        title={confirmDeletePlaylist ? `Delete ${confirmDeletePlaylist.name}?` : 'Delete playlist?'}
        confirmLabel="Delete"
        onConfirm={() => {
          if (confirmDeletePlaylist && onDelete) onDelete(confirmDeletePlaylist.id);
          setConfirmDeletePlaylist(null);
        }}
        onCancel={() => setConfirmDeletePlaylist(null)}
      >
        The playlist is removed from TrackSeerr. Songs already in your library stay.
      </ConfirmDialog>
    </PageFrame>
  );
};

type PlaylistsSection = 'sync' | 'plex' | 'mixes' | `server:${string}`;

export const PlaylistsView: React.FC<PlaylistsViewProps> = (props) => {
  const [requestedSection, setSection] = useState<PlaylistsSection>('sync');
  const hasMediaServer = props.hasMediaServer ?? true;
  const isAdmin = props.isAdmin ?? false;
  const enabledServers = props.enabledServers ?? [];
  // Plex playlists and mixes only exist with a media server; never leave a hidden section selected.
  const serverType = props.serverType ?? 'plex';
  const showPlexSection =
    enabledServers.length > 0 ? enabledServers.some((s) => s.kind === 'plex' && s.is_login) : serverType === 'plex';
  const showMixes = props.mixesEnabled ?? true;
  const adoptableServers = isAdmin
    ? enabledServers.filter(
        (s) => s.kind === 'subsonic' || s.kind === 'jellyfin' || (s.kind === 'plex' && !s.is_login)
      )
    : [];
  const activeServer = adoptableServers.find((s) => `server:${s.id}` === requestedSection);
  const visible = (s: PlaylistsSection): boolean =>
    s === 'sync' || (s === 'plex' ? showPlexSection : s === 'mixes' ? showMixes : activeServer !== undefined);
  const section: PlaylistsSection = hasMediaServer && visible(requestedSection) ? requestedSection : 'sync';

  return (
    <PageFrame
      scroll={section !== 'sync'}
      bodyClassName="space-y-6"
      nav={
      hasMediaServer ? (
        <TabStrip fill>
          <TapeDeckButton size="sm" active={section === 'sync'} onClick={() => setSection('sync')}>
            Sync
          </TapeDeckButton>
          {showPlexSection && (
            <TapeDeckButton size="sm" active={section === 'plex'} onClick={() => setSection('plex')}>
              Plex
            </TapeDeckButton>
          )}
          {adoptableServers.map((srv) => {
            const key: PlaylistsSection = `server:${srv.id}`;
            return (
              <TapeDeckButton key={srv.id} size="sm" active={section === key} onClick={() => setSection(key)}>
                {srv.name}
              </TapeDeckButton>
            );
          })}
          {showMixes && (
            <TapeDeckButton size="sm" active={section === 'mixes'} onClick={() => setSection('mixes')}>
              Mixes
            </TapeDeckButton>
          )}
        </TabStrip>
      ) : (
        <NoMediaServerNote />
      )
      }
    >
      {section === 'sync' && <SyncPlaylistsPanel {...props} hasMediaServer={hasMediaServer} />}
      {section === 'plex' && <PlexPlaylistsSection isAdmin={isAdmin} />}
      {activeServer && section === `server:${activeServer.id}` && (
        <ServerPlaylistsSection
          key={activeServer.id}
          serverId={activeServer.id}
          serverName={activeServer.name}
          kind={activeServer.kind}
          users={props.users}
        />
      )}
      {section === 'mixes' && <TailoredMixesSection isAdmin={isAdmin} onNavigate={props.onNavigate} />}
    </PageFrame>
  );
};
