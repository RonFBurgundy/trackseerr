import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, X, LogOut, Shield, User as UserIcon, Bell } from 'lucide-react';
import type { AppRoute, Navigate } from '@/hooks/useAppRoute';
import type { UseSystemActivityReturn } from '@/hooks/useSystemActivity';
import type { DeploymentTier, User, UserQuota } from '@/types/models';
import { TapeDeckButton, QuotaBadge, EjectIcon } from '@/components/ui';
import { BrandActivity } from './BrandActivity';
import { activeAncestorKeys, buildNavTree, collapseSiblingsKeys, findDescendantGroupKeys, routesEqual } from './navTree';
import type { NavNode } from './navTree';
import { NavSearch } from './NavSearch';
import type { NavSearchEntry } from './navSearchIndex';

export interface NavHubProps {
  isOpen: boolean;
  onClose: () => void;
  /** Current (gated) location: highlighted in the tree, its ancestors start expanded. */
  route: AppRoute;
  onNavigate: Navigate;
  user: User | null;
  quota: UserQuota | null;
  isAdmin?: boolean;
  mfaEnrollmentRequired?: boolean;
  reviewCount?: number;
  issuesOpenCount?: number;
  issuesUnreadCount?: number;
  unreadNotificationsCount?: number;
  onOpenInbox?: () => void;
  /** Admin only: software update available. */
  updateAvailable?: boolean;
  onLogout?: () => void;
  tier?: DeploymentTier;
  /** Called after navigating to a search result that points at one setting inside its page. */
  onHighlight?: (target: { elementId?: string; anchor?: string }) => void;
  /** When true (`xl`+ desktop), render as a pinned left column instead of a modal overlay. */
  pinned?: boolean;
  /** When true (in `pinned` mode), shrink the deck to an icon-only rail (`w-14`). */
  collapsed?: boolean;
  /** Toggle handler for the collapse/expand button in the pinned deck header. */
  onToggleCollapsed?: () => void;
  /** Shared task-activity state for the brand logo when pinned on wide desktop. */
  activity?: Pick<UseSystemActivityReturn, 'running' | 'recent' | 'refresh'>;
  activityEnabled?: boolean;
  onOpenTasks?: () => void;
}

const FOCUSABLE = 'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])';

const normalizeForNavMatch = (route: AppRoute): AppRoute => {
  if (route.tab === 'library') return { tab: 'library', sub: route.sub };
  if (route.tab === 'discover') return { tab: 'discover' };
  return route;
};

/** True when this node, or anything beneath it, is the current location. */
const containsRoute = (node: NavNode, route: AppRoute): boolean => {
  const target = normalizeForNavMatch(route);
  return (
    (node.route !== undefined && routesEqual(node.route, target)) ||
    (node.children?.some((child) => containsRoute(child, target)) ?? false)
  );
};

/** Resolves the route of a leaf node, or the first descendant leaf's route for a group node. */
const firstRouteOf = (node: NavNode): AppRoute | undefined => {
  if (node.route) return node.route;
  if (node.children) {
    for (const child of node.children) {
      const candidate = firstRouteOf(child);
      if (candidate) return candidate;
    }
  }
  return undefined;
};

interface NodeRowProps {
  node: NavNode;
  depth: number;
  route: AppRoute;
  expanded: ReadonlySet<string>;
  onToggle: (key: string) => void;
  onGo: (route: AppRoute) => void;
  pinned?: boolean;
}

