import React, { useState } from 'react';
import { ChevronDown, EyeOff, FolderX } from 'lucide-react';
import { MachinedCard, TapeDeckButton } from '@/components/ui';
import { parseEditionMismatchDetail } from '@/types/libraryHealth';
import type { LibraryHealthFinding, LibraryHealthGroup } from '@/types/libraryHealth';
import { editionMismatchLine, findingsOfGroup, parentDir, sectionsByCause } from './reviewCauses';

export interface ReviewGroupListProps {
  groups: readonly LibraryHealthGroup[];
  findings: readonly LibraryHealthFinding[];
  busy: boolean;
  onDismiss: (path: string, scope: 'file' | 'folder') => Promise<void>;
  onShorten?: (findingId: string) => Promise<void>;
  /** Opens the album's page (where Change edition lives). */
  onOpenAlbum?: (albumId: string) => void;
}

const groupId = (g: LibraryHealthGroup): string => `${g.kind}|${g.cause}|${g.group_key}`;

function findingServersSuffix(detail: Record<string, unknown> | null | undefined): string {
  const raw = detail?.servers;
  if (!Array.isArray(raw)) return '';
  const names = raw
    .map((s) => {
      if (typeof s === 'string') return s;
      if (s && typeof s === 'object' && typeof (s as { name?: unknown }).name === 'string') {
        return (s as { name: string }).name;
      }
      return '';
    })
    .filter((name) => name.length > 0);
  return names.length > 1 ? ` · ${names.join(', ')}` : '';
}

/** Groups bucketed under a heading per cause; each row expands to its findings with dismiss actions. */
export const ReviewGroupList: React.FC<ReviewGroupListProps> = React.memo(({ groups, findings, busy, onDismiss, onShorten, onOpenAlbum }) => {
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());

  const toggle = (id: string): void =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="space-y-4">
      {sectionsByCause(groups).map((section) => (
        <section key={section.cause} aria-label={section.label} className="space-y-2">
          <h5 className="text-tiny font-bold uppercase tracking-widest font-mono text-[var(--text-secondary)]">
            {section.label}
            <span className="ml-2 font-normal text-[var(--text-muted)]">
              {section.groups.reduce((n, g) => n + g.count, 0)}
            </span>
          </h5>
          {section.groups.map((g) => {
            const id = groupId(g);
            const isOpen = open.has(id);
            const items = isOpen ? findingsOfGroup(findings, g) : [];
            const folder = g.group_key || parentDir(g.sample_path);
            return (
              <MachinedCard key={id} className="p-2.5 space-y-2">
                <div className="flex flex-col sm:flex-row sm:items-center gap-2">
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => toggle(id)}
                    className="flex flex-1 min-w-0 items-start gap-2 text-left"
                  >
                    <ChevronDown
                      className={`mt-0.5 h-4 w-4 shrink-0 text-[var(--text-muted)] transition-transform ${isOpen ? 'rotate-180' : ''}`}
                      aria-hidden="true"
                    />
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2">
                        <span className="text-xs font-mono font-bold text-[var(--accent-amber)]">{g.count}</span>
                        <span className="block truncate text-xs font-mono text-[var(--text-primary)]" title={g.sample_path}>
                          {g.sample_path}
                        </span>
                      </span>
                      {g.suggestion && (
                        <span className="mt-0.5 block text-tiny text-[var(--text-secondary)]">{g.suggestion}</span>
                      )}
                    </span>
                  </button>
                  {g.kind !== 'edition_mismatch' && (
                    <TapeDeckButton
                      size="sm"
                      disabled={busy}
                      onClick={() => void onDismiss(folder, 'folder')}
                      icon={<FolderX className="h-3.5 w-3.5" />}
                      title={`Dismiss everything under ${folder}`}
                    >
                      Dismiss folder
                    </TapeDeckButton>
                  )}
                </div>
                {isOpen && (
                  <ul className="border-t border-[var(--border-subtle)] pt-2 space-y-1">
                    {items.length === 0 && <li className="text-tiny font-mono text-[var(--text-muted)]">No file details available</li>}
                    {items.map((f) => {
                      const edition = f.kind === 'edition_mismatch' ? parseEditionMismatchDetail(f.detail) : null;
                      const label = edition ? editionMismatchLine(edition) : `${f.path}${findingServersSuffix(f.detail)}`;
                      return (
                      <li key={f.id} className="flex items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-tiny font-mono text-[var(--text-secondary)]" title={edition ? label : f.path}>
                          {label}
                        </span>
                        {edition && onOpenAlbum && (
                          <TapeDeckButton
                            size="sm"
                            disabled={busy}
                            onClick={() => onOpenAlbum(edition.album_id)}
                            aria-label={`Open album ${edition.album_title ?? edition.album_id}`}
                          >
                            Open album
                          </TapeDeckButton>
                        )}
                        {f.kind === 'long_name' && onShorten && (
                          <TapeDeckButton
                            size="sm"
                            disabled={busy}
                            onClick={() => void onShorten(f.id)}
                            aria-label={`Shorten name of ${f.path}`}
                          >
                            Shorten name
                          </TapeDeckButton>
                        )}
                        <TapeDeckButton
                          size="sm"
                          disabled={busy}
                          onClick={() => void onDismiss(f.path, 'file')}
                          icon={<EyeOff className="h-3.5 w-3.5" />}
                          aria-label={`Dismiss file ${f.path}`}
                        >
                          Dismiss file
                        </TapeDeckButton>
                      </li>
                      );
                    })}
                  </ul>
                )}
              </MachinedCard>
            );
          })}
        </section>
      ))}
    </div>
  );
});
ReviewGroupList.displayName = 'ReviewGroupList';
