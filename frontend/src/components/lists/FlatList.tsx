import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowDown, ArrowUp } from 'lucide-react';
import { useVirtualizer } from '@tanstack/react-virtual';
import type { ListSortDir } from '@/types/activity';
import type { ListKey, LiteRow, VirtualPagedList } from '@/hooks/useVirtualPagedList';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { useStickyFits } from '@/hooks/useStickyFits';
import { useFillViewportHeight } from '@/hooks/useFillViewportHeight';
import { useTrackScrollSpeed } from '@/hooks/useScrollSettled';
import { OPEN_TEXT_CLASS, SelectionCheckbox, TabStrip, TapeDeckButton, type OverflowMenuItem } from '@/components/ui';
import { ListViewportContext, type ListViewport } from './ListViewportContext';
import { ListErrorBar, ListStates } from './ListStates';
import { cancelJumpsOnUserScroll, createScrollJumper } from './scrollJump';
import { ItemCard } from './ItemCard';

export interface FlatListColumn<T> {
  key: string;
  label: string;
  /** Sortable columns send `key` as the server `sort_key`. */
  sortable?: boolean;
  /** CSS grid track for desktop, e.g. `'120px'` or `'minmax(0,1.5fr)'`. Default `minmax(0,1fr)`. */
  width?: string;
  render: (item: T) => React.ReactNode;
  /** Omitted from the mobile card. */
  hideOnMobile?: boolean;
  /**
   * Role in the compact mobile card (`mobileLayout="compact"`): `title` is the bold first line (default: the first
   * visible column), `sub` joins the muted second line, `meta` the small third line, `end` sits on the right beside
   * the row actions, `hide` drops the column. Ignored by the stacked layout.
   */
  mobile?: MobileRole;
  /** Shown only from the `xl` breakpoint up on desktop; the `lg` grid drops it to keep the core columns readable. */
  xlOnly?: boolean;
  /** Desktop: one line with ellipsis instead of wrapping; mobile is unchanged. */
  truncate?: boolean;
  /** Optional label shown before the value in card lines. */
  cardLabel?: string;
  align?: 'left' | 'right';
}

export type MobileRole = 'title' | 'sub' | 'meta' | 'end' | 'hide';

export type RowTone = 'warning' | 'error' | null;

export interface FlatListProps<T> {
  /** Memoize: row memoization compares this by reference. */
  columns: ReadonlyArray<FlatListColumn<T>>;
  /** The list state from `useVirtualPagedList`: total, loading, error, getItem, ensureRange, reload, ... */
  list: VirtualPagedList<T>;
  getKey: (item: T) => ListKey;
  sortKey: string;
  sortDir: ListSortDir;
  onSortChange: (key: string, dir: ListSortDir) => void;
  /** Selection (over loaded rows) is enabled when both are provided. */
  selectedKeys?: ReadonlySet<ListKey>;
  onSelectedKeysChange?: (next: ReadonlySet<ListKey>) => void;
  /**
   * Custom content for the leading desktop header cell. When provided, renders a leading header cell of
   * `selectColumnWidth` in place of the built-in select-all checkbox (even when `selectedKeys` is omitted).
   */
  selectHeader?: React.ReactNode;
  /** Width of the leading select column on desktop when selection or `selectHeader` is active. Default `'28px'`. */
  selectColumnWidth?: string;
  /** Custom leading cell renderer per desktop row when `selectHeader` is used without `selectedKeys`. */
  selectCell?: (item: T) => React.ReactNode;
  /** Memoize with useCallback. */
  rowActions?: (item: T) => React.ReactNode;
  actionsLabel?: string;
  actionsWidth?: string;
  /** Left-edge colour flag for a row (e.g. stalled). */
  rowTone?: (item: T) => RowTone;
  emptyMessage: string;
  emptyHint?: string;
  ariaLabel: string;
  /** Right-side rail slot; mount a `ScrubberRail` here. It reads the list viewport from context. */
  rail?: React.ReactNode;
  /** Max height of the scrolling area (CSS length). Default: fill exactly the remaining viewport height. */
  maxHeight?: string;
  /**
   * Mobile row layout. `compact` (one title line, a muted line, optional small meta line, badges and actions on the
   * right; ~64-72px per row) or `stacked` (every column on its own labelled line). Default `stacked`.
   */
  mobileLayout?: 'compact' | 'stacked';
  /** Hide the column-sort chip row on mobile (when the panel already offers a sort control). Default false. */
  hideMobileSortBar?: boolean;
  /**
   * Layout mode: `table` (default, desktop sticky-header grid, mobile card) or
   * `card` (ItemCard on all viewports without desktop grid header, with sort bar on all viewports).
   */
  layout?: 'table' | 'card';
  rowMenu?: (item: T) => OverflowMenuItem[];
  rowMenuLabel?: (item: T) => string;
  /** A row-owned ⋮ (with its own dialogs) that replaces the one built from `rowMenu`. */
  rowMenuNode?: (item: T) => React.ReactNode;
  rowMonitor?: (item: T) => React.ReactNode;
  rowDetails?: (item: T) => React.ReactNode | null;
  rowAttention?: (item: T) => { label: string; onSelect: () => void } | null;
  /** Rendered after the last row inside the scroll area. */
  footer?: React.ReactNode;
  /** Desktop table row density. Default `'normal'`. */
  density?: 'normal' | 'compact';
  /** Alternating row background on desktop table rows. Default `false`. */
  zebra?: boolean;
  /** Optional expansion block rendered below a loaded row inside its measured wrapper; return `null` to omit. */
  rowExpansion?: (item: T) => React.ReactNode | null;
  /** Optional overlay rendered inside a loaded row's measured wrapper (spanning row + expansion), receiving the sticky header height. */
  rowOverlay?: (item: T, headerHeight: number) => React.ReactNode | null;
  /** Desktop table rows: called for a click anywhere on a row (including blank space). The handler filters out controls. */
  onRowClick?: (item: T, e: React.MouseEvent<HTMLElement>) => void;
  /** Optional minimum height (px) for a loaded row's measured wrapper (row + expansion). */
  rowMinHeight?: (item: T) => number | undefined;
  /** Optional minimum width (CSS length) for the desktop table; enables horizontal scrolling instead of clipping. */
  minTableWidth?: string;
  /** Optional custom placeholder for a row whose full record has not arrived yet. */
  renderPlaceholder?: (index: number, lite: LiteRow | undefined) => React.ReactNode;
  /** Optional fixed height (px) for unloaded placeholder rows and virtualizer estimate. */
  placeholderHeight?: number;
}

