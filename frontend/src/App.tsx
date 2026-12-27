import React, { useState, useEffect, useCallback, useMemo, useRef, lazy, Suspense } from 'react';
import { Loader2, LogIn } from 'lucide-react';
import type { ArtistDiscographyAlbum, DiscoveryItem, DiscoveryStatus, Playlist, RequestItemOptions, User } from '@/types/models';
import type { ListMonitorMode } from '@/types/importLists';
import {
  useAuth,
  useDiscovery,
  useRequests,
  toRequestForeignId,
  useIssues,
  useIssueCounts,
  useUserNotifications,
  useLibrary,
  useLibraryHealthCount,
  useAccount,
  useCanAutoRequestPlaylists,
  useLocalLogin,
  useDeploymentIdentity,
  useMediaServer,
  usePlaylistServers,
  useStartupStatus,
  useAppRoute,
  useSearchShortcut,
  useSettingHighlight,
  defaultRoute,
  settingsRouteFor,
  RefreshContext,
  useRefreshRegistry,
  usePullToRefresh,
  useUpdateCheck,
  useMbReturn,
  useMediaQuery,
  useNavDeckPref,
  useSystemActivity,
} from '@/hooks';
import type { AppRoute, MainTab, NavigateOptions } from '@/hooks';
import {
  Header,
  NavHub,
  PageFrame,
  PullRefreshIndicator,
  RefreshBinding,
  gateRoute,
  routesEqual,
  ObsidianModal,
  TapeDeckButton,
  MachinedCard,
  InvitePage,
  LocalLoginForm,
  CassetteLoader,
  PageLoader,
  StartupScreen,
  WhatsNewModal,
  NotificationInboxModal,
  ToastBanner,
} from '@/components';
import {
  getPlaylists,
  toggleUserTarget,
  togglePlaylistActive,
  updatePlaylistSettings,
  deletePlaylist,
  triggerSync,
  importPlaylist,
  type ImportPlaylistPayload,
} from '@/services/playlistService';
import { apiRequest } from '@/services/apiClient';
import { setPlaylistAutoRequest } from '@/services/listeningService';
import { createDiscographyRequest, MAX_BATCH_ITEMS } from '@/services/requestService';
import { peekPendingImport } from '@/services/bookmarkletImport';

const loadDiscoverView = () => import('@/components/views/DiscoverView').then((m) => ({ default: m.DiscoverView }));
const loadRequestsView = () => import('@/components/views/RequestsView').then((m) => ({ default: m.RequestsView }));
const loadLibraryView = () => import('@/components/views/LibraryView').then((m) => ({ default: m.LibraryView }));
const loadPlaylistsView = () => import('@/components/views/PlaylistsView').then((m) => ({ default: m.PlaylistsView }));
const loadActivityView = () => import('@/components/views/ActivityView').then((m) => ({ default: m.ActivityView }));
const loadWantedView = () => import('@/components/views/WantedView').then((m) => ({ default: m.WantedView }));
const loadSettingsView = () => import('@/components/views/SettingsView').then((m) => ({ default: m.SettingsView }));

const VIEW_LOADERS = [
  loadDiscoverView,
  loadRequestsView,
  loadLibraryView,
  loadPlaylistsView,
  loadActivityView,
  loadWantedView,
  loadSettingsView,
] as const;

const DiscoverView = lazy(loadDiscoverView);
const RequestsView = lazy(loadRequestsView);
const LibraryView = lazy(loadLibraryView);
const PlaylistsView = lazy(loadPlaylistsView);
const ActivityView = lazy(loadActivityView);
const WantedView = lazy(loadWantedView);
const SettingsView = lazy(loadSettingsView);

/** Manual path routing: only /invite/:token is a distinct page; everything else is the SPA shell. */
export function parseInviteToken(pathname: string): string | null {
  const match = /^\/invite\/([^/]+)\/?$/.exec(pathname);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch (err: unknown) {
    if (err instanceof URIError) return null;
    throw err;
  }
}

function requestStatusToDiscovery(status: string | null | undefined): DiscoveryStatus {
  if (status === 'processing' || status === 'approved') return 'processing';
  if (status === 'available') return 'available';
  if (status === 'pending') return 'pending';
  return 'requested';
}

