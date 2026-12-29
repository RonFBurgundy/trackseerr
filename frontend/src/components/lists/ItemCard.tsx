import React, { useId, useLayoutEffect, useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { isRowToggleClick } from './rowClick';
import { OPEN_TEXT_CLASS, OverflowMenu, SelectionCheckbox, type OverflowMenuItem } from '@/components/ui';
import type { FlatListColumn, MobileCardLayout, RowTone } from './FlatList';
import { TONE_CLASS } from './FlatList';

export interface ItemCardProps<T> {
  item: T;
  columns?: MobileCardLayout<T>;
  title?: FlatListColumn<T>;
  sub?: ReadonlyArray<FlatListColumn<T>>;
  meta?: ReadonlyArray<FlatListColumn<T>>;
  end?: ReadonlyArray<FlatListColumn<T>>;
  menu?: OverflowMenuItem[];
  menuLabel: string;
  /** Replaces the ⋮ built from `menu` (a row that owns its own menu and dialogs). */
  menuNode?: React.ReactNode;
  monitor?: React.ReactNode;
  details?: React.ReactNode | null;
  attention?: { label: string; onSelect: () => void } | null;
  tone?: RowTone;
  selectable?: boolean;
  selected?: boolean;
  onToggle?: () => void;
  expanded?: boolean;
  onToggleExpand?: () => void;
  className?: string;
}

function ItemCardInner<T>({
  item,
  columns,
  title,
  sub,
  meta,
  end,
  menu,
  menuLabel,
  menuNode,
  monitor,
  details,
  attention,
  tone,
  selectable = false,
  selected = false,
  onToggle,
  expanded = false,
  onToggleExpand,
  className = '',
}: ItemCardProps<T>): React.ReactElement | null {
  const detailsId = useId();
  const isDesktop = useMediaQuery('(min-width: 1024px)');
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

  const split: MobileCardLayout<T> | null = columns ?? (title ? {
    title,
    sub: sub ?? [],
    meta: meta ?? [],
    end: end ?? [],
  } : null);

  if (!split) return null;

  return (
    <div
      role="row"
      aria-selected={selectable ? selected : undefined}
      onClick={
        details != null && isDesktop && onToggleExpand
          ? (e: React.MouseEvent<HTMLElement>) => {
              if (isRowToggleClick(e)) onToggleExpand();
            }
          : undefined
      }
      className={`${details != null && onToggleExpand ? 'lg:cursor-pointer ' : ''}flex items-start gap-2.5 border-b border-[#1c1c1c] border-l-2 hover:bg-[#1a1a1a] px-3 py-2 sm:py-1.5 ${
        tone ? TONE_CLASS[tone] : 'border-l-transparent'
      } ${selected ? 'bg-[#e5a00d]/5' : 'bg-[#141414]'} ${className}`}
    >
      {selectable && (
        <div role="cell" className="shrink-0 flex items-center pt-0.5">
          <SelectionCheckbox
            inline
            checked={selected}
            label="Select row"
            onChange={onToggle ?? (() => {})}
          />
        </div>
      )}

      <div role="cell" className="min-w-0 flex-1 flex flex-col gap-1.5 font-mono">
        {/* Row 1: details (title · artist · album, truncating) + monitor + chevron + overflow menu */}
        <div className="flex items-start sm:items-baseline justify-between gap-2 min-w-0">
          <div
            ref={textBlockRef}
            role={clippable ? 'button' : undefined}
            tabIndex={clippable ? 0 : undefined}
            aria-expanded={clippable ? textOpen : undefined}
            className={`min-w-0 flex-1 cursor-pointer ${textOpen ? OPEN_TEXT_CLASS : ''} ${clippable ? 'focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d] rounded-[2px]' : ''}`}
            onClick={handleTextClick}
            onKeyDown={clippable ? handleTextKeyDown : undefined}
          >
            {clippable && <span className="sr-only">{textOpen ? ', expanded' : ', tap to read in full'}</span>}
            {/* ≥sm (desktop): title and sub on ONE truncating line */}
            <div className={`hidden sm:flex items-baseline ${textOpen ? 'flex-wrap' : ''} gap-1.5 min-w-0 text-sm leading-5`}>
              <div
                data-clip
                className={`font-bold text-white min-w-0 ${textOpen ? 'whitespace-normal break-words' : 'truncate shrink-0 max-w-[45%]'}`}
              >
                {split.title.render(item)}
              </div>
              {split.sub.length > 0 && (
                <div className={`flex ${textOpen ? 'flex-wrap items-baseline' : 'items-center truncate'} gap-1.5 min-w-0 text-xs text-neutral-400`}>
                  <span aria-hidden="true" className="shrink-0 text-neutral-600">&middot;</span>
                  {split.sub.map((col, idx) => (
                    <React.Fragment key={col.key}>
                      {idx > 0 && <span aria-hidden="true" className="shrink-0 text-neutral-600">&middot;</span>}
                      <span
                        data-clip
                        className={textOpen ? 'whitespace-normal break-words' : 'min-w-0 truncate flex-[1_1_0%] max-w-fit'}
                      >
                        {col.render(item)}
                      </span>
                    </React.Fragment>
                  ))}
                </div>
              )}
            </div>

            {/* <sm (mobile): title bold, wrapped to a second muted line for sub */}
            <div className="sm:hidden min-w-0">
              <div
                data-clip
                className={`font-bold text-white text-sm leading-5 ${textOpen ? 'whitespace-normal break-words' : 'truncate'}`}
              >
                {split.title.render(item)}
              </div>
              {split.sub.length > 0 && (
                <div className={`flex ${textOpen ? 'flex-wrap items-baseline' : 'items-center truncate'} gap-1.5 min-w-0 text-xs leading-4 text-neutral-400 mt-0.5`}>
                  {split.sub.map((col, idx) => (
                    <React.Fragment key={col.key}>
                      {idx > 0 && <span aria-hidden="true" className="shrink-0 text-neutral-600">&middot;</span>}
                      <span
                        data-clip
                        className={textOpen ? 'whitespace-normal break-words' : 'min-w-0 truncate flex-[1_1_0%] max-w-fit'}
                      >
                        {col.render(item)}
                      </span>
                    </React.Fragment>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="flex items-center gap-1 shrink-0 -my-1 self-center">
            {monitor}
            {details != null && (
              <button
                type="button"
                aria-label={expanded ? 'Hide details' : 'Show details'}
                aria-expanded={expanded}
                aria-controls={detailsId}
                onClick={onToggleExpand}
                className="inline-flex h-9 w-9 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
              >
                <ChevronDown className={`h-4 w-4 transition-transform duration-150 ${expanded ? 'rotate-180' : ''}`} />
              </button>
            )}
            {menuNode ??
              (menu && menu.length > 0 && <OverflowMenu items={menu} label={menuLabel} attention={!!attention} />)}
          </div>
        </div>

        {/* Row 2: meta columns on left, end columns (badges) on right */}
        {(split.end.length > 0 || split.meta.length > 0) && (
          <div className="flex items-center gap-2 text-xs min-w-0">
            {split.meta.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 min-w-0 flex-1 overflow-hidden text-neutral-400">
                {split.meta.map((c) => {
                  const rendered = c.render(item);
                  return rendered != null && rendered !== false ? (
                    <span key={c.key} className="min-w-0 max-w-full truncate">
                      {c.cardLabel && <span className="text-neutral-500">{c.cardLabel} </span>}
                      {rendered}
                    </span>
                  ) : null;
                })}
              </div>
            )}
            {split.end.length > 0 && (
              <div className="ml-auto flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1.5">
                <div className="inline-flex items-center gap-1.5 min-w-0">
                  {split.end.map((c) => (
                    <span key={c.key} className="min-w-0">
                      {c.render(item)}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {/* Expanded details */}
        {expanded && details != null && (
          <div id={detailsId} data-row-control className="pt-1 text-tiny font-mono text-neutral-400">
            {details}
          </div>
        )}
      </div>
    </div>
  );
}

export const ItemCard = React.memo(ItemCardInner) as typeof ItemCardInner;
