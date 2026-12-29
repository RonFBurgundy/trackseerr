import React from 'react';
import { Compass, Inbox, Library, ListMusic, Activity, ListTodo, Settings } from 'lucide-react';
import { defaultRoute, routeToHash, settingsRouteFor } from '@/hooks/useAppRoute';
import type { AppRoute } from '@/hooks/useAppRoute';
import { buildSettingsTree, hasChildRow, resolveSettingsRoute } from '@/components/settings/settingsTabs';

/** A node of the hub navigator: a leaf carries a route, a group carries children. */
export interface NavNode {
  key: string;
  label: string;
  icon?: React.ReactNode;
  description?: string;
  route?: AppRoute;
  children?: NavNode[];
  /** Count chip (admin-only items), hidden when 0. */
  badge?: number;
}

export interface RouteAccess {
  isAdmin: boolean;
  mfaEnrollmentRequired: boolean;
  /** Library-health findings awaiting review (admin only). */
  reviewCount?: number;
  /** Open + in-progress issues awaiting an admin. */
  issuesOpenCount?: number;
  /** The user's own issues with unseen admin activity. */
  issuesUnreadCount?: number;
  /** Admin only: software update available. */
  updateAvailable?: boolean;
}

/** Nav entries match a page, not the issue open on top of it. */
const withoutIssue = (r: AppRoute): AppRoute => (r.tab === 'requests' && r.issueId !== undefined ? { tab: 'requests', sub: r.sub } : r);

export const routesEqual = (a: AppRoute, b: AppRoute): boolean => routeToHash(withoutIssue(a)) === routeToHash(withoutIssue(b));

/** Clamp a location to what this user may open (MFA enrollment, admin-only tabs, hidden settings pages). */
export function gateRoute(route: AppRoute, access: RouteAccess): AppRoute {
  if (access.mfaEnrollmentRequired) return resolveSettingsRoute(settingsRouteFor('account'), false, true);
  if (!access.isAdmin && (route.tab === 'library' || route.tab === 'activity' || route.tab === 'wanted')) {
    return defaultRoute('discover');
  }
  if (route.tab === 'settings') return resolveSettingsRoute(route, access.isAdmin, false);
  return route;
}

const ico = 'h-4 w-4';

const leaf = (key: string, label: string, route: AppRoute): NavNode => ({ key, label, route });

/** Every main section the user may see, with its pages as children where it has any. */
export function buildNavTree({ isAdmin, mfaEnrollmentRequired, reviewCount = 0, issuesOpenCount = 0, issuesUnreadCount = 0, updateAvailable = false }: RouteAccess): NavNode[] {
  const settingsChildren: NavNode[] = buildSettingsTree(isAdmin, mfaEnrollmentRequired).map((section) => {
    const isSystem = section.id === 'system';
    if (!hasChildRow(section)) {
      return {
        key: `settings/${section.id}`,
        label: section.label,
        icon: section.icon,
        badge: isSystem && updateAvailable ? 1 : undefined,
        route: settingsRouteFor(section.id, section.leaves[0]?.id),
      };
    }
    return {
      key: `settings/${section.id}`,
      label: section.label,
      icon: section.icon,
      badge: isSystem && updateAvailable ? 1 : undefined,
      children: section.leaves.map((l) => ({
        key: `settings/${section.id}/${l.id}`,
        label: l.label,
        icon: l.icon,
        badge: isSystem && l.id === 'status' && updateAvailable ? 1 : undefined,
        route: settingsRouteFor(section.id, l.id),
      })),
    };
  });
  const settings: NavNode = {
    key: 'settings',
    label: 'Settings',
    description: 'System and server setup',
    icon: <Settings className={`${ico} text-[#e5a00d]`} />,
    children: settingsChildren,
  };
  if (mfaEnrollmentRequired) return [settings];

  const tree: NavNode[] = [
    {
      key: 'discover',
      label: 'Discover',
      description: 'Trending picks and search',
      icon: <Compass className={ico} />,
      children: [
        leaf('discover/feed', 'Feed', { tab: 'discover', sub: 'feed' }),
        leaf('discover/map', 'Map', { tab: 'discover', sub: 'map' }),
      ],
    },
    {
      key: 'requests',
      label: 'Requests',
      description: 'Your requests and their status',
      icon: <Inbox className={ico} />,
      badge: isAdmin ? issuesOpenCount : issuesUnreadCount,
      children: [
        leaf('requests/all', 'All', { tab: 'requests', sub: 'all' }),
        leaf('requests/pending', 'Pending', { tab: 'requests', sub: 'pending' }),
        leaf('requests/approved', 'Approved', { tab: 'requests', sub: 'approved' }),
        leaf('requests/fulfilled', 'Fulfilled', { tab: 'requests', sub: 'fulfilled' }),
        leaf('requests/rejected', 'Rejected', { tab: 'requests', sub: 'rejected' }),
        {
          ...leaf('requests/issues', isAdmin ? 'Issues' : 'My issues', { tab: 'requests', sub: 'issues' }),
          badge: isAdmin ? issuesOpenCount : issuesUnreadCount,
        },
      ],
    },
  ];
  if (isAdmin) {
    tree.push({
      key: 'library',
      label: 'Library',
      description: 'Your music collection',
      icon: <Library className={ico} />,
      children: [
        leaf('library/artists', 'Artists', { tab: 'library', sub: 'artists' }),
        leaf('library/albums', 'Albums', { tab: 'library', sub: 'albums' }),
        leaf('library/tracks', 'Tracks', { tab: 'library', sub: 'tracks' }),
        leaf('library/collections', 'Collections', { tab: 'library', sub: 'collections' }),
      ],
    });
  }
  tree.push({
    key: 'playlists',
    label: 'Playlists',
    description: 'Synced from Spotify and others',
    icon: <ListMusic className={ico} />,
    route: defaultRoute('playlists'),
  });
  if (isAdmin) {
    tree.push(
      {
        key: 'activity',
        label: 'Activity',
        description: 'Downloads, history and searches',
        icon: <Activity className={ico} />,
        badge: reviewCount,
        children: [
          leaf('activity/queue', 'Queue', { tab: 'activity', sub: 'queue' }),
          leaf('activity/history', 'History', { tab: 'activity', sub: 'history' }),
          leaf('activity/blocklist', 'Blocklist', { tab: 'activity', sub: 'blocklist' }),
          leaf('activity/exclusions', 'Exclusions', { tab: 'activity', sub: 'exclusions' }),
          leaf('activity/searches', 'Searches', { tab: 'activity', sub: 'searches' }),
          { ...leaf('activity/review', 'Needs review', { tab: 'activity', sub: 'review' }), badge: reviewCount },
        ],
      },
      {
        key: 'wanted',
        label: 'Wanted',
        description: 'Missing music and upgrades',
        icon: <ListTodo className={ico} />,
        children: [
          leaf('wanted/missing', 'Missing', { tab: 'wanted', sub: 'missing' }),
          leaf('wanted/cutoff', 'Cutoff Unmet', { tab: 'wanted', sub: 'cutoff' }),
          leaf('wanted/calendar', 'Calendar', { tab: 'wanted', sub: 'calendar' }),
        ],
      }
    );
  }
  tree.push(settings);
  return tree;
}

