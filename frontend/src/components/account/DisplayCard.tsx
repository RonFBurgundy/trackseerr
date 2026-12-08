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
  { id: '110', label: '110%' },
  { id: '120', label: '120%' },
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
          Text size
        </p>
        <SegmentedChoice
          name="ui-scale"
          ariaLabel="Text size"
          options={UI_SCALE_OPTIONS}
          value={choice}
          onChange={handleChange}
        />
        <p className="text-tiny text-neutral-400">
          Makes text bigger in this browser only; the layout stays the same. Auto picks 110% on very wide or high-resolution screens. Your browser&apos;s zoom (Ctrl +) makes everything bigger instead. Phones always use 100%.
        </p>
      </div>
    </MachinedCard>
  );
};
