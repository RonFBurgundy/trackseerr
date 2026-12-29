import React, { useEffect, useRef } from 'react';
import { Loader2 } from 'lucide-react';
import { TapeDeckButton } from '@/components/ui';
import { inputClass } from '@/components/settings/formClasses';

/** Select styling shared by every bulk-editor field (matches SegmentedChoice height on desktop). */
export const bulkSelectClass = `${inputClass} sm:w-auto sm:py-1 sm:min-h-[32px] sm:text-xs`;

export interface BulkFieldProps {
  id?: string;
  label: string;
  children: React.ReactNode;
  className?: string;
}

/** Compact labelled field cell: stacked on phones, inline label-left on desktop. */
export const BulkField: React.FC<BulkFieldProps> = ({ id, label, children, className = '' }) => {
  const labelClassName =
    'mb-0.5 block truncate text-micro font-mono uppercase tracking-wider text-neutral-400 sm:mb-0 sm:shrink-0';
  return (
    <div className={`min-w-0 sm:flex sm:items-center sm:gap-1.5 ${className}`}>
      {id ? (
        <label htmlFor={id} className={labelClassName}>
          {label}
        </label>
      ) : (
        <span className={labelClassName}>{label}</span>
      )}
      {children}
    </div>
  );
};

export interface BulkEditSheetProps {
  ariaLabel: string;
  /** "12 selected" style count. */
  countLabel: string;
  /** Select-all / clear / done keys, right of the count. */
  headerActions: React.ReactNode;
  /** Optional line under the header (hints, warnings). */
  notice?: React.ReactNode;
  /** Optional row of keys that act at once (Search selected, Exclude…), under the fields. */
  actions?: React.ReactNode;
  /** The field controls; laid out as 2 columns on phones, inline from `sm`. */
  children: React.ReactNode;
  applyDisabled: boolean;
  busy: boolean;
  onApply: () => void;
}

/**
 * Shared mass-editor chrome. Phones: sticky bottom sheet above the audio player (honours
 * `--player-offset` and the safe area). Desktop: one inline card row with Apply on the right.
 */
export const BulkEditSheet: React.FC<BulkEditSheetProps> = ({
  ariaLabel,
  countLabel,
  headerActions,
  notice,
  actions,
  children,
  applyDisabled,
  busy,
  onApply,
}) => {
  const ref = useRef<HTMLElement>(null);

  // Publish the sheet height so list scrollers can pad their bottom (phones only, via CSS).
  useEffect(() => {
    const root = document.documentElement;
    const el = ref.current;
    if (!el) return undefined;
    const publish = (): void => root.style.setProperty('--bulk-sheet-offset', `${el.offsetHeight}px`);
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(el);
    return () => {
      observer.disconnect();
      root.style.removeProperty('--bulk-sheet-offset');
    };
  }, []);

  return (
  <section
    ref={ref}
    aria-label={ariaLabel}
    style={{ bottom: 'var(--player-offset, 0px)' }}
    className="fixed inset-x-0 z-30 max-h-[60dvh] overflow-y-auto space-y-2 border-t border-[#2a2a2a] bg-[#121212] p-2 pb-safe shadow-[0_-6px_16px_rgba(0,0,0,0.7)] sm:static sm:z-auto sm:max-h-none sm:overflow-visible sm:space-y-1.5 sm:border-t-0 sm:border-b sm:border-[#222222] sm:bg-transparent sm:px-0 sm:py-1.5 sm:shadow-none"
  >
    <div className="space-y-2 sm:space-y-0 sm:flex sm:flex-wrap sm:items-center sm:gap-x-3 sm:gap-y-1.5">
      <div className="flex items-center justify-between gap-2 sm:contents">
        <span className="min-w-0 truncate text-xs font-mono font-bold uppercase text-[#e5a00d] sm:order-1 sm:shrink-0">
          {countLabel}
        </span>
        <div className="flex shrink-0 items-center gap-1.5 sm:order-3 sm:ml-auto">{headerActions}</div>
      </div>
      <div className="grid grid-cols-2 items-end gap-2 sm:contents">
        <div className="contents sm:order-2 sm:flex sm:flex-wrap sm:items-center sm:gap-x-3 sm:gap-y-1.5">
          {children}
        </div>
        <div className="col-span-2 sm:order-4 sm:shrink-0">
          <TapeDeckButton
            type="button"
            size="sm"
            variant="amber"
            disabled={applyDisabled || busy}
            onClick={onApply}
            className="w-full sm:w-auto"
            icon={busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
          >
            Apply
          </TapeDeckButton>
        </div>
      </div>
    </div>
    {actions && <div className="flex flex-wrap items-center gap-1.5">{actions}</div>}
    {notice}
  </section>
  );
};
