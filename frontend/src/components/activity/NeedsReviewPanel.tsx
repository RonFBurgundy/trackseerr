import React, { useCallback, useMemo, useState } from 'react';
import { Loader2, ScanSearch } from 'lucide-react';
import { PageLoader, TactileSwitch, TapeDeckButton } from '@/components/ui';
import { PageActionsPortal } from '@/components/layout';
import { ManualImportModal } from '@/components/manualImport';
import { formatDateTime } from '@/components/lists';
import { useLibraryHealth } from '@/hooks/useLibraryHealth';
import { useSeedCleanup } from '@/hooks/useSeedCleanup';
import { useSlskdChallenges } from '@/hooks/useSlskdChallenges';
import { useHasDownloadClients } from '@/hooks/useHasDownloadClients';
import type { UseIssuesReturn } from '@/hooks/useIssues';
import type { Navigate } from '@/hooks/useAppRoute';
import type { ManualImportScope } from '@/types/manualImport';
import type { LibraryHealthFinding, LibraryHealthRun } from '@/types/libraryHealth';
import type { ActivityPanelProps } from './ActivityQueuePanel';
import { ReviewMappingCard } from './ReviewMappingCard';
import { ReviewGroupList } from './ReviewGroupList';
import { ReviewWeakMatches } from './ReviewWeakMatches';
import { ReviewOrphans } from './ReviewOrphans';
import { ReviewSeeding } from './ReviewSeeding';
import { ReviewSlskdChallenges } from './ReviewSlskdChallenges';
import { ReviewCleanupFailed } from './ReviewCleanupFailed';
import { AlbumOverlay } from '@/components/library';
import { SeedCleanupStrip } from './SeedCleanupStrip';
import { fileName, weakMatchInfo } from './reviewCauses';
import { isSeedCleanupKind } from './seedCleanupInfo';

export interface NeedsReviewPanelProps extends ActivityPanelProps {
  /** Called whenever findings may have changed so the nav badge can refresh. */
  onChanged: () => void;
  /** Report keys inside the album modal submit through this. */
  issuesHook: UseIssuesReturn;
  onToggleTrackMonitored: (trackId: number | string, monitored: boolean) => Promise<void>;
  /** Deliberate jumps out of Needs review (artist page, another album). */
  onNavigate: Navigate;
}

const num = (n: number | null): string => (n === null ? '-' : n.toLocaleString());

function serverLabel(kind: string): string {
  return kind.charAt(0).toUpperCase() + kind.slice(1);
}

type RunWithCounts = LibraryHealthRun & {
  server_counts?: ReadonlyArray<{ server: string; files: number }>;
};

function statsLine(run: RunWithCounts, serverName: string): string {
  const counts = run.server_counts;
  const serverPart =
    counts && counts.length > 0
      ? counts.map((c) => `${num(c.files)} in ${c.server}`).join(' · ')
      : `${num(run.server_files)} in ${serverName}`;
  return `${num(run.disk_files)} files on disk · ${serverPart} · ${num(run.unindexed)} not indexed · ${num(run.stale)} stale`;
}