export interface MobileCardLayout<T> {
  title: FlatListColumn<T>;
  sub: ReadonlyArray<FlatListColumn<T>>;
  meta: ReadonlyArray<FlatListColumn<T>>;
  end: ReadonlyArray<FlatListColumn<T>>;
}

/** Splits the columns into the compact card's lines. Null when no column can be the title. */
export function buildMobileLayout<T>(columns: ReadonlyArray<FlatListColumn<T>>): MobileCardLayout<T> | null {
  const roleOf = (c: FlatListColumn<T>): MobileRole => c.mobile ?? (c.hideOnMobile ? 'hide' : 'sub');
  const visible = columns.filter((c) => roleOf(c) !== 'hide');
  const title = visible.find((c) => c.mobile === 'title') ?? visible.find((c) => c.mobile === undefined) ?? visible[0];
  if (!title) return null;
  const rest = visible.filter((c) => c !== title);
  return {
    title,
    sub: rest.filter((c) => roleOf(c) === 'sub' || roleOf(c) === 'title'),
    meta: rest.filter((c) => roleOf(c) === 'meta'),
    end: rest.filter((c) => roleOf(c) === 'end'),
  };
}

/** Compact card heights (px): fixed so a jump to any row lands exactly. */
const COMPACT_ROW_PX = 64;
const COMPACT_ROW_META_PX = 72;

export const TONE_CLASS: Record<'warning' | 'error', string> = {
  warning: 'border-l-[#e5a00d]',
  error: 'border-l-red-500',
};

/** Used until the first measurement of the remaining viewport height. */
const FALLBACK_MAX_HEIGHT = 'clamp(360px, calc(100dvh - 240px), 1000px)';
/** Border of the list box (1px each side) that the scroll area sits inside. */
const BOX_BORDER_PX = 2;
const DESKTOP_ROW_ESTIMATE_PX = 44;
const DESKTOP_COMPACT_ROW_ESTIMATE_PX = 28;
const OVERSCAN_ROWS = 8;

const ROW_GRID =
  'flex flex-col gap-1.5 lg:gap-3 lg:items-center lg:grid lg:[grid-template-columns:var(--cols)] xl:[grid-template-columns:var(--cols-xl)] px-3 py-2.5 border-b border-[#1c1c1c] border-l-2';