function normalizeTitleKey(title: string | null | undefined): string {
  return (title ?? '').trim().toLowerCase().replace(/\s+/g, ' ');
}

const MainApp: React.FC = () => {
  const auth = useAuth();
  const identity = useDeploymentIdentity(auth.tier, auth.isAuthenticated);
  const mediaServer = useMediaServer();
  const accountHook = useAccount(auth.isAuthenticated);
  const canAutoRequestPlaylists = useCanAutoRequestPlaylists(auth.isAuthenticated);
  const localLogin = useLocalLogin({ onSignedIn: auth.completeLocalSignIn });
  const [showLocalLogin, setShowLocalLogin] = useState<boolean>(false);
  // Mandatory MFA enrollment: the server returns 403 for everything but /api/account*,
  // so confine the UI to Settings -> Account until it is done.
  const mfaEnrollmentRequired =
    auth.isAuthenticated &&
    (auth.mfaEnrollmentRequired ||
      Boolean(
        accountHook.account &&
          accountHook.account.auth_type === 'local' &&
          accountHook.account.mfa_required &&
          !accountHook.account.mfa_enabled
      ));
  const discovery = useDiscovery(auth.isAuthenticated);
  // Optimistic request statuses keyed by discovery item id; cleared when rejected, deleted, or superseded by server data.
  const [requestStatuses, setRequestStatuses] = useState<Map<string, DiscoveryStatus>>(new Map());
  const requestItemIdsRef = useRef<Map<string, string>>(new Map());
  const clearRequestStatus = useCallback((requestId: string, foreignId: string | null) => {
    const mappedItemId = requestItemIdsRef.current.get(requestId);
    if (mappedItemId) {
      requestItemIdsRef.current.delete(requestId);
    }
    setRequestStatuses((prev) => {
      const hasMapped = mappedItemId !== undefined && prev.has(mappedItemId);
      const hasForeign = foreignId !== null && prev.has(foreignId);
      const hasReq = prev.has(requestId);
      if (!hasMapped && !hasForeign && !hasReq) return prev;
      const next = new Map(prev);
      if (mappedItemId) next.delete(mappedItemId);
      if (foreignId) next.delete(foreignId);
      next.delete(requestId);
      return next;
    });
  }, []);
  const dropRequestStatuses = useCallback((ids: readonly string[]) => {
    if (ids.length === 0) return;
    setRequestStatuses((prev) => {
      let changed = false;
      for (const id of ids) {
        if (prev.has(id)) {
          changed = true;
          break;
        }
      }
      if (!changed) return prev;
      const next = new Map(prev);
      for (const id of ids) {
        next.delete(id);
      }
      return next;
    });
  }, []);
  useEffect(() => {
    if (discovery.items.length > 0) {
      dropRequestStatuses(discovery.items.map((item) => item.id));
    }
  }, [discovery.items, dropRequestStatuses]);
  const requestsHook = useRequests(auth.isAuthenticated, { onCleared: clearRequestStatus });
  const issuesHook = useIssues(auth.user?.id, auth.isAuthenticated);
  const issueCounts = useIssueCounts(auth.isAuthenticated && !mfaEnrollmentRequired, auth.canUseAdminUi);
  const userNotifications = useUserNotifications(auth.isAuthenticated && !mfaEnrollmentRequired);
  const libraryHook = useLibrary(auth.canUseAdminUi);
  const reviewHealth = useLibraryHealthCount(auth.canUseAdminUi);
  const updateCheck = useUpdateCheck(auth.canUseAdminUi && !mfaEnrollmentRequired);

  const { route, navigate, navigateUp } = useAppRoute();
  useSearchShortcut();
  // Gate the requested location: MFA enrollment confines to Settings > Account, admin-only tabs fall back to
  // Discover, and hidden settings pages fall back to the first visible one.
  const activeRoute: AppRoute = useMemo(
    () => gateRoute(route, { isAdmin: auth.canUseAdminUi, mfaEnrollmentRequired }),
    [route, auth.canUseAdminUi, mfaEnrollmentRequired]
  );
  const activeTab: MainTab = activeRoute.tab;
  const [isAuthModalOpen, setIsAuthModalOpen] = useState<boolean>(false);
  const [isInboxOpen, setIsInboxOpen] = useState<boolean>(false);
  const [isMenuOpen, setIsMenuOpen] = useState<boolean>(false);
  const closeMenu = useCallback(() => setIsMenuOpen(false), []);
  const isDesktopXl = useMediaQuery('(min-width: 1280px)');
  const navDeck = useNavDeckPref();
  const isDeckPinned = isDesktopXl && auth.isAuthenticated && !auth.isLoading;
  const activityEnabled = auth.canUseAdminUi && !mfaEnrollmentRequired;
  const systemActivity = useSystemActivity(activityEnabled && auth.isAuthenticated);

  useEffect(() => {
    if (isDeckPinned) setIsMenuOpen(false);
  }, [isDeckPinned]);
  const mainRef = useRef<HTMLElement | null>(null);
  const { highlight } = useSettingHighlight();
  const refreshRegistry = useRefreshRegistry();
  const pull = usePullToRefresh({
    rootRef: mainRef,
    enabled: auth.isAuthenticated,
    onRefresh: async () => {
      // A view that registered nothing gets a full reload.
      if (!(await refreshRegistry.run())) window.location.reload();
    },
  });

  // Playlists & users data
  const [playlists, setPlaylists] = useState<Playlist[]>([]);
  const [users, setUsers] = useState<User[]>([]);
  const [isPlaylistsLoading, setIsPlaylistsLoading] = useState<boolean>(false);
  const { playlistServers, enabledServers } = usePlaylistServers(auth.canUseAdminUi);

  const loadPlaylistsAndUsers = useCallback(async () => {
    setIsPlaylistsLoading(true);
    try {
      // /api/users (list) is admin-only; non-admins only ever see themselves as a target.
      const [plData, usrData] = await Promise.all([
        getPlaylists().catch(() => []),
        auth.canUseAdminUi
          ? apiRequest<User[]>('/api/users').catch(() => [] as User[])
          : Promise.resolve(auth.user ? [auth.user] : ([] as User[])),
      ]);
      setPlaylists(plData);
      setUsers(usrData);
    } finally {
      setIsPlaylistsLoading(false);
    }
  }, [auth.canUseAdminUi, auth.user]);

  const handleNavigate = useCallback(
    (next: AppRoute, options?: NavigateOptions) => {
      navigate(next, options);
      // main never scrolls; the page body inside it does.
      if (!options?.replace) {
        mainRef.current?.querySelector<HTMLElement>('[data-page-body]')?.scrollTo({ top: 0, behavior: 'smooth' });
      }
    },
    [navigate]
  );

  const mbReturn = useMbReturn({
    enabled: auth.isAuthenticated && auth.canUseAdminUi,
    onNavigate: handleNavigate,
  });

  useEffect(() => {
    if (auth.isAuthenticated) {
      setIsAuthModalOpen(false);
      loadPlaylistsAndUsers();
      if (peekPendingImport()) {
        handleNavigate({ tab: 'playlists' }, { replace: true });
      }
    }
  }, [auth.isAuthenticated, loadPlaylistsAndUsers, handleNavigate]);

  // Warms the other pages so switching tabs never waits on the network.
  useEffect(() => {
    if (!auth.isAuthenticated) return;
    const preload = () => {
      VIEW_LOADERS.forEach((load) => void load());
    };
    const idleWindow = window as Window & {
      requestIdleCallback?: (cb: () => void) => number;
      cancelIdleCallback?: (id: number) => void;
    };
    if (typeof idleWindow.requestIdleCallback === 'function' && typeof idleWindow.cancelIdleCallback === 'function') {
      const handle = idleWindow.requestIdleCallback(preload);
      return () => {
        idleWindow.cancelIdleCallback?.(handle);
      };
    }
    const timer = window.setTimeout(preload, 1500);
    return () => window.clearTimeout(timer);
  }, [auth.isAuthenticated]);

  // Header keys jump to a tab's landing page; the tab already open keeps its sub-page.
  const handleTabChange = (tab: MainTab) => {
    if (tab !== activeTab) handleNavigate(defaultRoute(tab));
  };

  // Persist the gated location once signed in, so the URL always names the page actually shown.
  useEffect(() => {
    if (auth.isAuthenticated && !routesEqual(activeRoute, route)) navigate(activeRoute, { replace: true });
  }, [auth.isAuthenticated, activeRoute, route, navigate]);

  // Request an item from discovery
  const handleRequestItem = async (item: DiscoveryItem, options?: RequestItemOptions): Promise<DiscoveryStatus> => {
    const created = await requestsHook.submitRequest({
      id: item.id,
      release_date: item.release_date ?? undefined,
      title: item.title,
      artist: item.artist ?? '',
      album: item.album ?? undefined,
      cover_url: item.cover_url ?? undefined,
      type: item.type,
      collecting: options?.collecting,
    });
    if (created?.id) {
      requestItemIdsRef.current.set(created.id, item.id);
    }
    const nextStatus: DiscoveryStatus = options?.collecting ? 'collecting' : requestStatusToDiscovery(created?.status);
    setRequestStatuses((prev) => {
      const next = new Map(prev);
      next.set(item.id, nextStatus);
      return next;
    });
    void accountHook.refresh();
    return nextStatus;
  };

  // Discography batch: the albums fill one discography quota unit.
  const handleRequestDiscography = async (artist: string, albums: ArtistDiscographyAlbum[]) => {
    const batch = albums.slice(0, MAX_BATCH_ITEMS);
    const result = await createDiscographyRequest({
      kind: 'discography',
      artist,
      requests: batch.map((a) => ({
        item_type: 'album' as const,
        title: a.title,
        artist: a.artist || artist,
        album: a.title,
        cover_url: a.cover_url,
        release_date: a.release_date,
        foreign_id: toRequestForeignId(a.id),
      })),
    });
    const recByForeignId = new Map<string, (typeof result.created)[number]>();
    const recByTitle = new Map<string, (typeof result.created)[number]>();
    for (const rec of result.created) {
      if (rec.foreign_id && !recByForeignId.has(rec.foreign_id)) {
        recByForeignId.set(rec.foreign_id, rec);
      }
      const titleKey = normalizeTitleKey(rec.title);
      if (titleKey && !recByTitle.has(titleKey)) {
        recByTitle.set(titleKey, rec);
      }
    }
    setRequestStatuses((prev) => {
      const next = new Map(prev);
      for (const a of batch) {
        const fid = toRequestForeignId(a.id);
        const matched =
          (fid ? recByForeignId.get(fid) : undefined) ?? recByTitle.get(normalizeTitleKey(a.title));
        if (!matched) continue;
        if (matched.id) {
          requestItemIdsRef.current.set(matched.id, a.id);
        }
        next.set(a.id, requestStatusToDiscovery(matched.status));
      }
      return next;
    });
    void requestsHook.refresh();
    void accountHook.refresh();
  };

  const handleSyncPlaylists = async () => {
    await triggerSync();
    await loadPlaylistsAndUsers();
  };

  const handleToggleTarget = async (playlistId: number | string, userIds: string[]) => {
    await toggleUserTarget(playlistId, userIds);
    await loadPlaylistsAndUsers();
  };

  const handleTogglePlaylistActive = async (playlistId: number | string, isEnabled: boolean) => {
    await togglePlaylistActive(playlistId, isEnabled);
    await loadPlaylistsAndUsers();
  };

  const handleSetPlaylistMonitorMode = async (playlist: Playlist, mode: ListMonitorMode) => {
    await updatePlaylistSettings(playlist.id, { enabled: playlist.enabled, monitor_mode: mode });
    await loadPlaylistsAndUsers();
  };

  const handleSetPlaylistAutoRequest = async (playlist: Playlist, autoRequest: boolean) => {
    await setPlaylistAutoRequest(playlist.id, autoRequest);
    await loadPlaylistsAndUsers();
  };

  const handleDeletePlaylist = async (playlistId: number | string) => {
    await deletePlaylist(playlistId);
    await loadPlaylistsAndUsers();
  };

  const handleImportPlaylist = async (payload: ImportPlaylistPayload) => {
    const created = await importPlaylist(payload);
    await loadPlaylistsAndUsers();
    return created;
  };

  return (
    <RefreshContext.Provider value={refreshRegistry}>
    <div
      className={`h-screen w-screen flex ${isDeckPinned ? 'flex-row' : 'flex-col'} overflow-hidden bg-[#0a0a0a] text-white selection:bg-[#e5a00d] selection:text-black`}
      style={{ height: '100dvh' }}
    >
      {/* Hub navigator: pinned left column at xl+ when signed in, modal drawer below xl */}
      <NavHub
        pinned={isDeckPinned}
        collapsed={navDeck.collapsed}
        onToggleCollapsed={navDeck.toggleCollapsed}
        isOpen={isMenuOpen}
        onClose={closeMenu}
        route={activeRoute}
        onNavigate={handleNavigate}
        user={auth.user}
        quota={requestsHook.quota}
        isAdmin={auth.canUseAdminUi}
        mfaEnrollmentRequired={mfaEnrollmentRequired}
        reviewCount={reviewHealth.count}
        issuesOpenCount={issueCounts.open}
        issuesUnreadCount={issueCounts.unread}
        unreadNotificationsCount={userNotifications.unreadCount}
        onOpenInbox={() => setIsInboxOpen(true)}
        tier={identity.tier}
        onLogout={auth.logout}
        onHighlight={highlight}
        updateAvailable={updateCheck.updateAvailable}
        activity={systemActivity}
        activityEnabled={activityEnabled}
        onOpenTasks={() => handleNavigate(settingsRouteFor('system', 'tasks'))}
      />

      <div className="flex flex-col flex-1 min-w-0 min-h-0 overflow-hidden">
      {/* Sticky Header with integrated navigation */}
      <Header
        user={auth.user}
        quota={requestsHook.quota}
        activeTab={activeTab}
        onTabChange={handleTabChange}
        isAdmin={auth.canUseAdminUi}
        reviewCount={reviewHealth.count}
        issuesOpenCount={issueCounts.open}
        issuesUnreadCount={issueCounts.unread}
        unreadNotificationsCount={userNotifications.unreadCount}
        onOpenInbox={() => setIsInboxOpen(true)}
        tier={identity.tier}
        activityEnabled={activityEnabled}
        activity={systemActivity}
        onOpenTasks={() => handleNavigate(settingsRouteFor('system', 'tasks'))}
        onLogin={() => {
          if (mediaServer.isPlex) setIsAuthModalOpen(true);
          else setShowLocalLogin(true);
        }}
        onLogout={auth.logout}
        isMenuOpen={isMenuOpen}
        onToggleMenu={() => {
          if (!isDeckPinned) setIsMenuOpen((prev) => !prev);
        }}
        updateAvailable={updateCheck.updateAvailable}
      />

      {/* Main Content Area - Locked scrolling inside container */}
      <main
        ref={mainRef}
        className="relative flex flex-col flex-1 min-h-0 overflow-hidden pt-4"
        // Bottom room: the safe-area inset. Lists size to this edge.
        style={{ paddingBottom: 'calc(1rem + env(safe-area-inset-bottom, 0px))' }}
      >
        <PullRefreshIndicator {...pull} />
        {auth.isLoading ? (
          <PageFrame className="max-w-7xl xl:max-w-[1600px] mx-auto w-full px-3 sm:px-6 xl:pl-4" bodyClassName="flex">
            <div className="m-auto py-8">
              <CassetteLoader size="lg" />
            </div>
          </PageFrame>
        ) : !auth.isAuthenticated ? (
          /* Landing Hero for Unauthenticated Visitors */
          <PageFrame className="max-w-7xl xl:max-w-[1600px] mx-auto w-full px-3 sm:px-6 xl:pl-4" bodyClassName="flex">
          <div className="m-auto p-4 relative flex items-center justify-center w-full">
            <div className="absolute w-72 h-72 bg-[#e5a00d]/10 rounded-full blur-3xl pointer-events-none" />
            <MachinedCard className="max-w-md w-full p-8 text-center space-y-6 border-[#262626] bg-[#121212] relative z-10 shadow-2xl">
              <div className="w-20 h-20 rounded-[4px] bg-[#141414] border border-[#262626] flex items-center justify-center mx-auto shadow-xl">
                <img
                  src="/trackseerr-logo.svg"
                  alt="TrackSeerr"
                  className="w-16 h-16 object-contain"
                  onError={(e) => {
                    (e.currentTarget as HTMLImageElement).src = '/static/trackseerr-logo.svg';
                  }}
                />
              </div>
              <div className="space-y-1">
                <h2 className="text-2xl font-black tracking-tight text-white uppercase font-mono">
                  Track<span className="text-[#e5a00d]">Seerr</span>
                  {identity.isGateway && ' Requests'}
                </h2>
                <p className="text-neutral-400 text-xs font-mono">
                  {identity.isGateway ? 'Music Requests' : 'Music Discovery & Request Suite'}
                </p>
              </div>

              {auth.authError && (
                <div className="p-3 bg-red-950/40 border border-red-800 text-xs text-red-300 font-mono rounded-[4px]">
                  {auth.authError}
                </div>
              )}

              <div className="space-y-3 pt-2">
                {!mediaServer.isLoaded ? (
                  <PageLoader size="sm" />
                ) : !mediaServer.isPlex ? (
                  /* No Plex (none, or a Subsonic server): there is no Plex to sign in with, local accounts only. */
                  <LocalLoginForm login={localLogin} />
                ) : (
                  <>
                    {auth.isAuthenticating ? (
                      <div className="space-y-3">
                        <div className="flex items-center justify-center gap-2 text-xs font-mono text-[#e5a00d]">
                          <Loader2 className="h-4 w-4 animate-spin" />
                          <span>Connecting to Plex...</span>
                        </div>
                        <p className="text-tiny text-neutral-400 font-mono">
                          {auth.plexAuthPhase === 'popup' &&
                            'Popup window opened. Complete sign-in in the Plex window.'}
                          {auth.plexAuthPhase === 'redirecting' &&
                            'Finishing Plex sign-in. Redirecting to Plex...'}
                          {auth.plexAuthPhase === 'starting' && 'Contacting Plex...'}
                          {auth.plexAuthPhase === 'blocked' &&
                            'Your browser blocked the sign-in popup. Tap the button below to open Plex sign-in.'}
                        </p>
                        {auth.plexAuthPhase === 'blocked' && auth.plexAuthUrl && (
                          <a
                            href={auth.plexAuthUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="tape-deck-btn flex min-h-[36px] w-full items-center justify-center rounded-[3px] px-4 text-xs sm:min-h-[38px]"
                          >
                            Open Plex Sign-In
                          </a>
                        )}
                        <TapeDeckButton
                          size="md"
                          variant="default"
                          onClick={auth.cancelLogin}
                          className="w-full"
                        >
                          Cancel Sign In
                        </TapeDeckButton>
                      </div>
                    ) : (
                      <>
                        <TapeDeckButton
                          size="lg"
                          variant="amber"
                          onClick={auth.loginWithPlex}
                          icon={<LogIn className="h-5 w-5" />}
                          className="w-full"
                        >
                          Sign In with Plex
                        </TapeDeckButton>
                        <div className="flex items-center gap-3 text-micro font-mono uppercase text-[var(--text-muted)]">
                          <span className="h-px flex-1 bg-[var(--border-default)]" />
                          or
                          <span className="h-px flex-1 bg-[var(--border-default)]" />
                        </div>
                        {showLocalLogin ? (
                          <LocalLoginForm login={localLogin} />
                        ) : (
                          <TapeDeckButton
                            size="md"
                            className="w-full"
                            onClick={() => setShowLocalLogin(true)}
                          >
                            Sign in with username
                          </TapeDeckButton>
                        )}
                    </>
                  )}
                  </>
                )}
              </div>
            </MachinedCard>
          </div>
          </PageFrame>
        ) : (
          /* Authenticated Dashboard Views: each view is a PageFrame filling this column. */
          <div className="max-w-7xl xl:max-w-[1600px] mx-auto w-full px-3 sm:px-6 xl:pl-4 flex flex-col flex-1 min-h-0">
            {activeRoute.tab === 'discover' && <RefreshBinding onRefresh={discovery.refresh} />}
            {activeRoute.tab === 'requests' && (
              <RefreshBinding
                onRefresh={() => Promise.all([requestsHook.refresh(), issuesHook.refresh(), issueCounts.refresh()])}
              />
            )}
            {activeRoute.tab === 'library' && auth.canUseAdminUi && (
              <RefreshBinding onRefresh={libraryHook.reloadCatalog} />
            )}
            {activeRoute.tab === 'playlists' && <RefreshBinding onRefresh={loadPlaylistsAndUsers} />}
            <Suspense fallback={<PageLoader />}>
              {activeRoute.tab === 'discover' && (
                <DiscoverView
                  key={auth.user?.id ?? 'anon'}
                  discovery={discovery}
                  route={activeRoute}
                  onNavigate={handleNavigate}
                  onNavigateUp={navigateUp}
                  isAdmin={auth.canUseAdminUi}
                  currentUserId={auth.user?.id}
                  onRequest={async (item, options) => {
                    await handleRequestItem(item, options);
                  }}
                  onRequestDiscography={handleRequestDiscography}
                  requestedIds={requestStatuses}
                  onDropOptimistic={dropRequestStatuses}
                  issuesHook={issuesHook}
                />
              )}

              {activeRoute.tab === 'requests' && (
                <RequestsView
                  sub={activeRoute.sub}
                  onSubChange={(sub, o) => handleNavigate({ tab: 'requests', sub }, o)}
                  requestsHook={requestsHook}
                  isAdmin={auth.canUseAdminUi}
                  canManageRequests={auth.canManageRequests}
                  issuesHook={issuesHook}
                  onToggleTrackMonitored={libraryHook.toggleTrackMonitored}
                  onNavigate={handleNavigate}
                  issuesOpenCount={issueCounts.open}
                  issuesUnreadCount={issueCounts.unread}
                  issueId={activeRoute.issueId}
                  onOpenIssue={(id) => handleNavigate({ tab: 'requests', sub: 'issues', issueId: id })}
                  onCloseIssue={() => navigateUp({ tab: 'requests', sub: 'issues' })}
                  currentUserId={auth.user?.id}
                  account={accountHook.account}
                />
              )}

              {activeRoute.tab === 'library' && auth.canUseAdminUi && (
                <LibraryView
                  route={activeRoute}
                  onNavigate={handleNavigate}
                  onNavigateUp={navigateUp}
                  onRequestItem={async (item, options) => {
                    await handleRequestItem(item, options);
                  }}
                  onRequestDiscography={handleRequestDiscography}
                  libraryHook={libraryHook}
                  issuesHook={issuesHook}
                  isAdmin={auth.canUseAdminUi}
                  requestedIds={requestStatuses}
                  onDropOptimistic={dropRequestStatuses}
                  users={users}
                  currentUserId={auth.user?.id}
                  canTargetUsers={mediaServer.allCapabilities.users || mediaServer.kinds.includes('subsonic')}
                  serverLabel={mediaServer.label}
                />
              )}

              {activeTab === 'playlists' && (
                <PlaylistsView
                  onNavigate={handleNavigate}
                  playlists={playlists}
                  users={users}
                  playlistServers={playlistServers}
                  enabledServers={enabledServers}
                  currentUserId={auth.user?.id}
                  onSync={handleSyncPlaylists}
                  onToggleTarget={handleToggleTarget}
                  onImport={handleImportPlaylist}
                  onToggleActive={handleTogglePlaylistActive}
                  onSetMonitorMode={handleSetPlaylistMonitorMode}
                  canAutoRequest={canAutoRequestPlaylists}
                  onSetAutoRequest={handleSetPlaylistAutoRequest}
                  onPlaylistsChanged={loadPlaylistsAndUsers}
                  onDelete={handleDeletePlaylist}
                  isLoading={isPlaylistsLoading}
                  isAdmin={auth.canUseAdminUi}
                  hasMediaServer={mediaServer.hasMediaServer}
                  serverType={mediaServer.type}
                  serverLabel={mediaServer.label}
                  canTargetUsers={mediaServer.allCapabilities.users || mediaServer.kinds.includes('subsonic')}
                  mixesEnabled={mediaServer.hasMediaServer}
                  onRequestItem={handleRequestItem}
                  requestedIds={requestStatuses}
                />
              )}

              {activeRoute.tab === 'activity' && auth.canUseAdminUi && (
                <ActivityView
                  sub={activeRoute.sub}
                  onSubChange={(sub, o) => handleNavigate({ tab: 'activity', sub }, o)}
                  reviewCount={reviewHealth.count}
                  onReviewChanged={() => void reviewHealth.refresh()}
                  issuesHook={issuesHook}
                  onToggleTrackMonitored={libraryHook.toggleTrackMonitored}
                  onNavigate={handleNavigate}
                />
              )}

              {activeRoute.tab === 'wanted' && auth.canUseAdminUi && (
                <WantedView
                  sub={activeRoute.sub}
                  onSubChange={(sub, o) => handleNavigate({ tab: 'wanted', sub }, o)}
                  onNavigate={handleNavigate}
                  issuesHook={issuesHook}
                  onToggleTrackMonitored={libraryHook.toggleTrackMonitored}
                />
              )}

              {activeRoute.tab === 'settings' && (
                <SettingsView
                  route={activeRoute}
                  onNavigate={handleNavigate}
                  isAdmin={auth.canUseAdminUi}
                  showGatewayNote={auth.isAdmin && auth.tier === 'gateway'}
                  isCore={identity.isCore}
                  accountHook={accountHook}
                  currentUserId={auth.user?.id}
                  mfaEnrollmentRequired={mfaEnrollmentRequired}
                  hasMediaServer={mediaServer.hasPlayHistory}
                  hasPlex={mediaServer.hasPlex}
                  updateCheck={updateCheck}
                />
              )}
            </Suspense>
            {identity.isGateway && (
              <p className="shrink-0 pt-2 text-center text-micro font-mono text-[var(--text-muted)]">
                Settings are managed in TrackSeerr Core
              </p>
            )}
          </div>
        )}
      </main>
      </div>


      {/* Plex Sign-In Modal */}
      <ObsidianModal
        isOpen={isAuthModalOpen && mediaServer.isPlex}
        onClose={() => {
          setIsAuthModalOpen(false);
          auth.cancelLogin();
        }}
        title="Sign In with Plex"
        subtitle="Authorize your account via Plex OAuth"
      >
        <div className="space-y-5 text-center py-4">
          <div className="flex justify-center">
            <div className="h-16 w-16 rounded-[4px] bg-[#141414] border border-[#262626] flex items-center justify-center shadow-lg">
              <img
                src="/trackseerr-logo.svg"
                alt="TrackSeerr"
                className="h-14 w-14 object-contain mx-auto"
                onError={(e) => {
                  (e.currentTarget as HTMLImageElement).src = '/static/trackseerr-logo.svg';
                }}
              />
            </div>
          </div>

          <div className="space-y-1">
            <h4 className="font-bold text-sm sm:text-base text-white">Authorize with Plex</h4>
            <p className="text-xs text-neutral-400 max-w-sm mx-auto font-mono">
              Sign in with your plex.tv credentials to manage playlists, browse recommendations,
              and submit music requests.
            </p>
          </div>

          {auth.authError && (
            <div className="p-3 bg-red-950/40 border border-red-800 text-xs text-red-300 font-mono rounded-[4px]">
              {auth.authError}
            </div>
          )}

          <div className="flex flex-col items-center gap-3 pt-2">
            <TapeDeckButton
              size="lg"
              variant="amber"
              onClick={async () => {
                await auth.loginWithPlex();
              }}
              disabled={auth.isAuthenticating}
              icon={
                auth.isAuthenticating ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <LogIn className="h-4 w-4" />
                )
              }
              className="w-full max-w-xs"
            >
              {auth.isAuthenticating ? 'Waiting for Plex...' : 'Authorize with Plex'}
            </TapeDeckButton>

            {auth.isAuthenticating && (
              <p className="text-tiny text-neutral-500 font-mono animate-pulse">
                Popup open. Complete the sign-in prompt in the Plex window.
              </p>
            )}
          </div>
        </div>
      </ObsidianModal>

      {auth.isAdmin && <WhatsNewModal />}

      <NotificationInboxModal
        isOpen={isInboxOpen}
        onClose={() => setIsInboxOpen(false)}
        inboxHook={userNotifications}
      />

      {mbReturn.toast && (
        <ToastBanner message={mbReturn.toast.message} tone={mbReturn.toast.tone} />
      )}
    </div>
    </RefreshContext.Provider>
  );
};

export const App: React.FC = () => {
  const startup = useStartupStatus();
  const inviteToken = parseInviteToken(window.location.pathname);
  // Hold the whole app (hooks included) back until the server is up, so nothing fires 503-ing requests.
  if (startup.phase === 'checking') return <div className="h-full bg-[#0a0a0a]" />;
  if (startup.phase === 'starting') return <StartupScreen step={startup.step} />;
  // The invite page must work without a session, so it bypasses auth (and its hooks) entirely.
  return inviteToken ? <InvitePage token={inviteToken} /> : <MainApp />;
};

export default App;