/** Keys of every group on the path to the active leaf (so the hub opens with the current page visible). */
export function activeAncestorKeys(nodes: NavNode[], route: AppRoute): string[] {
  const normalized =
    route.tab === 'library'
      ? { tab: 'library' as const, sub: route.sub }
      : route.tab === 'discover'
        ? { tab: 'discover' as const, sub: route.sub ?? 'feed' }
        : route;
  const walk = (list: NavNode[], trail: string[]): string[] | null => {
    for (const node of list) {
      if (node.route && routesEqual(node.route, normalized)) return trail;
      if (node.children) {
        const found = walk(node.children, [...trail, node.key]);
        if (found) return found;
      }
    }
    return null;
  };
  return walk(nodes, []) ?? [];
}

/** Collects the key of a group node and all its descendant group keys. */
export function collectGroupKeys(node: NavNode): string[] {
  if (!node.children) return [];
  const keys: string[] = [node.key];
  for (const child of node.children) {
    keys.push(...collectGroupKeys(child));
  }
  return keys;
}

/** Recursively finds a node with the given key anywhere in the tree. */
export function findNavNode(nodes: NavNode[], key: string): NavNode | null {
  for (const node of nodes) {
    if (node.key === key) return node;
    if (node.children) {
      const found = findNavNode(node.children, key);
      if (found) return found;
    }
  }
  return null;
}

/** Returns the keys of all descendant groups of the node with key `key`. */
export function findDescendantGroupKeys(nodes: NavNode[], key: string): string[] {
  const node = findNavNode(nodes, key);
  if (!node || !node.children) return [];
  const keys: string[] = [];
  for (const child of node.children) {
    keys.push(...collectGroupKeys(child));
  }
  return keys;
}

/**
 * Returns the keys of every node that shares a parent with `key` (excluding `key` itself)
 * plus all of those siblings' descendant group keys. Returns `[]` when `key` is not found.
 */
export function collapseSiblingsKeys(nodes: NavNode[], key: string): string[] {
  const walk = (list: NavNode[]): string[] | null => {
    const hasKey = list.some((n) => n.key === key);
    if (hasKey) {
      const keys: string[] = [];
      for (const sibling of list) {
        if (sibling.key !== key) {
          keys.push(...collectGroupKeys(sibling));
        }
      }
      return keys;
    }
    for (const node of list) {
      if (node.children) {
        const found = walk(node.children);
        if (found !== null) return found;
      }
    }
    return null;
  };
  return walk(nodes) ?? [];
}