interface RowProps<T> {
  item: T;
  rowKey: ListKey;
  rowIndex: number;
  columns: ReadonlyArray<FlatListColumn<T>>;
  hasSelectColumn: boolean;
  selectable: boolean;
  selected: boolean;
  onToggle: (key: ListKey) => void;
  selectCell?: (item: T) => React.ReactNode;
  rowActions?: (item: T) => React.ReactNode;
  tone: RowTone;
  density?: 'normal' | 'compact';
  zebra?: boolean;
  onRowClick?: (item: T, e: React.MouseEvent<HTMLElement>) => void;
  /** Set (below `lg`, compact layout) to render the compact card instead of the grid/stacked row. */
  card: MobileCardLayout<T> | null;
}

const SEPARATOR = <span aria-hidden="true" className="shrink-0 text-neutral-700">&middot;</span>;

function CardLine<T>({
  cols,
  item,
  className,
  wrap = false,
}: {
  cols: ReadonlyArray<FlatListColumn<T>>;
  item: T;
  className: string;
  wrap?: boolean;
}) {
  if (cols.length === 0) return null;
  return (
    <div
      data-clip
      className={`flex gap-1.5 min-w-0 ${
        wrap
          ? 'flex-wrap items-baseline whitespace-normal break-words'
          : 'items-center overflow-hidden whitespace-nowrap'
      } ${className}`}
    >
      {cols.map((c, i) => (
        <React.Fragment key={c.key}>
          {i > 0 && SEPARATOR}
          <span
            data-clip
            className={`min-w-0 ${wrap ? 'whitespace-normal break-words' : 'truncate flex-[1_1_0%] max-w-fit'}`}
          >
            {c.cardLabel && <span className="text-neutral-500">{c.cardLabel} </span>}
            {c.render(item)}
          </span>
        </React.Fragment>
      ))}
    </div>
  );
}

function CardInner<T>({
  item,
  rowKey,
  card,
  selectable,
  selected,
  onToggle,
  rowActions,
  tone,
}: RowProps<T> & { card: MobileCardLayout<T> }) {
  const [textOpen, setTextOpen] = useState(false);
  const [clippable, setClippable] = useState(false);
  const textBlockRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const el = textBlockRef.current;
    if (!el) return;
    const measure = () => {
      const clipped =
        textOpen ||
        Array.from(el.querySelectorAll<HTMLElement>('[data-clip]')).some(
          (n) => n.scrollWidth > n.clientWidth + 1,
        );
      setClippable((prev) => (prev === clipped ? prev : clipped));
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [textOpen]);

  const handleTextClick = (e: React.MouseEvent<HTMLElement>) => {
    if (e.target instanceof Element && e.target.closest('a,button,input,select,label')) return;
    const el = e.currentTarget;
    const clipped = Array.from(el.querySelectorAll<HTMLElement>('[data-clip]')).some(
      (n) => n.scrollWidth > n.clientWidth + 1,
    );
    if (textOpen || clipped) setTextOpen(!textOpen);
  };

  const handleTextKeyDown = (e: React.KeyboardEvent<HTMLElement>) => {
    if (e.target instanceof Element && e.target.closest('a,button,input,select,label')) return;
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      setTextOpen(!textOpen);
    }
  };
  const actions = rowActions ? rowActions(item) : null;
  const hasEnd = card.end.length > 0 || actions !== null;
  return (
    <div
      role="row"
      aria-selected={selectable ? selected : undefined}
      className={`flex items-center gap-2.5 px-3 border-b border-[#1c1c1c] border-l-2 hover:bg-[#1a1a1a] ${
        tone ? TONE_CLASS[tone] : 'border-l-transparent'
      } ${selected ? 'bg-[#e5a00d]/5' : 'bg-[#141414]'}`}
      style={{ minHeight: card.meta.length > 0 ? COMPACT_ROW_META_PX : COMPACT_ROW_PX }}
    >
      {selectable && (
        <div role="cell" className="shrink-0 flex items-center justify-center w-6 self-stretch">
          <SelectionCheckbox
            inline
            checked={selected}
            label="Select row"
            onChange={() => onToggle(rowKey)}
          />
        </div>
      )}
      <div
        ref={textBlockRef}
        role={clippable ? 'button' : 'cell'}
        tabIndex={clippable ? 0 : undefined}
        aria-expanded={clippable ? textOpen : undefined}
        className={`min-w-0 flex-1 overflow-hidden py-2 font-mono cursor-pointer ${textOpen ? OPEN_TEXT_CLASS : ''} ${clippable ? 'focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] rounded-[2px]' : ''}`}
        onClick={handleTextClick}
        onKeyDown={clippable ? handleTextKeyDown : undefined}
      >
        {clippable && <span className="sr-only">{textOpen ? ', expanded' : ', tap to read in full'}</span>}
        <div
          data-clip
          className={`text-sm leading-5 font-bold text-white ${textOpen ? 'whitespace-normal break-words' : 'truncate'}`}
        >
          {card.title.render(item)}
        </div>
        <CardLine cols={card.sub} item={item} className="text-xs leading-4 text-neutral-400" wrap={textOpen} />
        <CardLine cols={card.meta} item={item} className="text-micro leading-[14px] text-neutral-500" wrap={textOpen} />
      </div>
      {hasEnd && (
        <div role="cell" className="shrink-0 max-w-[55%] flex flex-wrap items-center justify-end gap-1.5 text-xs font-mono">
          {card.end.map((c) => (
            <span key={c.key} className="min-w-0">
              {c.render(item)}
            </span>
          ))}
          {actions}
        </div>
      )}
    </div>
  );
}

