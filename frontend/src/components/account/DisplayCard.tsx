import React, { useId, useState } from 'react';
import { MachinedCard, SegmentedChoice, type SegmentedChoiceOption } from '@/components/ui';
import {
  applyTheme,
  applyUiScale,
  isBrightnessChoice,
  isContrastChoice,
  isUiScaleChoice,
  readBrightnessChoice,
  readContrastChoice,
  readUiScaleChoice,
  writeBrightnessChoice,
  writeContrastChoice,
  writeUiScaleChoice,
  type BrightnessChoice,
  type ContrastChoice,
  type UiScaleChoice,
} from '@/lib';

const UI_SCALE_OPTIONS: ReadonlyArray<SegmentedChoiceOption> = [
  { id: 'auto', label: 'Auto' },
  { id: '100', label: '100%' },
  { id: '110', label: '110%' },
  { id: '120', label: '120%' },
  { id: '130', label: '130%' },
];

const BRIGHTNESS_OPTIONS: ReadonlyArray<SegmentedChoiceOption> = [
  { id: 'default', label: 'Default' },
  { id: 'brighter', label: 'Brighter' },
  { id: 'brightest', label: 'Brightest' },
];

const CONTRAST_OPTIONS: ReadonlyArray<SegmentedChoiceOption> = [
  { id: 'lower', label: 'Lower' },
  { id: 'default', label: 'Default' },
  { id: 'higher', label: 'Higher' },
];

export const DisplayCard: React.FC = () => {
  const [choice, setChoice] = useState<UiScaleChoice>(() => readUiScaleChoice());
  const [brightness, setBrightness] = useState<BrightnessChoice>(() => readBrightnessChoice());
  const [contrast, setContrast] = useState<ContrastChoice>(() => readContrastChoice());
  const labelId = useId();
  const brightnessLabelId = useId();
  const contrastLabelId = useId();

  const handleChange = (next: string): void => {
    if (!isUiScaleChoice(next)) return;
    writeUiScaleChoice(next);
    applyUiScale(next);
    setChoice(next);
  };

  const handleBrightnessChange = (next: string): void => {
    if (!isBrightnessChoice(next)) return;
    writeBrightnessChoice(next);
    applyTheme(next, contrast);
    setBrightness(next);
  };

  const handleContrastChange = (next: string): void => {
    if (!isContrastChoice(next)) return;
    writeContrastChoice(next);
    applyTheme(brightness, next);
    setContrast(next);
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
      <div className="space-y-2">
        <p id={brightnessLabelId} className="text-xs font-mono uppercase text-[var(--text-secondary)]">
          Brightness
        </p>
        <SegmentedChoice
          name="theme-brightness"
          ariaLabel="Brightness"
          options={BRIGHTNESS_OPTIONS}
          value={brightness}
          onChange={handleBrightnessChange}
        />
        <p className="text-tiny text-neutral-400">
          Lifts the dark backgrounds. This browser only.
        </p>
      </div>
      <div className="space-y-2">
        <p id={contrastLabelId} className="text-xs font-mono uppercase text-[var(--text-secondary)]">
          Contrast
        </p>
        <SegmentedChoice
          name="theme-contrast"
          ariaLabel="Contrast"
          options={CONTRAST_OPTIONS}
          value={contrast}
          onChange={handleContrastChange}
        />
        <p className="text-tiny text-neutral-400">
          Lower softens bright text against the background; Higher makes text stand out more. This browser only.
        </p>
      </div>
    </MachinedCard>
  );
};
