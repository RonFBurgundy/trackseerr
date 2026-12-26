import React from 'react';
import type { ActivitySeeding } from '@/types/activity';
import { formatMinutes } from '@/components/lists';

const ratioText = (seeding: ActivitySeeding): string =>
  seeding.ratio_target == null
    ? seeding.ratio.toFixed(2)
    : `${seeding.ratio.toFixed(2)} / ${parseFloat(seeding.ratio_target.toFixed(2))}`;

const timeText = (seeding: ActivitySeeding): string =>
  seeding.time_target_minutes == null
    ? formatMinutes(seeding.seeding_minutes)
    : `${formatMinutes(seeding.seeding_minutes)} / ${formatMinutes(seeding.time_target_minutes)}`;

const removesText = (seeding: ActivitySeeding): string | null => {
  const mins = seeding.removes_in_minutes;
  if (mins === null || mins === undefined || !seeding.action || seeding.action === 'keep') return null;
  return mins <= 0 ? 'removes on next check' : `removes in ~${formatMinutes(mins)}`;
};

/** "ratio / target · time / target · removes in ~X" (no "Seeding" prefix). */
export const seedingDetailText = (seeding: ActivitySeeding): string =>
  [
    ratioText(seeding),
    timeText(seeding),
    removesText(seeding),
    seeding.shared_with_pack ? 'shared with the whole pack' : null,
  ]
    .filter(Boolean)
    .join(' \u00b7 ');

/** Whole-line seeding summary for ReviewSeeding's full-width meta row (wraps, not a badge). */
export const SeedingLine: React.FC<{ seeding: ActivitySeeding }> = ({ seeding }) => (
  <span className="basis-full text-micro font-mono text-[#e5a00d] break-words" title={seedingDetailText(seeding)}>
    Seeding &middot; {seedingDetailText(seeding)}
  </span>
);
