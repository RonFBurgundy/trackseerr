import React, { useId, useState } from 'react';
import { MachinedCard, SegmentedChoice, type SegmentedChoiceOption } from '@/components/ui';
import {
  applyUiScale,
  isUiScaleChoice,
  readUiScaleChoice,
  writeUiScaleChoice,
  type UiScaleChoice,
} from '@/lib';

const UI_SCALE_OPTIONS: ReadonlyArray<SegmentedChoiceOption> = [
  { id: 'auto', label: 'Auto' },
  { id: '100', label: '100%' },
  { id: '115', label: '115%' },
  { id: '130', label: '130%' },
];

export const DisplayCard: React.FC = () => {
  const [choice, setChoice] = useState<UiScaleChoice>(() => readUiScaleChoice());
  const labelId = useId();

  const handleChange = (next: string): void => {
    if (!isUiScaleChoice(next)) return;
    writeUiScaleChoice(next);
    applyUiScale(next);
    setChoice(next);
  };

  return (
    <MachinedCard className="p-3 sm:p-6 space-y-3">
      <h3 className="text-sm font-bold uppercase tracking-wider">Display</h3>
      <div className="space-y-2">
        <p id={labelId} className="text-xs font-mono uppercase text-[var(--text-secondary)]">
          Interface size
        </p>
        <SegmentedChoice
          name="ui-scale"
          ariaLabel="Interface size"
          options={UI_SCALE_OPTIONS}
          value={choice}
          onChange={handleChange}
        />
        <p className="text-[11px] text-neutral-400">
          Makes all text and controls bigger in this browser only. Auto picks 115% on very wide or high-resolution screens. Your browser&apos;s zoom (Ctrl +) also works.
        </p>
      </div>
    </MachinedCard>
  );
};