/** Desktop one-line cell with ellipsis; a `title` tooltip carries the full text when the cell renders a string. */
function TruncatedCell({ value }: { value: React.ReactNode }): React.ReactElement {
  return (
    <div className="min-w-0 break-words lg:truncate" title={typeof value === 'string' ? value : undefined}>
      {value}
    </div>
  );
}

function RowInner<T>(props: RowProps<T>) {
  const {
    item,
    rowKey,
    rowIndex,
    columns,
    hasSelectColumn,
    selectable,
    selected,
    onToggle,
    selectCell,
    rowActions,
    tone,
    density = 'normal',
    zebra = false,
    card,
    onRowClick,
  } = props;
  if (card) return <CardInner {...props} card={card} />;
  const isCompact = density === 'compact';
  const rowBg = selected
    ? '!bg-[#e5a00d]/5'
    : zebra && rowIndex % 2 === 0
      ? 'bg-[#111111]'
      : 'bg-[#141414]';
  return (
    <div
      role="row"
      aria-selected={selectable ? selected : undefined}
      onClick={onRowClick ? (e) => onRowClick(item, e) : undefined}
      className={`${ROW_GRID} ${onRowClick ? 'cursor-pointer' : ''} ${isCompact ? 'lg:!py-0 lg:min-h-[28px]' : ''} hover:!bg-[#1a1a1a] ${
        tone ? TONE_CLASS[tone] : 'border-l-transparent'
      } ${rowBg}`}
    >
      {hasSelectColumn && (
        <div role="cell" className="flex items-center justify-center min-h-[36px] lg:min-h-0">
          {selectable ? (
            <SelectionCheckbox
              inline
              name="select-row"
              checked={selected}
              onChange={() => onToggle(rowKey)}
              label="Select row"
            />
          ) : selectCell ? (
            selectCell(item)
          ) : null}
        </div>
      )}
      {columns.map((col, idx) => (
        <div
          key={col.key}
          role="cell"
          className={`min-w-0 font-mono ${isCompact ? 'text-xs lg:text-compact lg:py-0.5' : 'text-xs'} ${
            col.hideOnMobile
              ? col.xlOnly
                ? 'hidden xl:block'
                : 'hidden lg:block'
              : col.xlOnly
                ? 'flex lg:hidden xl:block justify-between gap-3'
                : 'flex lg:block justify-between gap-3'
          } ${col.align === 'right' ? 'lg:text-right' : ''} ${
            idx === 0
              ? isCompact
                ? 'text-white font-bold text-sm lg:text-compact'
                : 'text-white font-bold text-sm lg:text-xs'
              : 'text-neutral-300'
          }`}
        >
          {idx !== 0 && (
            <span className="lg:hidden text-micro uppercase tracking-wider text-neutral-500 shrink-0">
              {col.label}
            </span>
          )}
          {col.truncate ? (
            <TruncatedCell value={col.render(item)} />
          ) : (
            <div className="min-w-0 break-words">{col.render(item)}</div>
          )}
        </div>
      ))}
      {rowActions && (
        <div role="cell" className="flex flex-wrap items-center gap-1.5 lg:justify-end lg:min-h-0 pt-1 lg:pt-0">
          {rowActions(item)}
        </div>
      )}
    </div>
  );
}

const Row = React.memo(RowInner) as typeof RowInner;

