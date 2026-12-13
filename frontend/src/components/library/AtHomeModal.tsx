import React, { useEffect, useId, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import type { AlbumItem, PhysicalFormat, PhysicalPlan } from '@/types/models';
import { errorMessage } from '@/services/apiClient';
import { setAlbumPhysical } from '@/services/libraryService';
import { ObsidianModal, TactileSwitch, TapeDeckButton } from '@/components/ui';
import { inputClass, labelClass } from '@/components/settings/formClasses';
import { PHYSICAL_FORMATS, PHYSICAL_PLANS, isPhysicalFormat, isPhysicalPlan } from './physical';

export interface AtHomeModalProps {
  /** The album being edited; the modal is closed while this is null. */
  album: AlbumItem | null;
  onClose: () => void;
  /** Receives the updated album after a successful save. */
  onSaved: (album: AlbumItem) => void;
  onToast: (msg: string, tone?: 'ok' | 'error') => void;
}

function defaultPlan(formats: ReadonlyArray<PhysicalFormat>, excluded: boolean): PhysicalPlan {
  if (excluded) return 'none';
  return formats.includes('cd') || formats.includes('cassette') ? 'rip' : 'download';
}

/** Records which physical copies of an album the user owns and what to do about a digital copy. */
export const AtHomeModal: React.FC<AtHomeModalProps> = ({ album, onClose, onSaved, onToast }) => {
  const planId = useId();
  const [formats, setFormats] = useState<PhysicalFormat[]>([]);
  const [plan, setPlan] = useState<PhysicalPlan>('download');
  const [planTouched, setPlanTouched] = useState<boolean>(false);
  const [busy, setBusy] = useState<boolean>(false);
  const isExcluded = album?.excluded === true;

  const seededFor = useRef<string | null>(null);
  useEffect(() => {
    if (!album) {
      seededFor.current = null;
      return;
    }
    // Seed once per opened album, not on every refresh of the same record.
    if (seededFor.current === String(album.id)) return;
    seededFor.current = String(album.id);
    const current = (album.physical_formats ?? []).filter(isPhysicalFormat);
    const excluded = album.excluded === true;
    setFormats(current);
    const savedPlan = album.physical_plan ?? '';
    if (current.length > 0 && isPhysicalPlan(savedPlan) && !(excluded && savedPlan !== 'none')) {
      setPlan(savedPlan);
      setPlanTouched(true);
    } else {
      setPlan(defaultPlan(current, excluded));
      setPlanTouched(false);
    }
  }, [album]);

  const toggleFormat = (value: PhysicalFormat, on: boolean): void => {
    const next = on ? [...formats, value] : formats.filter((f) => f !== value);
    setFormats(next);
    if (!planTouched) setPlan(defaultPlan(next, isExcluded));
  };

  const save = async (): Promise<void> => {
    if (!album) return;
    setBusy(true);
    try {
      const updated = await setAlbumPhysical(album.id, formats, formats.length > 0 ? plan : null);
      onToast(formats.length > 0 ? 'Saved what you have at home' : 'Cleared what you have at home', 'ok');
      onSaved(updated);
      onClose();
    } catch (err: unknown) {
      onToast(errorMessage(err, 'Could not save what you have at home'), 'error');
    } finally {
      setBusy(false);
    }
  };

  const activePlan = PHYSICAL_PLANS.find((p) => p.value === plan);

  return (
    <ObsidianModal
      isOpen={album !== null}
      onClose={onClose}
      historyBacked={false}
      title="At home"
      subtitle={album ? `${album.title}${album.artist_name ? ` • ${album.artist_name}` : ''}` : undefined}
      footer={
        <>
          <TapeDeckButton
            type="button"
            size="sm"
            variant="amber"
            disabled={busy || album === null}
            onClick={() => void save()}
            icon={busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : undefined}
          >
            Save
          </TapeDeckButton>
          <TapeDeckButton type="button" size="sm" disabled={busy} onClick={onClose}>
            Cancel
          </TapeDeckButton>
        </>
      }
    >
      <div className="space-y-4">
        <p className="max-w-prose text-xs font-mono text-neutral-400">
          Tick the copies you own. Untick everything to clear it.
        </p>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          {PHYSICAL_FORMATS.map((f) => (
            <TactileSwitch
              key={f.value}
              name={`at-home-${f.value}`}
              label={f.label}
              checked={formats.includes(f.value)}
              disabled={busy}
              onChange={(on) => toggleFormat(f.value, on)}
            />
          ))}
        </div>
        {formats.length > 0 && (
          <div>
            <label htmlFor={planId} className={labelClass}>
              Digital copy
            </label>
            <select
              id={planId}
              name="digital-copy"
              value={plan}
              disabled={busy}
              onChange={(e) => {
                if (isPhysicalPlan(e.target.value)) {
                  setPlan(e.target.value);
                  setPlanTouched(true);
                }
              }}
              className={inputClass}
            >
              {PHYSICAL_PLANS.map((p) => (
                <option key={p.value} value={p.value} disabled={isExcluded && p.value !== 'none'}>
                  {p.label}
                </option>
              ))}
            </select>
            {isExcluded ? (
              <p className="mt-1 text-tiny font-mono text-neutral-500">
                Excluded albums cannot download or rip; remove the exclusion first.
              </p>
            ) : (
              activePlan && <p className="mt-1 text-tiny font-mono text-neutral-500">{activePlan.hint}</p>
            )}
          </div>
        )}
      </div>
    </ObsidianModal>
  );
};
