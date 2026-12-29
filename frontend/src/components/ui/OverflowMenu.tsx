import React, { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ChevronDown, ChevronRight, MoreVertical } from 'lucide-react';

export interface OverflowMenuItem {
  key: string;
  label: string;
  icon?: React.ReactNode;
  disabled?: boolean;
  /** Reflects a toggled state (role menuitemcheckbox). */
  checked?: boolean;
  highlight?: boolean;
  title?: string;
  onSelect: () => void;
  /** Keep the menu open after selecting this item (useful for multi-toggle menus). */
  keepOpen?: boolean;
  /** Optional nested items revealed inline when this disclosure row is toggled. */
  children?: OverflowMenuItem[];
  /**
   * Section heading: a small uppercase label with a divider above it. Not focusable, skipped by the arrow keys,
   * and `onSelect` is never called.
   */
  heading?: boolean;
}

const GUTTER = 16;
const GAP = 4;

interface MenuPosition {
  top: number;
  right: number;
}

export interface OverflowMenuProps {
  items: OverflowMenuItem[];
  /** Accessible name of the trigger button. */
  label: string;
  attention?: boolean;
  triggerIcon?: React.ReactNode;
  /** When set, renders a full-width labelled TapeDeck-style trigger button instead of the icon-only button. */
  triggerLabel?: string;
  /** `external` colours the labelled trigger as an out-link key (pink): the menu opens other sites. */
  triggerTone?: 'default' | 'external';
  triggerBadge?: React.ReactNode;
  /** Small 24px icon trigger for overlaying art tiles. The hit area still extends past the visible key. */
  compact?: boolean;
  className?: string;
  /** Called each time the menu opens. */
  onOpen?: () => void;
}

