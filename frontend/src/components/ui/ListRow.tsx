import React, { useId, useLayoutEffect, useRef, useState } from 'react';
import { useMediaQuery } from '@/hooks/useMediaQuery';
import { isRowToggleClick } from '../lists/rowClick';
import { ChevronDown } from 'lucide-react';
import { MonitorLed, type MonitorLedState } from './MonitorLed';
import { OPEN_TEXT_CLASS } from './openText';
import { OverflowMenu, type OverflowMenuItem } from './OverflowMenu';
import { TactileSwitch } from './TactileSwitch';
import { TapeDeckButton } from './TapeDeckButton';

export interface ListRowAction {
  key: string;
  label: string;
  icon?: React.ReactNode;
  variant?: 'default' | 'amber' | 'danger';
  disabled?: boolean;
  title?: string;
  /** Reflects a toggled state (a checkable menu row). */
  checked?: boolean;
  /** A section heading in the ⋮ menu: not a real action, never shown as a key. */
  heading?: boolean;
  onSelect: () => void;
}

export interface ListRowMonitor {
  state: MonitorLedState;
  /** Explicit toggle state when the LED reflects a richer state (e.g. done/missing/active). */
  checked?: boolean;
  onToggle?: () => void;
  disabled?: boolean;
  disabledReason?: string;
  label: string;
}

export interface ListRowProps {
  title: React.ReactNode;
  titleText?: string;
  subtitle?: React.ReactNode;
  leading?: React.ReactNode;
  chips?: React.ReactNode;
  trailing?: React.ReactNode;
  monitor?: ListRowMonitor;
  actions?: ListRowAction[];
  primaryActionKey?: string;
  tone?: 'default' | 'attention' | 'dim';
  details?: React.ReactNode;
  expanded?: boolean;
  onExpandedChange?: (open: boolean) => void;
  defaultExpanded?: boolean;
  className?: string;
  as?: 'li' | 'div';
}

const TONE_CLASSES: Record<NonNullable<ListRowProps['tone']>, string> = {
  default: 'border-[#222222] bg-[#141414]',
  attention: 'border-[#e5a00d]/40 bg-[#e5a00d]/10',
  dim: 'border-[#222222] bg-[#141414] opacity-60',
};

