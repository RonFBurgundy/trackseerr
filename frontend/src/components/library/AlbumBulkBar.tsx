import React, { useId, useState } from 'react';
import { Loader2, X } from 'lucide-react';
import { ConfirmDialog, TapeDeckButton } from '@/components/ui';
import type { AlbumPhysicalChange } from '@/hooks/useAlbumBulkEdit';
import { PHYSICAL_FORMATS, PHYSICAL_PLANS, isPhysicalFormat, isPhysicalPlan } from './physical';
import type { PhysicalFormat, PhysicalPlan } from '@/types/models';
import { BulkEditSheet, BulkField, bulkSelectClass } from './BulkEditSheet';

type MonitoredChoice = '' | 'true' | 'false';

type AtHomeChoice = '' | 'clear' | PhysicalFormat;
type PlanChoice = '' | PhysicalPlan;

function isMonitoredChoice(v: string): v is MonitoredChoice {
  return v === '' || v === 'true' || v === 'false';
}

/** "CD" -> "Add CD", "Vinyl" -> "Add vinyl". */
function addLabel(label: string): string {
  return `Add ${label === 'CD' ? label : label.toLowerCase()}`;
}

export interface AlbumBulkBarProps {
  count: number;
  busy: boolean;
  /** Plural noun for the labels. Default `albums`. */
  noun?: string;
  /** True while the full filtered selection is being fetched. */
  selectBusy?: boolean;
  /** Label for the select-everything key, e.g. "All 120 albums". */
  selectLabel: string;
  onSelectAll: () => void;
  onClear: () => void;
  onDone: () => void;
  /** Sends the change; resolves true when the server applied it. The selection stays so edits can be chained. */
  onApply: (monitored: boolean) => Promise<boolean>;
  /** Albums only: when given, the bar also offers the At home and Digital copy fields. */
  onApplyPhysical?: (change: AlbumPhysicalChange) => Promise<boolean>;
}

/**
 * Mass editor for a selection of albums or tracks (explicit ids; "all" is resolved client-side by paging
 * the filtered list). The backend bulk endpoints for both accept only `monitored`: no quality profile.
 */
export const AlbumBulkBar: React.FC<AlbumBulkBarProps> = ({
  count,
  busy,
  noun = 'albums',
  selectBusy = false,
  selectLabel,
  onSelectAll,
  onClear,
  onDone,
  onApply,
  onApplyPhysical,
}) => {
  const uid = useId();
  const [monitored, setMonitored] = useState<MonitoredChoice>('');
  const [atHome, setAtHome] = useState<AtHomeChoice>('');
  const [plan, setPlan] = useState<PlanChoice>('');
  const [confirming, setConfirming] = useState<boolean>(false);
  const singular = noun.endsWith('s') ? noun.slice(0, -1) : noun;
  const targetLabel = `${count.toLocaleString()} ${count === 1 ? singular : noun}`;

  const physicalChange: AlbumPhysicalChange = {
    ...(atHome === 'clear' ? { formats: [] } : atHome !== '' ? { formats: [atHome] } : {}),
    ...(plan !== '' ? { plan } : {}),
  };
  const hasPhysical = onApplyPhysical !== undefined && Object.keys(physicalChange).length > 0;
  const hasMonitored = monitored !== '';

  const handleConfirm = async (): Promise<void> => {
    let ok = true;
    if (hasMonitored && !(await onApply(monitored === 'true'))) ok = false;
    if (ok && hasPhysical && onApplyPhysical && !(await onApplyPhysical(physicalChange))) ok = false;
    if (ok) {
      setMonitored('');
      setAtHome('');
      setPlan('');
    }
    setConfirming(false);
  };

  const summary = [
    hasMonitored ? `${monitored === 'true' ? 'Monitored' : 'Unmonitored'}` : null,
    atHome === 'clear' ? 'At home: cleared' : atHome !== '' ? `At home: ${addLabel(PHYSICAL_FORMATS.find((f) => f.value === atHome)?.label ?? atHome)}` : null,
    plan !== '' ? `Digital copy: ${PHYSICAL_PLANS.find((p) => p.value === plan)?.label ?? plan}` : null,
  ].filter((s): s is string => s !== null);

  return (
    <>
      <BulkEditSheet
        ariaLabel={`Bulk edit ${noun}`}
        countLabel={`${count.toLocaleString()} selected`}
        applyDisabled={count === 0 || (!hasMonitored && !hasPhysical) || selectBusy}
        busy={busy}
        onApply={() => setConfirming(true)}
        headerActions={
          <>
            <TapeDeckButton
              type="button"
              size="sm"
              onClick={onSelectAll}
              disabled={busy || selectBusy}
              icon={selectBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
            >
              {selectLabel}
            </TapeDeckButton>
            <TapeDeckButton type="button" size="sm" onClick={onClear} disabled={count === 0 || busy}>
              Clear selection
            </TapeDeckButton>
            <TapeDeckButton type="button" size="sm" onClick={onDone} icon={<X className="h-3.5 w-3.5" />}>
              Done
            </TapeDeckButton>
          </>
        }
      >
        <BulkField id={`${uid}-monitored`} label="Monitored">
          <select
            id={`${uid}-monitored`}
            name="bulk-monitored"
            value={monitored}
            disabled={busy}
            onChange={(e) => {
              if (isMonitoredChoice(e.target.value)) setMonitored(e.target.value);
            }}
            className={bulkSelectClass}
          >
            <option value="">No change</option>
            <option value="true">Monitored</option>
            <option value="false">Unmonitored</option>
          </select>
        </BulkField>
        {onApplyPhysical && (
          <>
            <BulkField id={`${uid}-at-home`} label="At home">
              <select
                id={`${uid}-at-home`}
                name="bulk-at-home"
                value={atHome}
                disabled={busy}
                onChange={(e) => {
                  const v = e.target.value;
                  if (v === '' || v === 'clear' || isPhysicalFormat(v)) setAtHome(v);
                }}
                className={bulkSelectClass}
              >
                <option value="">No change</option>
                {PHYSICAL_FORMATS.map((f) => (
                  <option key={f.value} value={f.value}>
                    {addLabel(f.label)}
                  </option>
                ))}
                <option value="clear">Clear At home</option>
              </select>
            </BulkField>
            <BulkField id={`${uid}-digital-copy`} label="Digital copy">
              <select
                id={`${uid}-digital-copy`}
                name="bulk-digital-copy"
                value={plan}
                disabled={busy}
                onChange={(e) => {
                  const v = e.target.value;
                  if (v === '' || isPhysicalPlan(v)) setPlan(v);
                }}
                className={bulkSelectClass}
              >
                <option value="">No change</option>
                {PHYSICAL_PLANS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </select>
            </BulkField>
          </>
        )}
      </BulkEditSheet>
      <ConfirmDialog
        isOpen={confirming}
        title="Apply bulk edit"
        confirmLabel="Apply"
        busy={busy}
        onConfirm={() => void handleConfirm()}
        onCancel={() => setConfirming(false)}
      >
        <p className="font-mono text-xs text-white">
          {`Set ${targetLabel}: ${summary.join(', ')}`}
        </p>
      </ConfirmDialog>
    </>
  );
};
