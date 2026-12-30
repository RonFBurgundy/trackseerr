import { useCallback, useEffect, useState } from 'react';
import type { MediaServerItem, MediaServerKind, MediaServerPayload } from '@/types/mediaServer';
import { errorMessage } from '@/services/apiClient';
import { listMediaServers } from '@/services/mediaServerService';

export interface MediaServerListState {
  servers: MediaServerItem[];
  isLoading: boolean;
  error: string | null;
  reload: () => Promise<void>;
  editingId: string | null;
  kind: MediaServerKind;
  name: string;
  url: string;
  linkUrl: string;
  username: string;
  password: string;
  apiKey: string;
  musicSection: string;
  enabled: boolean;
  useRefresh: boolean;
  usePlaylists: boolean;
  useUsers: boolean;
  useScrobbles: boolean;
  useRatings: boolean;
  useRatingIssues: boolean;
  ratingIssueMaxStars: number;
  ratingIssueExisting: boolean;
  ratingIssueClearOnFix: boolean;
  ratingIssueAlbums: boolean;
  setKind: (v: MediaServerKind) => void;
  setName: (v: string) => void;
  setUrl: (v: string) => void;
  setLinkUrl: (v: string) => void;
  setUsername: (v: string) => void;
  setPassword: (v: string) => void;
  setApiKey: (v: string) => void;
  setMusicSection: (v: string) => void;
  setEnabled: (v: boolean) => void;
  setUseRefresh: (v: boolean) => void;
  setUsePlaylists: (v: boolean) => void;
  setUseUsers: (v: boolean) => void;
  setUseScrobbles: (v: boolean) => void;
  setUseRatings: (v: boolean) => void;
  setUseRatingIssues: (v: boolean) => void;
  setRatingIssueMaxStars: (v: number) => void;
  setRatingIssueExisting: (v: boolean) => void;
  setRatingIssueClearOnFix: (v: boolean) => void;
  setRatingIssueAlbums: (v: boolean) => void;
  startEdit: (item: MediaServerItem) => void;
  reset: () => void;
  toPayload: (editing: MediaServerItem | null) => MediaServerPayload;
}

/** Loads configured media servers and manages the add/edit form draft. */
export function useMediaServerList(): MediaServerListState {
  const [servers, setServers] = useState<MediaServerItem[]>([]);
  const [isLoading, setIsLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [kind, setKind] = useState<MediaServerKind>('plex');
  const [name, setName] = useState<string>('');
  const [url, setUrl] = useState<string>('');
  const [linkUrl, setLinkUrl] = useState<string>('');
  const [username, setUsername] = useState<string>('');
  const [password, setPassword] = useState<string>('');
  const [apiKey, setApiKey] = useState<string>('');
  const [musicSection, setMusicSection] = useState<string>('');
  const [enabled, setEnabled] = useState<boolean>(true);
  const [useRefresh, setUseRefresh] = useState<boolean>(true);
  const [usePlaylists, setUsePlaylists] = useState<boolean>(true);
  const [useUsers, setUseUsers] = useState<boolean>(true);
  const [useScrobbles, setUseScrobbles] = useState<boolean>(true);
  const [useRatings, setUseRatings] = useState<boolean>(false);
  const [useRatingIssues, setUseRatingIssues] = useState<boolean>(false);
  const [ratingIssueMaxStars, setRatingIssueMaxStars] = useState<number>(1);
  const [ratingIssueExisting, setRatingIssueExisting] = useState<boolean>(true);
  const [ratingIssueClearOnFix, setRatingIssueClearOnFix] = useState<boolean>(true);
  const [ratingIssueAlbums, setRatingIssueAlbums] = useState<boolean>(false);

  const reload = useCallback(async () => {
    try {
      const next = await listMediaServers();
      setServers(next);
      setError(null);
    } catch (err: unknown) {
      setError(errorMessage(err, 'Could not load media servers'));
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    listMediaServers()
      .then((next) => {
        if (cancelled) return;
        setServers(next);
        setError(null);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(errorMessage(err, 'Could not load media servers'));
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const startEdit = useCallback((item: MediaServerItem) => {
    setEditingId(item.id);
    setKind(item.kind);
    setName(item.name);
    setUrl(item.url);
    setLinkUrl(item.link_url);
    setUsername(item.username);
    setPassword(item.password);
    setApiKey(item.api_key);
    setMusicSection(item.music_section);
    setEnabled(item.enabled);
    setUseRefresh(item.use_refresh);
    setUsePlaylists(item.use_playlists);
    setUseUsers(item.use_users);
    setUseScrobbles(item.use_scrobbles);
    setUseRatings(item.use_ratings);
    setUseRatingIssues(item.use_rating_issues);
    setRatingIssueMaxStars(item.rating_issue_max_stars);
    setRatingIssueExisting(item.rating_issue_existing);
    setRatingIssueClearOnFix(item.rating_issue_clear_on_fix);
    setRatingIssueAlbums(item.rating_issue_albums);
  }, []);

  const reset = useCallback(() => {
    setEditingId(null);
    setKind('plex');
    setName('');
    setUrl('');
    setLinkUrl('');
    setUsername('');
    setPassword('');
    setApiKey('');
    setMusicSection('');
    setEnabled(true);
    setUseRefresh(true);
    setUsePlaylists(true);
    setUseUsers(true);
    setUseScrobbles(true);
    setUseRatings(false);
    setUseRatingIssues(false);
    setRatingIssueMaxStars(1);
    setRatingIssueExisting(true);
    setRatingIssueClearOnFix(true);
    setRatingIssueAlbums(false);
  }, []);

  const toPayload = useCallback(
    (editing: MediaServerItem | null): MediaServerPayload => ({
      ...(editing ? { id: editing.id } : {}),
      kind,
      name: name.trim(),
      url: url.trim(),
      username: username.trim(),
      password,
      api_key: apiKey,
      music_section: musicSection.trim(),
      verify_ssl: editing ? editing.verify_ssl : true,
      link_url: linkUrl.trim(),
      enabled,
      use_refresh: useRefresh,
      use_playlists: usePlaylists,
      use_users: useUsers,
      use_scrobbles: useScrobbles,
      use_ratings: useRatings,
      use_rating_issues: kind === 'plex' || kind === 'subsonic' ? useRatingIssues : false,
      rating_issue_max_stars: ratingIssueMaxStars,
      rating_issue_existing: ratingIssueExisting,
      rating_issue_clear_on_fix: ratingIssueClearOnFix,
      rating_issue_albums: ratingIssueAlbums,
      sort_order: editing ? editing.sort_order : 0,
    }),
    [kind, name, url, linkUrl, username, password, apiKey, musicSection, enabled, useRefresh, usePlaylists, useUsers, useScrobbles, useRatings, useRatingIssues, ratingIssueMaxStars, ratingIssueExisting, ratingIssueClearOnFix, ratingIssueAlbums]
  );

  return {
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
    setKind,
    setName,
    setUrl,
    setLinkUrl,
    setUsername,
    setPassword,
    setApiKey,
    setMusicSection,
    setEnabled,
    setUseRefresh,
    setUsePlaylists,
    setUseUsers,
    setUseScrobbles,
    setUseRatings,
    setUseRatingIssues,
    setRatingIssueMaxStars,
    setRatingIssueExisting,
    setRatingIssueClearOnFix,
    setRatingIssueAlbums,
    startEdit,
    reset,
    toPayload,
  };
}
