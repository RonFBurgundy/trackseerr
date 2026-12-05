import React from 'react';
import { MonitorLed, type MonitorLedState } from './MonitorLed';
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
  onSelect: () => void;
}

export interface ListRowMonitor {
  state: MonitorLedState;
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
  className = '',
  as = 'div',
}) => {
  const Tag = as;
  const hasActions = Boolean(actions && actions.length > 0);
  const primaryAction = actions && actions.length > 0
    ? (primaryActionKey ? actions.find((a) => a.key === primaryActionKey) : undefined) ??
      actions.find((a) => a.variant === 'amber')
    : undefined;
  const secondaryActions = actions
    ? (primaryAction ? actions.filter((a) => a !== primaryAction) : actions)
    : [];

  const phoneMenuItems: OverflowMenuItem[] = [
    ...(monitor
      ? [
          {
            key: 'monitor',
            label: monitor.state === 'excluded' ? 'Excluded' : 'Monitored',
            checked: monitor.state === 'monitored',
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
      highlight: a.variant === 'amber',
      onSelect: a.onSelect,
    })),
  ];

  return (
    <Tag
      className={`flex items-center gap-2 sm:gap-3 rounded-[3px] border px-2.5 py-1.5 sm:py-1.5 min-w-0 ${TONE_CLASSES[tone]} ${className}`}
    >
      {leading && <div className="shrink-0">{leading}</div>}

      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-1.5 min-w-0">
          <p className="text-sm text-white truncate min-w-0" title={titleText}>
            {title}
          </p>
        </div>
        {(subtitle || chips) && (
          <div className="flex items-center gap-1.5 min-w-0">
            {subtitle && (
              <span className="text-xs text-neutral-400 truncate min-w-0">{subtitle}</span>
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

      {hasActions && (
        <div className="hidden sm:flex items-center gap-1.5 shrink-0">
          {primaryAction && (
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
          )}
          {secondaryActions.length > 0 && (
            <OverflowMenu
              label={`More actions for ${titleText ?? 'item'}`}
              items={secondaryActions.map((a) => ({
                key: a.key,
                label: a.label,
                icon: a.icon,
                disabled: a.disabled,
                title: a.title,
                highlight: a.variant === 'amber',
                onSelect: a.onSelect,
              }))}
            />
          )}
        </div>
      )}

      {monitor && (
        <span className="inline-flex items-center gap-2 shrink-0">
          <MonitorLed state={monitor.state} />
          <span className="hidden sm:inline-flex">
            <TactileSwitch
              checked={monitor.state === 'monitored'}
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

      {phoneMenuItems.length > 0 && (
        <div className="sm:hidden shrink-0">
          <OverflowMenu
            label={`Actions for ${titleText ?? 'item'}`}
            items={phoneMenuItems}
          />
        </div>
      )}
    </Tag>
  );
});

ListRow.displayName = 'ListRow';
