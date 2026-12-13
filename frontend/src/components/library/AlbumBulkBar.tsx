import React, { useId, useState } from 'react';
import { Ban, BookmarkPlus, Loader2, Search, X } from 'lucide-react';
import { ConfirmDialog, TapeDeckButton } from '@/components/ui';
import type { AlbumBulkEditChange, AlbumPhysicalChange } from '@/hooks/useAlbumBulkEdit';
import type { UseAlbumBulkActionsReturn } from '@/hooks/useAlbumBulkActions';
import { PHYSICAL_FORMATS, PHYSICAL_PLANS, isPhysicalFormat, isPhysicalPlan } from './physical';
import type { PhysicalFormat, PhysicalPlan } from '@/types/models';
import { BulkEditSheet, BulkField, bulkSelectClass } from './BulkEditSheet';
import { AddToCollectionModal } from './AddToCollectionModal';

type MonitoredChoice = '' | 'true' | 'false';

type CollectingChoice = '' | 'on' | 'off';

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
  onApply?: (monitored: boolean) => Promise<boolean>;
  /** Albums only: when given, the bar also offers the At home and Digital copy fields. */
  onApplyPhysical?: (change: AlbumPhysicalChange) => Promise<boolean>;
  /** Albums only: sends monitored, collecting, and physical changes in one combined bulk-edit request. */
  onApplyEdit?: (change: AlbumBulkEditChange) => Promise<boolean>;
  /**
   * Albums only: when given, the bar also offers Getting it myself, Search selected, Exclude and Add to Collection
   * for the selection these actions were built for.
   */
  actions?: UseAlbumBulkActionsReturn;
}

