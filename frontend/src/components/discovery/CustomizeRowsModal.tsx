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
import { useDiscoverLayout, useTasteSettings } from '@/hooks';
import type { TasteFeedbackKind } from '@/services/accountService';

/** Mirrors `LETTER_FOLD` in `trackseerr/text_fold.py` (letters NFKD does not split). */
const LETTER_FOLD: Readonly<Record<string, string>> = {
  Ø: 'O', Æ: 'AE', Œ: 'OE', Đ: 'D', Ð: 'D', Ł: 'L', Þ: 'TH',
  ø: 'o', æ: 'ae', œ: 'oe', đ: 'd', ð: 'd', ł: 'l', þ: 'th', ß: 'ss',
};

/** Same key the server makes for a genre name (`genre_key`): folded, lowercase, `-`/`_`/`/` as spaces. */
export function genreFeedbackKey(name: string): string {
  return name
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[ØÆŒĐÐŁÞøæœđðłþß]/g, (ch) => LETTER_FOLD[ch] ?? ch)
    .toLowerCase()
    .replace(/[-_/]/g, ' ')
    .split(/\s+/)
    .filter(Boolean)
    .join(' ');
}

interface UndoEntry {
  id: string;
  title: string;
  kind: TasteFeedbackKind;
  key: string;
}

export interface CustomizeRowsModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSaved: () => void;
  onUndoHidden?: (kind: 'hide_artist' | 'hide_genre', name: string) => void;
}

export const CustomizeRowsModal: React.FC<CustomizeRowsModalProps> = ({
  isOpen,
  onClose,
  onSaved,
  onUndoHidden,
}) => {
  const { rows, isLoading, error, load, save } = useDiscoverLayout();
  const [draft, setDraft] = useState<Schema<'DiscoverLayoutRow'>[]>([]);
  const taste = useTasteSettings(isOpen);
  const { data: tasteData, removeFeedback } = taste;

  const hiddenEntries: UndoEntry[] = tasteData
    ? [
        ...tasteData.hidden_artists.map((a) => ({ id: `hide_artist:${a.key}`, title: a.name, kind: 'hide_artist' as const, key: a.key })),
        ...tasteData.hidden_genres.map((g) => ({ id: `hide_genre:${g}`, title: g, kind: 'hide_genre' as const, key: genreFeedbackKey(g) })),
      ]
    : [];
  const leaningEntries: UndoEntry[] = tasteData
    ? tasteData.more_artists.map((a) => ({ id: `more_artist:${a.key}`, title: a.name, kind: 'more_artist' as const, key: a.key }))
    : [];

  const handleUndo = useCallback(
    async (entry: UndoEntry) => {
      if (await removeFeedback(entry.kind, entry.key)) {
        if (entry.kind === 'hide_artist' || entry.kind === 'hide_genre') onUndoHidden?.(entry.kind, entry.title);
        onSaved();
      }
    },
    [removeFeedback, onSaved, onUndoHidden],
  );

  const renderUndoRow = (entry: UndoEntry, label: string): React.ReactNode => (
    <ListRow
      key={entry.id}
      title={entry.title}
      titleText={entry.title}
      subtitle={entry.kind === 'hide_genre' ? 'Genre' : 'Artist'}
      actions={[{ key: 'undo', label, variant: 'amber', disabled: taste.isSaving, onSelect: () => void handleUndo(entry) }]}
    />
  );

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

      <section className="mt-5" aria-labelledby="hidden-from-discover-heading">
        <h3 id="hidden-from-discover-heading" className="mb-1.5 text-xs font-mono font-bold uppercase tracking-wider text-neutral-400">
          Hidden from Discover
        </h3>
        {taste.error && (
          <div className="mb-2 p-3 bg-red-950/40 border border-red-800/50 rounded-[4px] text-xs text-red-300 font-mono">
            {taste.error}
          </div>
        )}
        {taste.isLoading && !tasteData && <CassetteLoader size="sm" />}
        {tasteData && hiddenEntries.length === 0 && (
          <p className="text-xs font-mono text-neutral-500">Nothing hidden. Use ⋯ on a Discover card to hide an artist.</p>
        )}
        {hiddenEntries.length > 0 && (
          <ul className="space-y-1.5">{hiddenEntries.map((e) => renderUndoRow(e, 'Undo'))}</ul>
        )}
        {leaningEntries.length > 0 && (
          <>
            <h4 className="mt-4 mb-1.5 text-xs font-mono font-bold uppercase tracking-wider text-neutral-400">Leaning toward</h4>
            <ul className="space-y-1.5">{leaningEntries.map((e) => renderUndoRow(e, 'Remove'))}</ul>
          </>
        )}
      </section>
    </ObsidianModal>
  );
};