/** Placeholder for a row whose full record has not arrived. Fixed height so it never fights the virtualizer's measurement. */
const PlaceholderRow: React.FC<{
  height: number;
  lite?: LiteRow;
  density?: 'normal' | 'compact';
  zebra?: boolean;
  rowIndex?: number;
}> = React.memo(({ height, lite, density = 'normal', zebra = false, rowIndex = 0 }) => {
  const rowBg = zebra && rowIndex % 2 === 0 ? 'bg-[#111111]' : 'bg-[#141414]';
  if (lite && (lite.title || lite.subtitle)) {
    return (
      <div
        role="row"
        aria-busy="true"
        className={`flex items-center px-3 border-b border-[#1c1c1c] border-l-2 border-l-transparent overflow-hidden ${rowBg}`}
        style={{ height }}
      >
        <div className="min-w-0 flex-1 font-mono">
          <div
            className={`truncate font-bold text-white ${
              density === 'compact' ? 'text-sm lg:text-compact' : 'text-sm lg:text-xs'
            }`}
          >
            {lite.title}
          </div>
          {lite.subtitle && (
            <div className="truncate text-xs leading-4 text-neutral-400">{lite.subtitle}</div>
          )}
        </div>
      </div>
    );
  }
  return (
    <div
      role="row"
      aria-busy="true"
      className={`flex items-center px-3 border-b border-[#1c1c1c] border-l-2 border-l-transparent ${rowBg}`}
      style={{ height }}
    >
      <div className="w-full space-y-2">
        <div className="h-2.5 w-2/5 rounded-[2px] bg-[#1d1d1d] animate-pulse" />
        <div className="h-2 w-3/5 rounded-[2px] bg-[#191919] animate-pulse lg:hidden" />
      </div>
    </div>
  );
});
PlaceholderRow.displayName = 'PlaceholderRow';

/**
 * Flat, sortable, virtualized list over a sparsely paged source. Only the rows in (and just around) the viewport are
 * mounted; rows whose page has not arrived render as skeleton placeholders. Desktop (`lg`+) is a sticky-header grid;
 * below `lg` each row collapses to a card (compact two/three-line, or stacked) with a sort bar. The scrolling area
 * fills the remaining viewport height (or `maxHeight`); a `ScrubberRail` in the `rail` slot controls it through `ListViewportContext`.
 */