const NodeRow: React.FC<NodeRowProps> = ({ node, depth, route, expanded, onToggle, onGo, pinned = false }) => {
  const isLeaf = node.route !== undefined && !node.children;
  const normalizedRoute = normalizeForNavMatch(route);
  const here = containsRoute(node, normalizedRoute);
  const isCurrent = isLeaf && node.route !== undefined && routesEqual(node.route, normalizedRoute);
  const isOpen = expanded.has(node.key);
  const panelId = `nav-hub-${node.key.replace(/[^a-z0-9-]/gi, '-')}`;
  const route0 = node.route;

  const rowClass = `w-full flex items-center gap-2.5 rounded-[3px] text-left transition-all duration-75 border ${
    depth === 0 ? 'min-h-[40px] px-2.5 py-1 md:min-h-[44px] md:px-2.5 md:py-1.5' : 'min-h-[36px] px-2.5 py-1 md:min-h-[38px]'
  } ${
    here
      ? 'bg-[#151515] border-[#e5a00d]/40 shadow-[inset_0_1px_3px_rgba(0,0,0,0.8)]'
      : 'bg-[#121212] border-[#1e1e1e] hover:border-[#333333] hover:bg-[#181818]'
  }`;

  const body = (
    <>
      {node.icon && (
        <div
          className={`${depth === 0 ? 'w-7 h-7' : 'w-6 h-6'} rounded-[3px] flex items-center justify-center flex-shrink-0 border ${
            here ? 'bg-[#0f0f0f] border-[#e5a00d] text-[#e5a00d]' : 'bg-[#181818] border-[#262626] text-neutral-300'
          }`}
        >
          {node.icon}
        </div>
      )}
      <div className="flex-1 min-w-0">
        {pinned ? (
          <div className="flex items-center gap-1">
            <span
              className={`text-compact md:text-xs font-bold uppercase tracking-wider font-mono ${here ? 'text-[#e5a00d]' : 'text-neutral-200'}`}
            >
              {node.label}
            </span>
            {node.children && (
              <ChevronDown
                className={`h-3.5 w-3.5 shrink-0 text-neutral-400 transition-transform ${isOpen ? 'rotate-180' : ''}`}
                aria-hidden="true"
              />
            )}
          </div>
        ) : (
          <span
            className={`block truncate text-compact md:text-xs font-bold uppercase tracking-wider font-mono ${here ? 'text-[#e5a00d]' : 'text-neutral-200'}`}
          >
            {node.label}
          </span>
        )}
        {depth === 0 && node.description && (
          <p
            title={pinned ? node.description : undefined}
            className={`hidden md:block text-tiny text-neutral-400 font-mono ${pinned ? 'line-clamp-2' : 'truncate'}`}
          >
            {node.description}
          </p>
        )}
      </div>
      {node.badge !== undefined && node.badge > 0 && (
        <span className="px-1.5 rounded-[3px] bg-[var(--accent-amber)] text-micro font-mono font-bold text-black shrink-0" aria-label={`${node.badge} needing attention`}>
          {node.badge}
        </span>
      )}
      {isCurrent && (
        <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[#e5a00d] shadow-[0_0_6px_rgba(229,160,13,0.8)]" aria-hidden="true" />
      )}
      {!pinned && node.children && (
        <ChevronDown
          className={`h-4 w-4 shrink-0 text-neutral-400 transition-transform ${isOpen ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      )}
    </>
  );

  return (
    <li className="flex flex-col gap-0.5">
      {node.children ? (
        <button
          type="button"
          data-nav-key={node.key}
          className={rowClass}
          aria-expanded={isOpen}
          aria-controls={panelId}
          onClick={() => onToggle(node.key)}
        >
          {body}
        </button>
      ) : (
        <button
          type="button"
          className={rowClass}
          aria-current={isCurrent ? 'page' : undefined}
          onClick={() => {
            if (route0) onGo(route0);
          }}
        >
          {body}
        </button>
      )}
      {node.children && isOpen && (
        <ul id={panelId} className="flex flex-col gap-0.5 border-l border-[#2a2a2a] ml-[22px] my-0.5 pl-1.5">
          {node.children.map((child) => (
            <NodeRow
              key={child.key}
              node={child}
              depth={depth + 1}
              route={route}
              expanded={expanded}
              onToggle={onToggle}
              onGo={onGo}
              pinned={pinned}
            />
          ))}
        </ul>
      )}
    </li>
  );
};

interface UseNavDeckStateOptions {
  route: AppRoute;
  isAdmin: boolean;
  mfaEnrollmentRequired: boolean;
  reviewCount: number;
  issuesOpenCount: number;
  issuesUnreadCount: number;
  updateAvailable: boolean;
  keepAncestorsExpanded: boolean;
  scrollContainerRef: React.RefObject<HTMLElement | null>;
}

function useNavDeckState({
  route,
  isAdmin,
  mfaEnrollmentRequired,
  reviewCount,
  issuesOpenCount,
  issuesUnreadCount,
  updateAvailable,
  keepAncestorsExpanded,
  scrollContainerRef,
}: UseNavDeckStateOptions) {
  const tree = useMemo(
    () => buildNavTree({ isAdmin, mfaEnrollmentRequired, reviewCount, issuesOpenCount, issuesUnreadCount, updateAvailable }),
    [isAdmin, mfaEnrollmentRequired, reviewCount, issuesOpenCount, issuesUnreadCount, updateAvailable]
  );
  const [searching, setSearching] = useState<boolean>(false);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set(activeAncestorKeys(tree, route)));

  useEffect(() => {
    if (!keepAncestorsExpanded) return;
    const ancestors = activeAncestorKeys(tree, route);
    if (ancestors.length === 0) return;
    setExpanded((prev) => {
      let missing = false;
      for (const k of ancestors) {
        if (!prev.has(k)) {
          missing = true;
          break;
        }
      }
      if (!missing) return prev;
      const next = new Set(prev);
      for (const k of ancestors) next.add(k);
      return next;
    });
  }, [keepAncestorsExpanded, route, tree]);

  const toggle = useCallback(
    (key: string): void => {
      const opening = !expanded.has(key);
      setExpanded((prev) => {
        const next = new Set(prev);
        if (opening) {
          next.add(key);
          for (const siblingKey of collapseSiblingsKeys(tree, key)) {
            next.delete(siblingKey);
          }
        } else {
          next.delete(key);
          for (const desc of findDescendantGroupKeys(tree, key)) {
            next.delete(desc);
          }
        }
        return next;
      });

      if (opening) {
        requestAnimationFrame(() => {
          const btn = scrollContainerRef.current?.querySelector<HTMLElement>(`button[data-nav-key="${key}"]`);
          if (!btn) return;
          const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
          btn.scrollIntoView({ block: 'nearest', behavior: prefersReducedMotion ? 'auto' : 'smooth' });
        });
      }
    },
    [expanded, scrollContainerRef, tree]
  );

  return { tree, searching, setSearching, expanded, toggle };
}

interface DeckBrandProps {
  tier: DeploymentTier;
  isAdmin: boolean;
  updateAvailable: boolean;
  showActivity: boolean;
  activity?: Pick<UseSystemActivityReturn, 'running' | 'recent' | 'refresh'>;
  onOpenTasks?: () => void;
  pinned?: boolean;
}

const DeckBrand: React.FC<DeckBrandProps> = ({
  tier,
  isAdmin,
  updateAvailable,
  showActivity,
  activity,
  onOpenTasks,
  pinned = false,
}) => {
  const logoSize = pinned ? 32 : 24;
  const logoImg = (
    <img
      src="/trackseerr-logo.svg"
      alt={showActivity ? '' : 'TrackSeerr'}
      width={logoSize}
      height={logoSize}
      className={pinned ? 'h-8 w-8 object-contain' : 'h-6 w-6 object-contain'}
      onError={(e) => {
        e.currentTarget.src = '/static/trackseerr-logo.svg';
      }}
    />
  );

  return (
    <div className="flex items-center gap-2.5 min-w-0">
      <div className="relative inline-flex items-center shrink-0">
        {showActivity && activity && onOpenTasks ? (
          <BrandActivity
            activity={activity}
            onOpenTasks={onOpenTasks}
            className={`flex items-center justify-center ${pinned ? 'h-9 w-9' : 'h-7 w-7'} rounded-[3px] focus-visible:outline focus-visible:outline-1 focus-visible:outline-[var(--accent-amber)]`}
          >
            {logoImg}
          </BrandActivity>
        ) : (
          logoImg
        )}
        {isAdmin && updateAvailable && (
          <span
            className="absolute -top-1 -right-1 w-2.5 h-2.5 rounded-full bg-[var(--accent-amber)] ring-2 ring-[#121212]"
            title="TrackSeerr update available"
            aria-label="Software update available"
          />
        )}
      </div>
      <div className="min-w-0">
        <span
          className={`block truncate ${pinned ? 'text-base' : 'text-sm'} font-black tracking-wider uppercase text-white font-mono leading-none`}
        >
          Track<span className="text-[#e5a00d]">Seerr</span>
          {tier === 'gateway' && ' Requests'}
          {tier === 'core' && (
            <span className="ml-2 px-1.5 py-0.5 text-micro font-mono font-bold uppercase border border-[var(--border-default)] rounded-[3px] text-[var(--accent-amber)] align-middle">
              Core
            </span>
          )}
        </span>
        <p className="hidden md:block text-micro text-neutral-400 font-mono tracking-tight uppercase truncate">
          Deck Controls
        </p>
      </div>
    </div>
  );
};

const PinnedNavDeck: React.FC<NavHubProps> = ({
  route,
  onNavigate,
  user,
  isAdmin = false,
  mfaEnrollmentRequired = false,
  reviewCount = 0,
  issuesOpenCount = 0,
  issuesUnreadCount = 0,
  updateAvailable = false,
  tier = 'all-in-one',
  onHighlight,
  collapsed = false,
  onToggleCollapsed,
  activity,
  activityEnabled = false,
  onOpenTasks,
}) => {
  const navRef = useRef<HTMLElement | null>(null);
  const { tree, searching, setSearching, expanded, toggle } = useNavDeckState({
    route,
    isAdmin,
    mfaEnrollmentRequired,
    reviewCount,
    issuesOpenCount,
    issuesUnreadCount,
    updateAvailable,
    keepAncestorsExpanded: true,
    scrollContainerRef: navRef,
  });

  const selectResult = (entry: NavSearchEntry): void => {
    onNavigate(entry.route);
    if (entry.target) onHighlight?.(entry.target);
  };

  const showActivity = activityEnabled && user !== null && onOpenTasks !== undefined && activity !== undefined;

  return (
    <nav
      ref={navRef}
      aria-label="Main navigation"
      className={`relative ${collapsed ? 'w-14' : 'w-64'} shrink-0 h-full bg-[#0c0c0c] border-r border-[#222222] flex flex-col pt-safe pb-safe select-none`}
    >
      <div className="absolute right-0 top-1/2 z-30 translate-x-1/2 -translate-y-1/2">
        <TapeDeckButton
          size="sm"
          onClick={onToggleCollapsed}
          aria-label={collapsed ? 'Expand navigation' : 'Collapse navigation'}
          aria-expanded={!collapsed}
          title={collapsed ? 'Expand navigation' : 'Collapse navigation'}
          icon={
            <EjectIcon
              className={`h-3.5 w-3.5 transition-transform duration-150 ${collapsed ? 'rotate-90' : '-rotate-90'}`}
            />
          }
          className="w-[22px] h-11 !min-h-0 !min-w-0 p-0 rounded-[3px]"
        />
      </div>
      <div className="border-b border-[#1f1f1f] bg-[#121212] shrink-0">
        <div
          className={`flex items-center h-16 ${
            collapsed ? 'justify-center px-1.5' : 'justify-between gap-2 px-3'
          }`}
        >
          {collapsed ? (
            <img
              src="/trackseerr-logo.svg"
              alt="TrackSeerr"
              width={32}
              height={32}
              className="h-8 w-8 object-contain"
              onError={(e) => {
                e.currentTarget.src = '/static/trackseerr-logo.svg';
              }}
            />
          ) : (
            <>
              <DeckBrand
                tier={tier}
                isAdmin={isAdmin}
                updateAvailable={updateAvailable}
                showActivity={showActivity}
                activity={activity}
                onOpenTasks={onOpenTasks}
                pinned
              />
            </>
          )}
        </div>
      </div>

      <div className={`flex-1 min-h-0 overflow-y-auto ${collapsed ? 'py-2.5 px-1.5' : 'p-2.5'}`}>
        {collapsed ? (
          <ul className="flex flex-col items-center gap-1.5">
            {tree.map((node) => {
              const here = containsRoute(node, route);
              const target = firstRouteOf(node);
              return (
                <li key={node.key}>
                  <button
                    type="button"
                    title={node.label}
                    aria-label={node.label}
                    aria-current={here ? 'page' : undefined}
                    onClick={() => {
                      if (target) onNavigate(target);
                    }}
                    className={`relative w-10 h-10 rounded-[3px] flex items-center justify-center border transition-all duration-75 ${
                      here
                        ? 'bg-[#151515] border-[#e5a00d] text-[#e5a00d] shadow-[inset_0_1px_3px_rgba(0,0,0,0.8)]'
                        : 'bg-[#121212] border-[#1e1e1e] text-neutral-300 hover:border-[#333333] hover:bg-[#181818] hover:text-white'
                    }`}
                  >
                    {node.icon}
                    {node.badge !== undefined && node.badge > 0 && (
                      <span
                        className="absolute top-1 right-1 h-2 w-2 rounded-full bg-[var(--accent-amber)] shadow-[0_0_6px_rgba(229,160,13,0.8)]"
                        aria-hidden="true"
                      />
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        ) : (
          <>
            <NavSearch access={{ isAdmin, mfaEnrollmentRequired }} onSelect={selectResult} onActiveChange={setSearching} clearOnSelect />
            {!searching && (
              <>
                <div className="text-micro uppercase tracking-widest text-neutral-500 font-mono px-1 pt-0.5 pb-1">
                  Navigation Deck
                </div>
                <ul className="flex flex-col gap-1">
                  {tree.map((node) => (
                    <NodeRow
                      key={node.key}
                      node={node}
                      depth={0}
                      route={route}
                      expanded={expanded}
                      onToggle={toggle}
                      onGo={onNavigate}
                      pinned
                    />
                  ))}
                </ul>
              </>
            )}
          </>
        )}
      </div>

      {!collapsed && (
        <div className="px-3 py-2 border-t border-[#1f1f1f] bg-[#0e0e0e] text-center shrink-0">
          <span className="text-micro leading-none uppercase tracking-widest text-neutral-600 font-mono">
            TrackSeerr Analog Deck v1.0
          </span>
        </div>
      )}
    </nav>
  );
};

const HubPanel: React.FC<NavHubProps> = ({
  onClose,
  route,
  onNavigate,
  user,
  quota,
  isAdmin = false,
  mfaEnrollmentRequired = false,
  reviewCount = 0,
  issuesOpenCount = 0,
  issuesUnreadCount = 0,
  unreadNotificationsCount = 0,
  onOpenInbox,
  updateAvailable = false,
  onLogout,
  tier = 'all-in-one',
  onHighlight,
}) => {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const { tree, searching, setSearching, expanded, toggle } = useNavDeckState({
    route,
    isAdmin,
    mfaEnrollmentRequired,
    reviewCount,
    issuesOpenCount,
    issuesUnreadCount,
    updateAvailable,
    keepAncestorsExpanded: false,
    scrollContainerRef: panelRef,
  });

  // Focus moves in on open and returns to whatever opened the hub (the Menu key) on close.
  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    panelRef.current?.focus();
    return () => opener?.focus();
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      e.preventDefault();
      e.stopPropagation();
      onClose();
    };
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [onClose]);

  const handleTrapTab = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    if (e.key !== 'Tab' || !panelRef.current) return;
    const items = Array.from(panelRef.current.querySelectorAll<HTMLElement>(FOCUSABLE));
    if (items.length === 0) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (e.shiftKey && (document.activeElement === first || document.activeElement === panelRef.current)) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };

  const go = (target: AppRoute): void => {
    onNavigate(target);
    onClose();
  };

  const selectResult = (entry: NavSearchEntry): void => {
    go(entry.route);
    if (entry.target) onHighlight?.(entry.target);
  };

  return (
    <div className="fixed inset-0 z-50 flex justify-end md:justify-start" role="dialog" aria-modal="true" aria-label="Navigation menu">
      {/* Backdrop */}
      <div className="fixed inset-0 bg-black/80 md:bg-black/60 backdrop-blur-sm transition-opacity" onClick={onClose} aria-hidden="true" />

      {/* Hub panel: full-screen on phones, 320px side panel from md up */}
      <div
        ref={panelRef}
        tabIndex={-1}
        onKeyDown={handleTrapTab}
        className="relative w-full max-w-none md:w-80 md:max-w-[320px] bg-[#0c0c0c] border-l md:border-l-0 md:border-r border-[#222222] shadow-2xl flex flex-col h-full pt-safe pb-safe z-10 outline-none"
      >
        <div className="flex items-center justify-between px-3 py-2 border-b border-[#1f1f1f] bg-[#121212]">
          <DeckBrand
            tier={tier}
            isAdmin={isAdmin}
            updateAvailable={false}
            showActivity={false}
          />
          <TapeDeckButton size="sm" onClick={onClose} aria-label="Close menu" icon={<X className="h-4 w-4" />} />
        </div>

        {user && (
          <div className="px-3 py-2 bg-[#121212]/70 border-b border-[#1c1c1c] space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <div className="w-6 h-6 rounded-[3px] bg-[#1c1c1c] border border-[#2c2c2c] flex items-center justify-center flex-shrink-0">
                  <UserIcon className="h-3.5 w-3.5 text-[#e5a00d]" />
                </div>
                <div className="min-w-0">
                  <div className="flex items-center gap-1.5">
                    <span className="text-xs font-mono font-semibold text-white truncate">{user.username}</span>
                    {user.is_admin && <Shield className="h-3 w-3 text-[#e5a00d] flex-shrink-0" />}
                  </div>
                  <span className="text-micro font-mono text-neutral-400">
                    {user.is_admin ? 'Deck Administrator' : 'Plex Member'}
                  </span>
                </div>
              </div>
              {onOpenInbox && (
                <TapeDeckButton
                  size="sm"
                  variant="default"
                  onClick={() => {
                    onClose();
                    onOpenInbox();
                  }}
                  title="Notifications"
                  aria-label={`Notifications${unreadNotificationsCount > 0 ? ` (${unreadNotificationsCount} unread)` : ''}`}
                  icon={<Bell className="h-4 w-4 text-neutral-300" />}
                  className="relative w-9 h-9 !min-h-0 p-0 rounded-[3px] shrink-0"
                >
                  {unreadNotificationsCount > 0 && (
                    <span
                      className="absolute -top-1 -right-1 min-w-[14px] px-0.5 rounded-[3px] bg-[var(--accent-amber)] text-micro leading-[14px] font-mono font-bold text-black text-center"
                      aria-hidden="true"
                    >
                      {unreadNotificationsCount}
                    </span>
                  )}
                </TapeDeckButton>
              )}
            </div>
            <QuotaBadge quota={quota} className="w-full justify-between" />
          </div>
        )}

        <nav aria-label="Main navigation" className="flex-1 px-2 py-1.5 md:p-3 overflow-y-auto modal-body-scroll">
          <NavSearch access={{ isAdmin, mfaEnrollmentRequired }} onSelect={selectResult} onActiveChange={setSearching} />
          {!searching && (
            <>
              <div className="text-micro uppercase tracking-widest text-neutral-500 font-mono px-1 pt-0.5 pb-1">Navigation Deck</div>
              <ul className="flex flex-col gap-1">
                {tree.map((node) => (
                  <NodeRow key={node.key} node={node} depth={0} route={route} expanded={expanded} onToggle={toggle} onGo={go} />
                ))}
              </ul>
            </>
          )}
        </nav>

        <div className="px-2 py-1.5 md:p-3 border-t border-[#1f1f1f] bg-[#0e0e0e] space-y-1">
          {user && onLogout && (
            <TapeDeckButton
              size="md"
              variant="default"
              onClick={() => {
                onClose();
                onLogout();
              }}
              icon={<LogOut className="h-4 w-4 text-red-400" />}
              className="w-full justify-center text-xs"
            >
              Sign Out
            </TapeDeckButton>
          )}
          <div className="text-center">
            <span className="text-micro leading-none uppercase tracking-widest text-neutral-600 font-mono">TrackSeerr Analog Deck v1.0</span>
          </div>
        </div>
      </div>
    </div>
  );
};

/** Hub-and-spoke navigator: pinned left column on wide desktop (`xl`+), modal drawer below `xl`. */
export const NavHub: React.FC<NavHubProps> = (props) => {
  if (props.pinned) return <PinnedNavDeck {...props} />;
  return props.isOpen ? <HubPanel {...props} /> : null;
};