/**
 * Mass editor for a selection of albums or tracks (explicit ids; "all" is resolved client-side by paging
 * the filtered list). The bulk edit covers monitored, Getting it myself and At home; there is no quality profile.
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
  onApplyEdit,
  actions,
}) => {
  const uid = useId();
  const [collecting, setCollecting] = useState<CollectingChoice>('');
  const [excluding, setExcluding] = useState<boolean>(false);
  const [excludeReason, setExcludeReason] = useState<string>('');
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
  const hasPhysical = (onApplyEdit !== undefined || onApplyPhysical !== undefined) && Object.keys(physicalChange).length > 0;
  const hasMonitored = monitored !== '';
  const hasCollecting = actions !== undefined && collecting !== '';
  const barBusy = busy || (actions?.busy ?? false);

  const handleConfirm = async (): Promise<void> => {
    let ok = true;
    if (onApplyEdit) {
      ok = await onApplyEdit({
        ...(hasMonitored ? { monitored: monitored === 'true' } : {}),
        ...(hasCollecting ? { collecting: collecting === 'on' } : {}),
        ...physicalChange,
      });
    } else {
      if (hasMonitored && onApply && !(await onApply(monitored === 'true'))) ok = false;
      if (ok && hasPhysical && onApplyPhysical && !(await onApplyPhysical(physicalChange))) ok = false;
      if (ok && hasCollecting && actions && !(await actions.setCollecting(collecting === 'on'))) ok = false;
    }
    if (ok) {
      setCollecting('');
      setMonitored('');
      setAtHome('');
      setPlan('');
    }
    setConfirming(false);
  };

  const summary = [
    hasMonitored ? `${monitored === 'true' ? 'Monitored' : 'Unmonitored'}` : null,
    atHome === 'clear' ? 'At home: cleared' : atHome !== '' ? `At home: ${addLabel(PHYSICAL_FORMATS.find((f) => f.value === atHome)?.label ?? atHome)}` : null,
    hasCollecting ? `Getting it myself: ${collecting === 'on' ? 'on' : 'off'}` : null,
    plan !== '' ? `Digital copy: ${PHYSICAL_PLANS.find((p) => p.value === plan)?.label ?? plan}` : null,
  ].filter((s): s is string => s !== null);

  return (
    <>
      <BulkEditSheet
        ariaLabel={`Bulk edit ${noun}`}
        countLabel={`${count.toLocaleString()} selected`}
        applyDisabled={count === 0 || (!hasMonitored && !hasPhysical && !hasCollecting) || selectBusy}
        busy={barBusy}
        onApply={() => setConfirming(true)}
        actions={
          actions ? (
            <>
              <TapeDeckButton
                type="button"
                size="sm"
                collapseLabel
                icon={<Search className="h-3.5 w-3.5" />}
                disabled={count === 0 || barBusy}
                title="Search for the missing songs of the selected albums"
                onClick={() => void actions.searchSelected()}
              >
                Search selected
              </TapeDeckButton>
              <TapeDeckButton
                type="button"
                size="sm"
                collapseLabel
                icon={<BookmarkPlus className="h-3.5 w-3.5 text-[#e5a00d]" />}
                disabled={count === 0 || barBusy}
                title="Add the selected albums to a collection"
                onClick={() => void actions.picker.openBulk(actions.selectedIds)}
              >
                Add to Collection…
              </TapeDeckButton>
              <TapeDeckButton
                type="button"
                size="sm"
                variant="danger"
                collapseLabel
                icon={<Ban className="h-3.5 w-3.5" />}
                disabled={count === 0 || barBusy}
                title="Exclude the selected albums"
                onClick={() => setExcluding(true)}
              >
                Exclude…
              </TapeDeckButton>
            </>
          ) : undefined
        }
        headerActions={
          <>
            <TapeDeckButton
              type="button"
              size="sm"
              onClick={onSelectAll}
              disabled={barBusy || selectBusy}
              icon={selectBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
            >
              {selectLabel}
            </TapeDeckButton>
            <TapeDeckButton type="button" size="sm" onClick={onClear} disabled={count === 0 || barBusy}>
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
            disabled={barBusy}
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
        {actions && (
          <BulkField id={`${uid}-collecting`} label="Getting it myself">
            <select
              id={`${uid}-collecting`}
              name="bulk-collecting"
              value={collecting}
              disabled={barBusy}
              onChange={(e) => {
                const v = e.target.value;
                if (v === '' || v === 'on' || v === 'off') setCollecting(v);
              }}
              className={bulkSelectClass}
            >
              <option value="">No change</option>
              <option value="on">On</option>
              <option value="off">Off</option>
            </select>
          </BulkField>
        )}
        {(onApplyEdit || onApplyPhysical) && (
          <>
            <BulkField id={`${uid}-at-home`} label="At home">
              <select
                id={`${uid}-at-home`}
                name="bulk-at-home"
                value={atHome}
                disabled={barBusy}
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
                disabled={barBusy}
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
        busy={barBusy}
        onConfirm={() => void handleConfirm()}
        onCancel={() => setConfirming(false)}
      >
        <p className="font-mono text-xs text-white">
          {`Set ${targetLabel}: ${summary.join(', ')}`}
        </p>
      </ConfirmDialog>
      {actions && (
        <>
          <ConfirmDialog
            isOpen={excluding}
            title={`Exclude ${targetLabel}?`}
            confirmLabel="Exclude"
            busy={actions.busy}
            onConfirm={() => {
              void actions.excludeSelected(excludeReason).then((ok) => {
                if (ok) {
                  setExcludeReason('');
                  setExcluding(false);
                }
              });
            }}
            onCancel={() => {
              setExcludeReason('');
              setExcluding(false);
            }}
          >
            <div className="space-y-4">
              <p className="text-xs sm:text-sm font-mono text-neutral-300">
                TrackSeerr will never search for, request or add these albums again, including from playlists and lists.
                They are unmonitored now. You can remove an exclusion later in Activity &rarr; Exclusions.
              </p>
              <div className="space-y-1.5">
                <label
                  htmlFor={`${uid}-exclude-reason`}
                  className="block text-xs font-mono uppercase tracking-wider text-neutral-400"
                >
                  Reason (optional)
                </label>
                <input
                  id={`${uid}-exclude-reason`}
                  name="bulk-exclusion-reason"
                  type="text"
                  value={excludeReason}
                  onChange={(e) => setExcludeReason(e.target.value)}
                  disabled={actions.busy}
                  placeholder="e.g. Disliked artist, low quality release"
                  className="w-full h-9 sm:h-8 px-2.5 text-compact font-mono bg-[#0d0d0d] border border-[#2a2a2a] rounded-[3px] text-neutral-200 placeholder:text-neutral-600 focus:border-[#e5a00d] focus:outline-none transition-colors"
                />
              </div>
            </div>
          </ConfirmDialog>
          {actions.picker.bulkIds !== null && <AddToCollectionModal picker={actions.picker} />}
        </>
      )}
    </>
  );
};
