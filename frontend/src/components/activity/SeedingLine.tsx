import React from 'react';
import type { ActivitySeeding } from '@/types/activity';
import { formatMinutes } from '@/components/lists';

export const SeedingLine: React.FC<{ seeding: ActivitySeeding }> = ({ seeding }) => {
  const ratio =
    seeding.ratio_target == null ? seeding.ratio.toFixed(2) : `${seeding.ratio.toFixed(2)} / ${parseFloat(seeding.ratio_target.toFixed(2))}`;
  const time =
    seeding.time_target_minutes == null
      ? formatMinutes(seeding.seeding_minutes)
      : `${formatMinutes(seeding.seeding_minutes)} / ${formatMinutes(seeding.time_target_minutes)}`;
  const mins = seeding.removes_in_minutes;
  const removes =
    mins === null || mins === undefined || !seeding.action || seeding.action === 'keep'
      ? null
      : mins <= 0
        ? 'removes on next check'
        : `removes in ~${formatMinutes(mins)}`;
  const text = ['Seeding', ratio, time, removes].filter(Boolean).join(' \u00b7 ');
  return (
    <span className="block max-w-full truncate text-micro font-mono text-[#e5a00d]" title={text}>
      {text}
    </span>
  );
};