export const NeedsReviewPanel: React.FC<NeedsReviewPanelProps> = ({ onToast, onChanged, issuesHook, onToggleTrackMonitored, onNavigate }) => {
  const hl = useLibraryHealth({ onChanged, onToast });
  const [importScope, setImportScope] = useState<ManualImportScope | null>(null);
  const [openAlbumId, setOpenAlbumId] = useState<string | null>(null);
  const { data, loading, error, running, busy } = hl;
  const { refresh: refreshHealth } = hl;
  const handleCleanupFinished = useCallback((): void => {
    void refreshHealth();
    onChanged();
  }, [refreshHealth, onChanged]);
  // Seed cleanup only applies when Trackseerr drives its own download clients.
  const seedCleanupApplies = useHasDownloadClients() !== false;
  const sc = useSeedCleanup({ onFinished: handleCleanupFinished, onToast });
  const seeding = seedCleanupApplies ? sc.seeding : [];
  const ch = useSlskdChallenges({ onToast });
  const challenges = seedCleanupApplies ? ch.items : [];

  const rematch = useCallback((f: LibraryHealthFinding): void => {
    const info = weakMatchInfo(f);
    setImportScope({ kind: 'files', filePaths: [f.path], title: info.title ?? fileName(f.path) });
  }, []);

  const afterImport = useCallback((): void => {
    void hl.refresh();
    onChanged();
  }, [hl, onChanged]);

  const closeAlbum = useCallback((): void => {
    setOpenAlbumId(null);
    void refreshHealth();
    onChanged();
  }, [refreshHealth, onChanged]);

  const albumToolChanged = useCallback((): void => {
    void refreshHealth();
    onChanged();
  }, [refreshHealth, onChanged]);

  const { regularGroups, weak, orphans, failed } = useMemo(
    () => ({
      regularGroups: (data?.groups ?? []).filter((g) => g.kind !== 'weak_match' && !isSeedCleanupKind(g.kind)),
      weak: (data?.findings ?? []).filter((f) => f.kind === 'weak_match'),
      orphans: seedCleanupApplies ? (data?.findings ?? []).filter((f) => f.kind === 'orphan_torrent') : [],
      failed: seedCleanupApplies ? (data?.findings ?? []).filter((f) => f.kind === 'cleanup_failed') : [],
    }),
    [data, seedCleanupApplies]
  );

  if (loading && !data) {
    return <PageLoader />;
  }
  if (!data) {
    return (
      <p role="alert" className="py-6 text-xs font-mono text-[var(--status-error)]">
        {error ?? 'Library health is unavailable.'}
      </p>
    );
  }

  const { server, last_run: run, mapping } = data;
  const supported = server != null && server.file_paths;
  const serverName = server ? serverLabel(server.kind) : 'server';
  const empty = regularGroups.length === 0 && weak.length === 0 && orphans.length === 0 && failed.length === 0 && seeding.length === 0 && challenges.length === 0;

  return (
    <section className="flex flex-col gap-3 min-h-0">
      {supported && (
        <PageActionsPortal>
          <div className="flex items-center justify-end gap-3">
            <TactileSwitch
              label="Check weekly"
              name="library-health-weekly"
              checked={data.weekly}
              disabled={busy}
              onChange={(v) => void hl.setWeekly(v)}
            />
            <TapeDeckButton
              variant="amber"
              size="sm"
              disabled={running}
              onClick={() => void hl.checkNow()}
              aria-label={running ? 'Checking library' : 'Check now'}
              title="Check now"
              collapseLabel
              icon={running ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <ScanSearch className="h-3.5 w-3.5" />}
            >
              {running ? 'Checking' : 'Check now'}
            </TapeDeckButton>
          </div>
        </PageActionsPortal>
      )}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="min-w-0">
          <h4 className="text-sm font-bold uppercase font-mono text-white">
            Needs review
            <span className="ml-2 text-neutral-500 font-normal">{data.count}</span>
          </h4>
          {server && (
            <p className="text-xs text-neutral-400 font-mono mt-0.5">
              {run?.server_kind || serverName}
              {run ? ` · last check ${formatDateTime(run.finished_at ?? run.started_at)}` : ' · never checked'}
            </p>
          )}
          {run && supported && <p className="text-tiny text-neutral-400 font-mono">{statsLine(run, serverName)}</p>}
          {run?.error && (
            <p role="alert" className="text-tiny font-mono text-[var(--status-error)]">
              Last run failed: {run.error}
            </p>
          )}
        </div>
      </div>

      {seedCleanupApplies && <SeedCleanupStrip status={sc.status} running={sc.running} onRun={() => void sc.run()} />}

      {!supported ? (
        <p className="text-xs font-mono text-[var(--text-muted)]">
          {server === null
            ? 'No media server is connected, so there is nothing to compare your library against.'
            : `${serverName} does not expose file paths, so library checks are not available.`}
        </p>
      ) : (data.mappings?.length ?? 0) > 1 ? (
        <div className="space-y-2">
          {data.mappings?.map((m) => (
            <ReviewMappingCard
              key={m.server_id}
              mapping={m.server_prefix || m.local_prefix ? m : null}
              serverId={m.server_id}
              serverName={m.name}
              busy={busy}
              onSave={hl.saveMapping}
              onRemove={hl.removeMapping}
            />
          ))}
        </div>
      ) : (
        <ReviewMappingCard
          mapping={
            mapping ??
            (data.mappings?.length === 1 && (data.mappings[0].server_prefix || data.mappings[0].local_prefix)
              ? data.mappings[0]
              : null)
          }
          serverId={data.mappings?.length === 1 ? data.mappings[0].server_id : undefined}
          busy={busy}
          onSave={hl.saveMapping}
          onRemove={hl.removeMapping}
        />
      )}

      <div className="min-h-0">
        {empty ? (
          <div className="py-10 text-center">
            <p className="text-sm font-mono font-bold text-white">Nothing needs review</p>
            <p className="mt-1 text-xs font-mono text-[var(--text-muted)]">
              {supported && run
                ? `Last checked ${formatDateTime(run.finished_at ?? run.started_at)}`
                : supported
                  ? 'Run a check to compare your library.'
                  : 'No orphaned torrents or failed cleanups.'}
            </p>
          </div>
        ) : (
          <div className="space-y-4">
            {supported && regularGroups.length > 0 && (
              <ReviewGroupList groups={regularGroups} findings={data.findings} busy={busy} onDismiss={hl.dismiss} onShorten={hl.shorten} onOpenAlbum={setOpenAlbumId} />
            )}
            {weak.length > 0 && <ReviewWeakMatches findings={weak} busy={busy} onRematch={rematch} onDismiss={hl.dismiss} />}
            {orphans.length > 0 && <ReviewOrphans findings={orphans} busy={busy} onRemove={hl.removeOrphan} />}
            {challenges.length > 0 && (
              <ReviewSlskdChallenges items={challenges} busyId={ch.busyId} onReply={ch.reply} onDismiss={ch.dismiss} />
            )}
            {seeding.length > 0 && <ReviewSeeding items={seeding} />}
            {failed.length > 0 && <ReviewCleanupFailed findings={failed} busy={busy} onRetry={hl.retryFailed} />}
          </div>
        )}
      </div>

      <AlbumOverlay
        albumId={openAlbumId}
        isAdmin
        issuesHook={issuesHook}
        onToggleTrackMonitored={onToggleTrackMonitored}
        onToast={onToast}
        onNavigate={onNavigate}
        onClose={closeAlbum}
        onChanged={albumToolChanged}
      />
      <ManualImportModal scope={importScope} onClose={() => setImportScope(null)} onImported={afterImport} />
    </section>
  );
};
