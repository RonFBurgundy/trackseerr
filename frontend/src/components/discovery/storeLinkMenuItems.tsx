import { ExternalLink, Headphones } from 'lucide-react';
import type { OverflowMenuItem } from '@/components/ui';
import type { StoreLinkItem } from '@/types/models';

/** Listen & buy menu rows: a loading placeholder, else one row per store (headphones when it has previews). */
export function storeLinkMenuItems(links: StoreLinkItem[], loading: boolean): OverflowMenuItem[] {
  if (loading) {
    return [{ key: 'loading-stores', label: 'Loading stores…', disabled: true, onSelect: () => {} }];
  }
  return links.map((link) => ({
    key: `store-${link.store}-${link.url}`,
    label: link.label,
    icon: link.listen ? (
      <Headphones className="h-3.5 w-3.5 text-[#e599cf]" />
    ) : (
      <ExternalLink className="h-3.5 w-3.5 text-[#e599cf]" />
    ),
    title: link.listen ? 'Has previews' : undefined,
    onSelect: () => {
      window.open(link.url, '_blank', 'noopener,noreferrer');
    },
  }));
}