/** Three-dot trigger with a small popup menu. Escape and outside click close it. */
export const OverflowMenu: React.FC<OverflowMenuProps> = ({
  items,
  label,
  attention = false,
  triggerIcon,
  triggerLabel,
  triggerTone = 'default',
  triggerBadge,
  compact = false,
  className = '',
  onOpen,
}) => {
  const [open, setOpen] = useState<boolean>(false);
  const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<string>>(() => new Set());
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const [pos, setPos] = useState<MenuPosition | null>(null);
  const [canScrollUp, setCanScrollUp] = useState<boolean>(false);
  const [canScrollDown, setCanScrollDown] = useState<boolean>(false);
  const lastExpandedRef = useRef<string | null>(null);

  const close = useCallback((): void => {
    setOpen(false);
    setExpandedKeys(new Set());
    lastExpandedRef.current = null;
  }, []);

  const toggleExpanded = useCallback(
    (key: string): void => {
      const next = new Set(expandedKeys);
      if (next.has(key)) {
        next.delete(key);
        if (lastExpandedRef.current === key) lastExpandedRef.current = null;
      } else {
        next.add(key);
        lastExpandedRef.current = key;
      }
      setExpandedKeys(next);
    },
    [expandedKeys],
  );

  const updateScrollCues = useCallback((): void => {
    const menu = menuRef.current;
    if (!menu) return;
    setCanScrollUp(menu.scrollTop > 1);
    setCanScrollDown(menu.scrollTop + menu.clientHeight < menu.scrollHeight - 1);
  }, []);

  const place = useCallback((): void => {
    const trigger = triggerRef.current;
    const menu = menuRef.current;
    if (!trigger || !menu) return;
    const rect = trigger.getBoundingClientRect();
    const height = menu.offsetHeight;
    const width = menu.offsetWidth;
    const maxRight = Math.max(GUTTER, window.innerWidth - width - GUTTER);
    const right = Math.min(Math.max(GUTTER, window.innerWidth - rect.right), maxRight);
    const below = rect.bottom + GAP;
    const fitsBelow = below + height <= window.innerHeight - GUTTER;
    const above = rect.top - GAP - height;
    let top = fitsBelow || above < GUTTER ? below : above;
    top = Math.max(GUTTER, Math.min(top, window.innerHeight - GUTTER - height));
    setPos({ top, right });
  }, []);

  // Measure after the menu mounts, before paint, so it never flashes at the wrong spot.
  useLayoutEffect(() => {
    if (!open) {
      setPos(null);
      return;
    }
    place();
    updateScrollCues();
  }, [open, place, expandedKeys, items, updateScrollCues]);

  // Reveal the rows of the most recently opened sub-list (including links that arrive after a loading row).
  useLayoutEffect(() => {
    const key = lastExpandedRef.current;
    if (!open || key === null) return;
    if (!expandedKeys.has(key)) {
      lastExpandedRef.current = null;
      return;
    }
    const rows = menuRef.current?.querySelectorAll<HTMLElement>('[data-menu-group]') ?? [];
    let last: HTMLElement | null = null;
    rows.forEach((el) => {
      if (el.dataset.menuGroup === key) last = el;
    });
    if (!last) return;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    (last as HTMLElement).scrollIntoView({ block: 'nearest', behavior: reduced ? 'auto' : 'smooth' });
  }, [open, expandedKeys, items]);

  // Keep the scroll cues right when the menu box itself changes size.
  useEffect(() => {
    const menu = menuRef.current;
    if (!open || !menu || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(updateScrollCues);
    observer.observe(menu);
    return () => observer.disconnect();
  }, [open, pos !== null, updateScrollCues]);

  useEffect(() => {
    if (!open) return;
    const onScroll = (e: Event): void => {
      // Scrolling inside the menu itself must not dismiss it.
      if (e.target instanceof Node && menuRef.current?.contains(e.target)) return;
      close();
    };
    window.addEventListener('resize', place);
    window.addEventListener('scroll', onScroll, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', onScroll, true);
    };
  }, [open, place, close]);

  // Focus moves to the first enabled item once the menu is positioned (hidden elements cannot focus).
  useEffect(() => {
    if (!open || !pos) return;
    const first = menuRef.current?.querySelector<HTMLElement>('[role^="menuitem"]:not(:disabled)');
    if (first && !menuRef.current?.contains(document.activeElement)) first.focus();
  }, [open, pos]);

  const onMenuKeyDown = (e: React.KeyboardEvent<HTMLElement>): void => {
    if (e.key === 'Escape') {
      // Only the menu closes: an enclosing modal must not see this key.
      e.preventDefault();
      e.stopPropagation();
      close();
      triggerRef.current?.focus();
      return;
    }
    if (e.key === 'Tab') {
      close();
      return;
    }
    const entries = Array.from(menuRef.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not(:disabled)') ?? []);
    if (entries.length === 0) return;
    const current = entries.findIndex((el) => el === document.activeElement);
    let next: number | null = null;
    if (e.key === 'ArrowDown') next = (current + 1) % entries.length;
    else if (e.key === 'ArrowUp') next = current <= 0 ? entries.length - 1 : current - 1;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = entries.length - 1;
    if (next === null) return;
    e.preventDefault();
    entries[next].focus();
  };

  useEffect(() => {
    if (!open) return;
    const isInside = (node: Node): boolean => !!rootRef.current?.contains(node) || !!menuRef.current?.contains(node);
    const onPointer = (e: MouseEvent | TouchEvent): void => {
      if (e.target instanceof Node && !isInside(e.target)) close();
    };
    const onFocusIn = (e: FocusEvent): void => {
      if (e.target instanceof Node && !isInside(e.target)) close();
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('touchstart', onPointer);
    document.addEventListener('focusin', onFocusIn);
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('touchstart', onPointer);
      document.removeEventListener('focusin', onFocusIn);
    };
  }, [open, close]);

  if (items.length === 0) return null;

  const triggerAriaLabel = attention ? `${label} (needs attention)` : label;

  return (
    <div ref={rootRef} className={`relative ${className}`} onKeyDown={open ? onMenuKeyDown : undefined}>
      <button
        ref={triggerRef}
        type="button"
        aria-label={triggerAriaLabel}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => {
          if (open) close();
          else {
            setOpen(true);
            onOpen?.();
          }
        }}
        className={
          triggerLabel
            ? `tape-deck-btn relative inline-flex w-full items-center justify-center gap-1.5 sm:gap-2 font-semibold after:absolute after:content-[''] after:inset-x-0 after:-inset-y-[2px] sm:after:hidden uppercase tracking-wider select-none rounded-[3px] transition-all duration-75 active:translate-y-[2px] text-xs px-2.5 py-1 min-h-[36px] sm:py-1.5 sm:min-h-[32px] focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] ${
                triggerTone === 'external'
                  ? 'tape-deck-btn--external'
                  : 'text-neutral-300 hover:text-white'
              }`
            : compact
              ? "relative inline-flex h-6 w-6 items-center justify-center rounded-[3px] border border-[#2a2a2a] bg-black/70 text-neutral-300 hover:text-white after:absolute after:content-[''] after:-inset-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
              : "relative inline-flex h-9 w-9 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white hover:bg-[#1c1c1c] after:absolute after:content-[''] after:-inset-[2px] sm:after:hidden focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
        }
      >
        {triggerLabel ? (
          <>
            {triggerIcon && (
              <span className="inline-flex shrink-0 items-center justify-center">{triggerIcon}</span>
            )}
            <span>{triggerLabel}</span>
          </>
        ) : (
          triggerIcon ?? <MoreVertical className={compact ? 'h-3.5 w-3.5' : 'h-5 w-5'} />
        )}
        {triggerBadge ? (
          <span aria-hidden="true" className="pointer-events-none absolute top-1 right-1 flex items-center justify-center">
            {triggerBadge}
          </span>
        ) : attention ? (
          <span
            aria-hidden="true"
            className="absolute top-1.5 right-1.5 h-1.5 w-1.5 rounded-full bg-[#e5a00d]"
          />
        ) : null}
      </button>
      {open &&
        createPortal(
        <div
          id={menuId}
          ref={menuRef}
          role="menu"
          aria-label={label}
          style={{ top: pos?.top ?? 0, right: pos?.right ?? 0, visibility: pos ? 'visible' : 'hidden' }}
          onScroll={updateScrollCues}
          className="fixed z-[70] max-h-[calc(100dvh-2rem)] max-w-[calc(100vw-2rem)] overflow-y-auto min-w-[11rem] rounded-[4px] border border-[#2a2a2a] bg-[#181818] py-1 shadow-[0_8px_20px_rgba(0,0,0,0.6)]"
        >
          <div
            aria-hidden="true"
            className={`pointer-events-none sticky top-0 z-10 -mb-5 h-5 bg-gradient-to-b from-[#181818] to-transparent transition-opacity duration-150 motion-reduce:transition-none ${
              canScrollUp ? 'opacity-100' : 'opacity-0'
            }`}
          />
          {items.map((item, index) => {
            if (item.heading) {
              return (
                <div
                  key={item.key}
                  role="presentation"
                  className={`px-3 pb-1 pt-2 text-micro font-mono font-bold uppercase tracking-wider text-neutral-500 ${
                    index > 0 ? 'mt-1 border-t border-[#2a2a2a]' : ''
                  }`}
                >
                  {item.label}
                </div>
              );
            }
            const hasChildren = Boolean(item.children && item.children.length > 0);
            const isExpanded = hasChildren && expandedKeys.has(item.key);
            if (hasChildren) {
              return (
                <React.Fragment key={item.key}>
                  <button
                    type="button"
                    role="menuitem"
                    aria-expanded={isExpanded}
                    disabled={item.disabled}
                    title={item.title}
                    onClick={() => toggleExpanded(item.key)}
                    className={`flex min-h-[36px] w-full items-center gap-2 px-3 text-left text-xs font-mono ${
                      item.highlight ? 'text-[#e5a00d]' : 'text-neutral-200'
                    } hover:bg-[#1c1c1c] disabled:opacity-50 focus:outline-none focus-visible:bg-[#1c1c1c]`}
                  >
                    {item.icon}
                    <span className="flex-1">{item.label}</span>
                    {isExpanded ? (
                      <ChevronDown className="h-3.5 w-3.5 shrink-0 text-neutral-400" />
                    ) : (
                      <ChevronRight className="h-3.5 w-3.5 shrink-0 text-neutral-400" />
                    )}
                  </button>
                  {isExpanded &&
                    item.children?.map((child) => (
                      <button
                        key={child.key}
                        data-menu-group={item.key}
                        type="button"
                        role={child.checked === undefined ? 'menuitem' : 'menuitemcheckbox'}
                        aria-checked={child.checked}
                        disabled={child.disabled}
                        title={child.title}
                        onClick={() => {
                          if (!child.keepOpen) close();
                          child.onSelect();
                        }}
                        className={`flex min-h-[36px] w-full items-center gap-2 pl-7 pr-3 text-left text-xs font-mono ${
                          child.highlight ? 'text-[#e5a00d]' : 'text-neutral-200'
                        } hover:bg-[#1c1c1c] disabled:opacity-50 focus:outline-none focus-visible:bg-[#1c1c1c]`}
                      >
                        {child.icon}
                        <span className="flex-1">{child.label}</span>
                        {child.checked !== undefined && (
                          <span className={child.checked ? 'text-[#e5a00d]' : 'text-neutral-500'}>
                            {child.checked ? 'On' : 'Off'}
                          </span>
                        )}
                      </button>
                    ))}
                </React.Fragment>
              );
            }
            return (
              <button
                key={item.key}
                type="button"
                role={item.checked === undefined ? 'menuitem' : 'menuitemcheckbox'}
                aria-checked={item.checked}
                disabled={item.disabled}
                title={item.title}
                onClick={() => {
                  if (!item.keepOpen) close();
                  item.onSelect();
                }}
                className={`flex min-h-[36px] w-full items-center gap-2 px-3 text-left text-xs font-mono ${
                  item.highlight ? 'text-[#e5a00d]' : 'text-neutral-200'
                } hover:bg-[#1c1c1c] disabled:opacity-50 focus:outline-none focus-visible:bg-[#1c1c1c]`}
              >
                {item.icon}
                <span className="flex-1">{item.label}</span>
                {item.checked !== undefined && (
                  <span className={item.checked ? 'text-[#e5a00d]' : 'text-neutral-500'}>{item.checked ? 'On' : 'Off'}</span>
                )}
              </button>
            );
          })}
          <div
            aria-hidden="true"
            className={`pointer-events-none sticky bottom-0 z-10 -mt-6 flex h-6 items-end justify-center bg-gradient-to-t from-[#181818] to-transparent transition-opacity duration-150 motion-reduce:transition-none ${
              canScrollDown ? 'opacity-100' : 'opacity-0'
            }`}
          >
            <ChevronDown className="h-3.5 w-3.5 text-neutral-400" />
          </div>
        </div>,
        document.body
      )}
    </div>
  );
};
