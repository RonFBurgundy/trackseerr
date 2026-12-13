import React, { useId, useState } from 'react';
import { Loader2, Save, Trash2 } from 'lucide-react';
import {
  ConfirmDialog,
  CopyBox,
  ListRow,
  MachinedCard,
  RangeSlider,
  TapeDeckButton,
} from '@/components/ui';
import { useConcertLocation, type ConcertPlace } from '@/hooks/useConcertLocation';

export interface ConcertsCardProps {
  onToast?: (msg: string, tone?: 'ok' | 'error') => void;
}

const inputClass =
  'w-full h-9 px-3 rounded-[3px] bg-[var(--bg-canvas)] border border-[var(--border-default)] text-compact text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--accent-amber)]';
const labelClass = 'block text-tiny font-mono uppercase tracking-wider text-[var(--text-secondary)]';

const placeDetail = (place: ConcertPlace): string =>
  [place.admin1, place.country].filter((part): part is string => !!part).join(', ');

export const ConcertsCard: React.FC<ConcertsCardProps> = ({ onToast }) => {
  const c = useConcertLocation(onToast);
  const baseId = useId();
  const searchId = `${baseId}-city`;
  const radiusId = `${baseId}-radius`;
  const [confirmRotate, setConfirmRotate] = useState<boolean>(false);
  const [confirmTurnOff, setConfirmTurnOff] = useState<boolean>(false);

  const currentLabel = c.picked?.label ?? c.saved?.label ?? null;

  return (
    <MachinedCard className="p-3 sm:p-6 space-y-4">
      <div>
        <h3 className="text-sm font-bold uppercase tracking-wider">Concerts near you</h3>
        <p className="text-tiny text-neutral-400 mt-1">
          Pick your city to see upcoming shows by artists in the library.
        </p>
      </div>

      {c.loading ? (
        <div className="flex items-center gap-2 text-xs font-mono text-[var(--text-muted)]">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          Loading
        </div>
      ) : (
        <>
          <div className="space-y-1">
            <label htmlFor={searchId} className={labelClass}>City</label>
            <input
              id={searchId}
              name="concert-city"
              type="text"
              autoComplete="off"
              spellCheck={false}
              value={c.query}
              onChange={(e) => c.setQuery(e.target.value)}
              placeholder="Start typing a city"
              className={inputClass}
            />
            {c.searchError && (
              <p role="alert" className="text-tiny font-mono text-[var(--status-error)]">{c.searchError}</p>
            )}
            {c.searching && !c.searchError && (
              <p className="text-tiny font-mono text-[var(--text-muted)]">Searching</p>
            )}
            {c.results.length > 0 && (
              <ul className="space-y-1 pt-1">
                {c.results.map((place) => (
                  <ListRow
                    key={`${place.label}-${place.latitude}-${place.longitude}`}
                    as="li"
                    title={place.name}
                    titleText={place.label}
                    subtitle={placeDetail(place) || undefined}
                    actions={[
                      { key: 'pick', label: 'Choose', variant: 'amber', onSelect: () => c.pick(place) },
                    ]}
                    primaryActionKey="pick"
                  />
                ))}
              </ul>
            )}
          </div>

          {currentLabel && (
            <p className="text-xs font-mono text-[var(--text-primary)]">
              {c.picked ? 'New city: ' : 'City: '}
              <span className="text-[var(--accent-amber)]">{currentLabel}</span>
            </p>
          )}

          <div className="space-y-1">
            <label htmlFor={radiusId} className={labelClass}>
              Radius <span className="text-[var(--accent-amber)] normal-case">{c.radiusKm} km</span>
            </label>
            <RangeSlider
              id={radiusId}
              name="concert-radius"
              min={5}
              max={500}
              step={5}
              value={c.radiusKm}
              onChange={c.setRadiusKm}
              ariaLabel="Radius in kilometres"
              ariaValueText={`${c.radiusKm} kilometres`}
            />
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <TapeDeckButton
              type="button"
              variant="amber"
              size="sm"
              disabled={!c.canSave}
              onClick={() => void c.save()}
              icon={c.saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
            >
              Save
            </TapeDeckButton>
            {c.saved && (
              <TapeDeckButton
                type="button"
                size="sm"
                variant="danger"
                disabled={c.saving}
                onClick={() => void c.remove()}
                icon={<Trash2 className="h-4 w-4" />}
              >
                Remove
              </TapeDeckButton>
            )}
          </div>
          {c.saved && (
            <p className="text-tiny font-mono text-[var(--text-secondary)]">
              Showing concerts within {c.saved.radius_km} km of {c.saved.label}
            </p>
          )}

          <div className="border-t border-[var(--border-subtle)] pt-4 space-y-2">
            <h4 className="text-xs font-bold uppercase tracking-wider font-mono">Calendar link</h4>
            <p className="text-tiny text-neutral-400">
              Subscribe on your phone to see the shows you saved in its calendar.
            </p>
            {c.feedUrl && (
              <div className="space-y-1">
                <CopyBox value={c.feedUrl} />
                <p className="text-tiny font-mono text-[var(--accent-amber)]">
                  Copy it now; it won&apos;t be shown again.
                </p>
              </div>
            )}
            <div className="flex flex-wrap items-center gap-2">
              {c.feedEnabled ? (
                <>
                  <TapeDeckButton
                    type="button"
                    size="sm"
                    disabled={c.feedBusy}
                    onClick={() => setConfirmRotate(true)}
                  >
                    New link
                  </TapeDeckButton>
                  <TapeDeckButton
                    type="button"
                    size="sm"
                    variant="danger"
                    disabled={c.feedBusy}
                    onClick={() => setConfirmTurnOff(true)}
                  >
                    Turn off
                  </TapeDeckButton>
                </>
              ) : (
                <TapeDeckButton
                  type="button"
                  size="sm"
                  disabled={c.feedBusy}
                  onClick={() => void c.createFeed()}
                >
                  Create link
                </TapeDeckButton>
              )}
            </div>
          </div>
        </>
      )}

      <ConfirmDialog
        isOpen={confirmRotate}
        title="Make a new calendar link?"
        confirmLabel="New link"
        busy={c.feedBusy}
        onConfirm={() => {
          void c.createFeed().finally(() => setConfirmRotate(false));
        }}
        onCancel={() => setConfirmRotate(false)}
      >
        <p>The old link stops working.</p>
      </ConfirmDialog>

      <ConfirmDialog
        isOpen={confirmTurnOff}
        title="Turn off calendar link?"
        confirmLabel="Turn off"
        busy={c.feedBusy}
        onConfirm={() => {
          void c.turnOffFeed().finally(() => setConfirmTurnOff(false));
        }}
        onCancel={() => setConfirmTurnOff(false)}
      >
        <p>Your phone calendar subscription will stop updating.</p>
      </ConfirmDialog>
    </MachinedCard>
  );
};
