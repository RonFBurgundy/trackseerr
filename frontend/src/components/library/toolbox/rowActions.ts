import type { ListRowAction, OverflowMenuItem } from '@/components/ui';

/** Turns toolbox menu rows into ListRow actions so a list row's ⋮ shows the same grouped menu. */
export function toRowActions(items: readonly OverflowMenuItem[]): ListRowAction[] {
  // An item with children is a disclosure; a row menu can't expand it, so its own direct action stands in.
  return items.map((item) => ({
    key: item.key,
    label: item.children && item.children.length > 0 ? 'Open in media server' : item.label,
    icon: item.icon,
    disabled: item.disabled,
    title: item.title,
    checked: item.checked,
    heading: item.heading,
    onSelect: item.onSelect,
  }));
}
