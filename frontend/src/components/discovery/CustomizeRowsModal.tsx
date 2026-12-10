import React, { useCallback, useEffect, useState } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { Schema } from '@/types/apiSchema';
import {
  CassetteLoader,
  ListRow,
  ObsidianModal,
  TactileSwitch,
  TapeDeckButton,
} from '@/components/ui';
import { useDiscoverLayout } from '@/hooks';

export interface CustomizeRowsModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSaved: () => void;
}

export const CustomizeRowsModal: React.FC<CustomizeRowsModalProps> = ({
  isOpen,
  onClose,
  onSaved,
}) => {
  const { rows, isLoading, error, load, save } = useDiscoverLayout();
  const [draft, setDraft] = useState<Schema<'DiscoverLayoutRow'>[]>([]);

  useEffect(() => {
    if (isOpen) {
      void load();
    }
  }, [isOpen, load]);

  useEffect(() => {
    setDraft(rows);
  }, [rows]);

  const handleToggle = useCallback((key: string, show: boolean) => {
    setDraft((prev) =>
      prev.map((row) => (row.key === key ? { ...row, hidden: !show } : row))
    );
  }, []);

  const handleMove = useCallback((index: number, delta: -1 | 1) => {
    setDraft((prev) => {
      const target = index + delta;
      if (target < 0 || target >= prev.length) return prev;
      const next = [...prev];
      const [item] = next.splice(index, 1);
      next.splice(target, 0, item);
      return next;
    });
  }, []);

  const handleShowAll = useCallback(() => {
    setDraft((prev) => prev.map((row) => ({ ...row, hidden: false })));
  }, []);

  const handleSave = useCallback(async () => {
    const ok = await save(draft.map(({ key, hidden }) => ({ key, hidden })));
    if (ok) {
      onClose();
      onSaved();
    }
  }, [draft, onClose, onSaved, save]);

  const footer = (
    <div className="flex items-center justify-between gap-2 w-full">
      <TapeDeckButton
        type="button"
        size="sm"
        onClick={handleShowAll}
        disabled={isLoading || draft.length === 0 || draft.every((r) => !r.hidden)}
      >
        Show all
      </TapeDeckButton>
      <div className="flex items-center gap-2">
        <TapeDeckButton type="button" size="sm" onClick={onClose} disabled={isLoading}>
          Cancel
        </TapeDeckButton>
        <TapeDeckButton
          type="button"
          size="sm"
          variant="amber"
          onClick={() => void handleSave()}
          disabled={isLoading || draft.length === 0}
        >
          Save
        </TapeDeckButton>
      </div>
    </div>
  );

  return (
    <ObsidianModal
      isOpen={isOpen}
      onClose={onClose}
      title="Customize rows"
      subtitle="Show, hide, or reorder sections in your For Me feed."
      footer={footer}
    >
      {isLoading && draft.length === 0 && (
        <div className="py-12">
          <CassetteLoader size="md" />
        </div>
      )}

      {error && (
        <div className="mb-3 p-3 bg-red-950/40 border border-red-800/50 rounded-[4px] text-xs text-red-300 font-mono">
          {error}
        </div>
      )}

      {draft.length > 0 && (
        <ul className="space-y-1.5">
          {draft.map((row, index) => (
            <ListRow
              key={row.key}
              title={row.title}
              titleText={row.title}
              tone={row.hidden ? 'dim' : 'default'}
              trailing={
                <div className="flex items-center gap-2">
                  <TactileSwitch
                    checked={!row.hidden}
                    onChange={(checked) => handleToggle(row.key, checked)}
                    ariaLabel={`Show ${row.title}`}
                    name={`show-${row.key}`}
                    disabled={isLoading}
                  />
                  <div className="flex items-center gap-1">
                    <TapeDeckButton
                      type="button"
                      size="xs"
                      onClick={() => handleMove(index, -1)}
                      disabled={isLoading || index === 0}
                      aria-label={`Move ${row.title} up`}
                      icon={<ChevronUp className="h-3.5 w-3.5" />}
                    />
                    <TapeDeckButton
                      type="button"
                      size="xs"
                      onClick={() => handleMove(index, 1)}
                      disabled={isLoading || index === draft.length - 1}
                      aria-label={`Move ${row.title} down`}
                      icon={<ChevronDown className="h-3.5 w-3.5" />}
                    />
                  </div>
                </div>
              }
            />
          ))}
        </ul>
      )}
    </ObsidianModal>
  );
};
