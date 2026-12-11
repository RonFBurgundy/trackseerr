import type { AlbumItem, PhysicalFormat, PhysicalPlan } from '@/types/models';

export const PHYSICAL_FORMATS: ReadonlyArray<{ value: PhysicalFormat; label: string }> = [
  { value: 'cd', label: 'CD' },
  { value: 'vinyl', label: 'Vinyl' },
  { value: 'cassette', label: 'Cassette' },
  { value: 'other', label: 'Other' },
];

export const PHYSICAL_PLANS: ReadonlyArray<{ value: PhysicalPlan; label: string; hint: string }> = [
  { value: 'rip', label: "I'll rip it", hint: 'Getting it myself: no automatic downloads for this album' },
  { value: 'download', label: 'Download one too', hint: 'Look for a digital copy as usual' },
  { value: 'none', label: 'No digital copy', hint: 'The album is unmonitored and only shows the At home chip' },
];

export function isPhysicalFormat(v: string): v is PhysicalFormat {
  return PHYSICAL_FORMATS.some((f) => f.value === v);
}

export function isPhysicalPlan(v: string): v is PhysicalPlan {
  return PHYSICAL_PLANS.some((p) => p.value === v);
}

/** Short chip text for one format; cassette reads as TAPE so the chip stays narrow. */
function chipWord(format: string): string {
  return format === 'cassette' ? 'TAPE' : format.toUpperCase();
}

/** One joined chip label (`CD · VINYL`) or null when nothing is at home. */
export function physicalChipLabel(album: Pick<AlbumItem, 'physical_formats'>): string | null {
  const formats = album.physical_formats ?? [];
  if (formats.length === 0) return null;
  return formats.map(chipWord).join(' · ');
}

function capitalise(s: string): string {
  return s.charAt(0).toUpperCase() + s.slice(1);
}

const SOURCE_WORDS: Record<string, string> = {
  download: 'Downloaded',
  purchase: 'Bought',
  rip: 'Ripped',
  manual: 'Imported by hand',
  inbox: 'From inbox',
};

export interface SourceChip {
  label: string;
  title?: string;
}

/** The single neutral source chip for the album details header, or null when nothing is recorded. */
export function sourceChip(album: Pick<AlbumItem, 'file_sources' | 'file_source_stores'>): SourceChip | null {
  const sources = album.file_sources ?? [];
  if (sources.length === 0) return null;
  const stores = (album.file_source_stores ?? []).filter((s) => s.trim() !== '');
  const word = (s: string): string => {
    if (s === 'purchase' && stores.length > 0) return `Bought · ${stores.map(capitalise).join(', ')}`;
    return SOURCE_WORDS[s] ?? capitalise(s);
  };
  if (sources.length === 1) return { label: word(sources[0]) };
  return { label: 'Mixed sources', title: sources.map(word).join(', ') };
}