export const ListRow: React.FC<ListRowProps> = React.memo(({
  title,
  titleText,
  subtitle,
  leading,
  chips,
  trailing,
  monitor,
  actions,
  primaryActionKey,
  tone = 'default',
  details,
  expanded,
  onExpandedChange,
  defaultExpanded = false,
  className = '',
  as = 'div',
}) => {
  const Tag = as;
  const detailsId = useId();
  const isDesktop = useMediaQuery('(min-width: 1024px)');
  const [internalExpanded, setInternalExpanded] = useState(defaultExpanded);
  const [textOpen, setTextOpen] = useState(false);
  const [clippable, setClippable] = useState(false);
  const textBlockRef = useRef<HTMLDivElement>(null);
  const isControlled = expanded !== undefined;
  const open = isControlled ? expanded : internalExpanded;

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

  const toggleExpanded = () => {
    const next = !open;
    if (!isControlled) {
      setInternalExpanded(next);
    }
    onExpandedChange?.(next);
  };
  const primaryAction = actions && actions.length > 0
    ? (primaryActionKey ? actions.find((a) => a.key === primaryActionKey) : undefined) ??
      actions.find((a) => a.variant === 'amber')
    : undefined;
  const secondaryActions = actions
    ? (primaryAction ? actions.filter((a) => a !== primaryAction) : actions)
    : [];

  const monitorChecked = monitor
    ? (monitor.checked ?? (monitor.state !== 'unmonitored' && monitor.state !== 'excluded'))
    : false;

  const phoneMenuItems: OverflowMenuItem[] = [
    ...(monitor
      ? [
          {
            key: 'monitor',
            label: monitor.state === 'excluded' ? 'Excluded' : 'Monitored',
            checked: monitorChecked,
            disabled: monitor.disabled || monitor.state === 'excluded' || !monitor.onToggle,
            title: monitor.disabledReason,
            onSelect: monitor.onToggle ?? (() => {}),
          },
        ]
      : []),
    ...(actions ?? []).map((a) => ({
      key: a.key,
      label: a.label,
      icon: a.icon,
      disabled: a.disabled,
      title: a.title,
      checked: a.checked,
      heading: a.heading,
      highlight: a.variant === 'amber',
      onSelect: a.onSelect,
    })),
  ];

  const soloPhoneAction = phoneMenuItems.length === 1 && !monitor && actions?.length === 1 ? actions[0] : undefined;

  return (
    <Tag
      className={`rounded-[3px] border min-w-0 ${TONE_CLASSES[tone]} ${className}`}
    >
      <div
        className={`flex items-center gap-2 sm:gap-3 px-2.5 py-1.5 min-w-0${details ? ' lg:cursor-pointer' : ''}`}
        onClick={
          details && isDesktop
            ? (e: React.MouseEvent<HTMLElement>) => {
                if (isRowToggleClick(e)) toggleExpanded();
              }
            : undefined
        }
      >
      {leading && <div className="shrink-0">{leading}</div>}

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
        <div className="flex items-center gap-1.5 min-w-0">
          <p
            data-clip
            className={`text-sm text-white min-w-0 ${textOpen ? 'whitespace-normal break-words' : 'truncate'}`}
            title={titleText}
          >
            {title}
          </p>
        </div>
        {(subtitle || chips) && (
          <div className="flex items-center gap-1.5 min-w-0">
            {subtitle && (
              <span
                data-clip
                className={`text-xs text-neutral-400 min-w-0 ${textOpen ? 'whitespace-normal break-words' : 'truncate'}`}
              >
                {subtitle}
              </span>
            )}
            {chips && (
              <div className="sm:hidden flex shrink-0 gap-1 ml-auto">{chips}</div>
            )}
          </div>
        )}
      </div>

      {chips && (
        <div className="hidden sm:flex items-center justify-end gap-1 shrink-0">{chips}</div>
      )}

      {primaryAction && (
        <div className="hidden sm:flex items-center gap-1.5 shrink-0">
          <TapeDeckButton
            key={primaryAction.key}
            type="button"
            size="xs"
            variant={primaryAction.variant}
            icon={primaryAction.icon}
            disabled={primaryAction.disabled}
            title={primaryAction.title}
            onClick={primaryAction.onSelect}
          >
            {primaryAction.label}
          </TapeDeckButton>
        </div>
      )}

      {monitor && (
        <span className="inline-flex items-center gap-2 shrink-0">
          <MonitorLed state={monitor.state} />
          <span className="hidden sm:inline-flex">
            <TactileSwitch
              checked={monitorChecked}
              disabled={monitor.disabled || monitor.state === 'excluded' || !monitor.onToggle}
              variant={monitor.state === 'excluded' ? 'danger' : 'default'}
              title={monitor.disabledReason}
              ariaLabel={monitor.label}
              onChange={() => monitor.onToggle?.()}
            />
          </span>
        </span>
      )}

      {trailing && <div className="shrink-0">{trailing}</div>}

      {secondaryActions.length > 0 && (
        <div className="hidden sm:flex shrink-0">
          <OverflowMenu
            label={`More actions for ${titleText ?? 'item'}`}
            items={secondaryActions.map((a) => ({
              key: a.key,
              label: a.label,
              icon: a.icon,
              disabled: a.disabled,
              title: a.title,
              checked: a.checked,
              heading: a.heading,
              highlight: a.variant === 'amber',
              onSelect: a.onSelect,
            }))}
          />
        </div>
      )}

      {soloPhoneAction && (
        <div className="sm:hidden flex items-center shrink-0">
          <TapeDeckButton
            type="button"
            size="xs"
            variant={soloPhoneAction.variant}
            icon={soloPhoneAction.icon}
            disabled={soloPhoneAction.disabled}
            title={soloPhoneAction.title}
            onClick={soloPhoneAction.onSelect}
          >
            {soloPhoneAction.label}
          </TapeDeckButton>
        </div>
      )}

      {phoneMenuItems.length > 0 && !soloPhoneAction && (
        <div className="sm:hidden shrink-0">
          <OverflowMenu
            label={`Actions for ${titleText ?? 'item'}`}
            items={phoneMenuItems}
          />
        </div>
      )}

      {details && (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={detailsId}
          aria-label={open ? `Hide details for ${titleText ?? 'item'}` : `Show details for ${titleText ?? 'item'}`}
          onClick={toggleExpanded}
          className="inline-flex h-8 w-8 sm:h-7 sm:w-7 shrink-0 items-center justify-center rounded-[3px] text-neutral-400 hover:text-white focus:outline-none focus-visible:ring-1 focus-visible:ring-[#e5a00d]"
        >
          <ChevronDown className={`h-4 w-4 transition-transform duration-150 ${open ? 'rotate-180' : ''}`} />
        </button>
      )}
      </div>

      {open && details && (
        <div id={detailsId} className="border-t border-[#222222] px-2.5 py-2 text-xs text-neutral-300">
          {details}
        </div>
      )}
    </Tag>
  );
});

ListRow.displayName = 'ListRow';