export function FlatList<T>({
  columns,
  list,
  getKey,
  sortKey,
  sortDir,
  onSortChange,
  selectedKeys,
  onSelectedKeysChange,
  selectHeader,
  selectColumnWidth = '28px',
  selectCell,
  rowActions,
  actionsLabel = 'Actions',
  actionsWidth = '170px',
  rowTone,
  emptyMessage,
  emptyHint,
  ariaLabel,
  rail,
  maxHeight,
  mobileLayout = 'stacked',
  hideMobileSortBar = false,
  layout = 'table',
  rowMenu,
  rowMenuLabel,
  rowMenuNode,
  rowMonitor,
  rowDetails,
  rowAttention,
  footer,
  density = 'normal',
  zebra = false,
  rowExpansion,
  rowOverlay,
  onRowClick,
  rowMinHeight,
  minTableWidth,
  renderPlaceholder,
  placeholderHeight,
}: FlatListProps<T>): React.ReactElement {
  const { total, loading, error, getItem, getLite, ensureRange, version, generation, reload, retry, bindScroller } = list;
  const selectable = selectedKeys !== undefined && onSelectedKeysChange !== undefined;
  const hasSelectColumn = selectable || selectHeader !== undefined;
  const headerRef = useRef<HTMLDivElement | null>(null);
  const [scrollEl, setScrollEl] = useState<HTMLDivElement | null>(null);
  useTrackScrollSpeed(scrollEl);
  const [headerH, setHeaderH] = useState<number>(0);
  const isDesktop = useMediaQuery('(min-width: 1024px)');
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const fillHeight = useFillViewportHeight(wrapperRef);
  const jumperRef = useRef(createScrollJumper());

  const isCard = layout === 'card';
  const cardLayout = useMemo(
    (): MobileCardLayout<T> | null => (isCard ? buildMobileLayout(columns) : null),
    [isCard, columns]
  );

  const card = useMemo(
    (): MobileCardLayout<T> | null =>
      isCard ? null : (!isDesktop && mobileLayout === 'compact' ? buildMobileLayout(columns) : null),
    [isCard, isDesktop, mobileLayout, columns]
  );

  const [expandedKeys, setExpandedKeys] = useState<ReadonlySet<ListKey>>(new Set());
  const toggleExpand = useCallback((key: ListKey) => {
    setExpandedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }, []);

  const estimate = useMemo((): number => {
    if (placeholderHeight !== undefined) return placeholderHeight;
    if (isCard) {
      return cardLayout?.meta.length ? COMPACT_ROW_META_PX : COMPACT_ROW_PX;
    }
    if (isDesktop) return density === 'compact' ? DESKTOP_COMPACT_ROW_ESTIMATE_PX : DESKTOP_ROW_ESTIMATE_PX;
    if (card) return card.meta.length > 0 ? COMPACT_ROW_META_PX : COMPACT_ROW_PX;
    const mobileCols = columns.filter((c) => !c.hideOnMobile).length;
    return 22 + mobileCols * 24 + (rowActions ? 44 : 0) + (selectable ? 44 : 0);
  }, [placeholderHeight, isCard, cardLayout, isDesktop, density, card, columns, rowActions, selectable]);

  const virtualizer = useVirtualizer({
    count: total,
    getScrollElement: () => scrollEl,
    estimateSize: () => estimate,
    overscan: OVERSCAN_ROWS,
    scrollMargin: headerH,
    scrollPaddingStart: headerH,
  });

  useEffect(() => {
    virtualizer.measure();
  }, [virtualizer, estimate]);

  useEffect(() => {
    const el = headerRef.current;
    if (!el) return undefined;
    const update = (): void => setHeaderH(el.offsetHeight);
    update();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const scrollToOffset = useCallback(
    (index: number): void => {
      jumperRef.current.jump(() => virtualizer.scrollToIndex(index, { align: 'start' }));
    },
    [virtualizer]
  );

  useEffect(() => bindScroller(scrollToOffset), [bindScroller, scrollToOffset]);
  useEffect(() => {
    const jumper = jumperRef.current;
    return () => jumper.cancel();
  }, []);
  useEffect(() => {
    if (!scrollEl) return undefined;
    return cancelJumpsOnUserScroll(scrollEl, jumperRef.current);
  }, [scrollEl]);

  // A reset (sort/filter change, reload) goes back to the top.
  useEffect(() => {
    if (scrollEl) scrollEl.scrollTop = 0;
  }, [generation, scrollEl]);

  const virtualItems = virtualizer.getVirtualItems();
  const firstIndex = virtualItems.length > 0 ? virtualItems[0].index : -1;
  const lastIndex = virtualItems.length > 0 ? virtualItems[virtualItems.length - 1].index : -1;
  useEffect(() => {
    if (firstIndex >= 0) ensureRange(firstIndex, lastIndex);
  }, [firstIndex, lastIndex, total, version, ensureRange]);

  // `list` is rebuilt whenever its cache version changes, so this re-reads the loaded rows exactly then.
  const loaded = useMemo(() => list.getLoadedItems(), [list]);
  const selectedCount = selectedKeys ? loaded.reduce((n, it) => n + (selectedKeys.has(getKey(it)) ? 1 : 0), 0) : 0;
  const allSelected = loaded.length > 0 && selectedCount === loaded.length;

  const toggleKey = useCallback(
    (key: ListKey) => {
      if (!selectedKeys || !onSelectedKeysChange) return;
      const next = new Set(selectedKeys);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      onSelectedKeysChange(next);
    },
    [selectedKeys, onSelectedKeysChange]
  );

  const toggleAll = (): void => {
    if (!onSelectedKeysChange) return;
    onSelectedKeysChange(allSelected ? new Set() : new Set(loaded.map(getKey)));
  };

  const handleSort = (col: FlatListColumn<T>): void => {
    if (!col.sortable) return;
    onSortChange(col.key, col.key === sortKey ? (sortDir === 'asc' ? 'desc' : 'asc') : 'asc');
  };

  const buildTemplate = (cols: ReadonlyArray<FlatListColumn<T>>): string =>
    [
      hasSelectColumn ? selectColumnWidth : null,
      ...cols.map((c) => c.width ?? 'minmax(0,1fr)'),
      rowActions ? actionsWidth : null,
    ]
      .filter((t): t is string => t !== null)
      .join(' ');
  const gridVars = {
    '--cols': buildTemplate(columns.filter((c) => !c.xlOnly)),
    '--cols-xl': buildTemplate(columns),
  } as React.CSSProperties;

  const sortIndicator = (col: FlatListColumn<T>): React.ReactNode => {
    if (!col.sortable || col.key !== sortKey) return null;
    return sortDir === 'asc' ? <ArrowUp className="h-3 w-3 text-[#e5a00d]" /> : <ArrowDown className="h-3 w-3 text-[#e5a00d]" />;
  };

  const viewportHeight = virtualizer.scrollRect?.height ?? 0;
  const scrollOffset = virtualizer.scrollOffset ?? 0;
  const contentHeight = virtualizer.getTotalSize() + headerH;
  const fits = useStickyFits(contentHeight, viewportHeight, estimate);
  const atEnd = !fits && scrollOffset + viewportHeight >= contentHeight - 2;
  // Row containing the first pixel below the sticky header (+1px): the row at, or just entering, the top edge.
  const topRow = virtualItems.find((vi) => vi.end > scrollOffset + headerH + 1);
  const topIndex = topRow ? topRow.index : 0;
  const overlayRail = useMediaQuery('(max-width: 1023px)');
  const viewport = useMemo<ListViewport>(
    () => ({ scrollElement: scrollEl, topIndex, atEnd, overlayRail, total, loading, fits, scrollToOffset }),
    [scrollEl, topIndex, atEnd, overlayRail, total, loading, fits, scrollToOffset]
  );

  const hasRows = total > 0;

  return (
    <ListViewportContext.Provider value={viewport}>
      <div ref={wrapperRef} className="relative flex items-stretch gap-1.5">
        <div className="flex-1 min-w-0 border border-[#222222] rounded-[4px] bg-[#141414] overflow-hidden" style={gridVars}>
          <div
            ref={setScrollEl}
            tabIndex={0}
            role="region"
            aria-label={`${ariaLabel} (scrollable)`}
            className={`virtual-scroll relative${minTableWidth ? ' overflow-x-auto' : ''}`}
            style={{ maxHeight: maxHeight ?? (fillHeight !== null ? fillHeight - BOX_BORDER_PX : FALLBACK_MAX_HEIGHT) }}
          >
            <div style={minTableWidth ? { minWidth: minTableWidth } : undefined}>
            <div ref={headerRef} className="sticky top-0 z-10">
              {/* Desktop header */}
              {layout !== 'card' && (
                <div
                  role="row"
                  className={`hidden lg:grid lg:[grid-template-columns:var(--cols)] xl:[grid-template-columns:var(--cols-xl)] gap-3 items-center px-3 ${
                    density === 'compact' ? 'py-1' : 'py-2'
                  } bg-[#121212] border-b border-[#2a2a2a] text-micro uppercase tracking-wider text-neutral-400 font-mono`}
                >
                  {hasSelectColumn && (
                    <div role="columnheader" className="flex items-center justify-center">
                      {selectHeader !== undefined ? (
                        selectHeader
                      ) : (
                        <SelectionCheckbox
                          inline
                          name="select-all-loaded"
                          checked={allSelected}
                          onChange={toggleAll}
                          disabled={loaded.length === 0}
                          label="Select all loaded rows"
                        />
                      )}
                    </div>
                  )}
                  {columns.map((col) => (
                    <div
                      key={col.key}
                      role="columnheader"
                      aria-sort={
                        col.sortable && col.key === sortKey ? (sortDir === 'asc' ? 'ascending' : 'descending') : undefined
                      }
                      className={`${col.xlOnly ? 'hidden xl:block ' : ''}${col.align === 'right' ? 'text-right' : ''}`}
                    >
                      {col.sortable ? (
                        <button
                          type="button"
                          onClick={() => handleSort(col)}
                          className={`inline-flex items-center gap-1 uppercase tracking-wider hover:text-white ${
                            col.key === sortKey ? 'text-white' : ''
                          }`}
                        >
                          {col.label}
                          {sortIndicator(col)}
                        </button>
                      ) : (
                        col.label
                      )}
                    </div>
                  ))}
                  {rowActions && <div role="columnheader" className="text-right">{actionsLabel}</div>}
                </div>
              )}

              {/* Sort bar (all viewports when layout="card", below lg when layout="table") */}
              {(!hideMobileSortBar || selectable) && (
              <div className={`${layout === 'card' ? 'flex' : 'lg:hidden flex'} items-center gap-2 px-2 ${density === 'compact' ? 'py-1' : 'py-2'} bg-[#121212] border-b border-[#2a2a2a]`}>
                {selectable && (
                  <div className="flex items-center gap-1.5 text-micro uppercase font-mono text-neutral-400 shrink-0 min-h-[36px] pr-1">
                    <SelectionCheckbox
                      inline
                      name="select-all-loaded"
                      checked={allSelected}
                      onChange={toggleAll}
                      disabled={loaded.length === 0}
                      label="Select all loaded rows"
                    />
                    <span>All</span>
                  </div>
                )}
                {!hideMobileSortBar && columns.some((c) => c.sortable) && (
                  <TabStrip aria-label="Sort by" className="min-w-0 flex-1">
                    {columns
                      .filter((c) => c.sortable)
                      .map((col) => (
                        <TapeDeckButton
                          key={col.key}
                          size="sm"
                          active={col.key === sortKey}
                          onClick={() => handleSort(col)}
                          className="shrink-0 whitespace-nowrap"
                          aria-label={`Sort by ${col.label}`}
                          icon={sortIndicator(col)}
                        >
                          {col.label}
                        </TapeDeckButton>
                      ))}
                  </TabStrip>
                )}
              </div>
              )}
            </div>

            <ListStates
              total={total}
              loading={loading}
              error={error}
              emptyMessage={emptyMessage}
              emptyHint={emptyHint}
              onReload={reload}
            />

            {hasRows && (
              <div
                role="table"
                aria-label={ariaLabel}
                aria-busy={loading}
                aria-rowcount={total}
                className="relative w-full"
                style={{ height: virtualizer.getTotalSize() }}
              >
                {virtualItems.map((vi) => {
                  const item = getItem(vi.index);
                  const key = item !== undefined ? getKey(item) : vi.index;
                  const expansion = item !== undefined && rowExpansion ? rowExpansion(item) : null;
                  const overlay = item !== undefined && rowOverlay ? rowOverlay(item, headerH) : null;
                  const minHeight = item !== undefined && rowMinHeight ? rowMinHeight(item) : undefined;
                  return (
                    <div
                      key={vi.index}
                      data-index={vi.index}
                      ref={virtualizer.measureElement}
                      aria-rowindex={vi.index + 1}
                      className="absolute left-0 w-full"
                      style={{
                        top: vi.start - headerH,
                        ...(minHeight !== undefined ? { minHeight } : {}),
                      }}
                    >
                      {overlay}
                      {item !== undefined ? (
                        layout === 'card' && cardLayout ? (
                          <ItemCard<T>
                            item={item}
                            columns={cardLayout}
                            tone={rowTone ? rowTone(item) : null}
                            selectable={selectable}
                            selected={selectedKeys?.has(key) ?? false}
                            onToggle={() => toggleKey(key)}
                            menu={rowMenu ? rowMenu(item) : undefined}
                            menuLabel={rowMenuLabel ? rowMenuLabel(item) : 'Row actions'}
                            menuNode={rowMenuNode ? rowMenuNode(item) : undefined}
                            monitor={rowMonitor ? rowMonitor(item) : undefined}
                            details={rowDetails ? rowDetails(item) : null}
                            attention={rowAttention ? rowAttention(item) : null}
                            expanded={expandedKeys.has(key)}
                            onToggleExpand={() => toggleExpand(key)}
                          />
                        ) : (
                          <Row<T>
                            item={item}
                            rowKey={key}
                            rowIndex={vi.index}
                            columns={columns}
                            hasSelectColumn={hasSelectColumn}
                            selectable={selectable}
                            selected={selectedKeys?.has(key) ?? false}
                            onToggle={toggleKey}
                            selectCell={selectCell}
                            rowActions={rowActions}
                            tone={rowTone ? rowTone(item) : null}
                            density={density}
                            zebra={zebra}
                            onRowClick={onRowClick}
                            card={card}
                          />
                        )
                      ) : renderPlaceholder ? (
                        renderPlaceholder(vi.index, getLite(vi.index))
                      ) : (
                        <PlaceholderRow
                          height={placeholderHeight ?? estimate}
                          lite={getLite(vi.index)}
                          density={density}
                          zebra={zebra}
                          rowIndex={vi.index}
                        />
                      )}
                      {expansion}
                    </div>
                  );
                })}
              </div>
            )}
            {footer}
            </div>
          </div>
          {error !== null && hasRows && <ListErrorBar error={error} onRetry={retry} />}
        </div>
        {rail && (
          <aside
            className={overlayRail ? 'absolute right-px bottom-px z-20' : 'shrink-0 self-stretch'}
            // Overlay: starts under the sticky header so it never covers the sort chips.
            style={overlayRail ? { top: headerH + 1 } : undefined}
          >
            {rail}
          </aside>
        )}
      </div>
    </ListViewportContext.Provider>
  );
}
