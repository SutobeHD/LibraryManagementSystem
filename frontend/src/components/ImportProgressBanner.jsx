/**
 * Sticky progress banner — visible on every screen while local-file or
 * SoundCloud imports are running. Auto-hides when nothing is active.
 *
 * Subscribes to the shared /api/import/tasks + /api/soundcloud/tasks pollers
 * (useTaskPolling: fast while a task runs, slow when idle) and renders
 *   • aggregate progress bar (% of currently active tasks completed)
 *   • current track filename + per-task stage
 *   • click → Sidebar → Sync → Downloads (full Import Manager view)
 *
 * Mounted for the whole session, so it also tells the Library view when an import has
 * brought new tracks (useAnnounceImports), whether the banner shows or not.
 */
import React, { useEffect, useMemo, useState } from 'react';
import { Loader2, X, ChevronRight } from 'lucide-react';
import { useAnnounceImports } from '../hooks/useAnnounceImports';
import { useTaskPolling, IMPORT_TASKS_ENDPOINT, SC_TASKS_ENDPOINT } from '../hooks/useTaskPolling';

const ACTIVE_STATES = new Set([
    'Queued',
    'Waiting',
    'Starting',
    'Resolving',
    'Downloading',
    'Downloaded',
    'Processing',
    'Converting',
    'Tagging',
    'Hashing',
    'Analyzing',
    'Importing',
    'ANLZ',
    'Sorting',
]);
// Of these: in a queue, no work yet.
const WAITING_STATES = new Set(['Queued', 'Waiting']);
const FAIL_STATES = new Set(['Failed', 'Error', 'Analysis Failed', 'Import Failed']);

const ImportProgressBanner = ({ onOpenManager }) => {
    const { data: importTasks } = useTaskPolling(IMPORT_TASKS_ENDPOINT);
    const { data: scTasks } = useTaskPolling(SC_TASKS_ENDPOINT);
    useAnnounceImports(importTasks);
    useAnnounceImports(scTasks);
    const [dismissed, setDismissed] = useState(false);

    const stats = useMemo(() => {
        const all = [
            ...Object.values(importTasks || {}).map((t) => ({ ...t, _src: 'import' })),
            ...Object.values(scTasks || {}).map((t) => ({ ...t, _src: 'sc' })),
        ];
        const total = all.length;
        const active = all.filter((t) => ACTIVE_STATES.has(t.status));
        const done = all.filter(
            (t) => t.status === 'Completed' || t.status === 'Linked' || t.status === 'Skipped'
        );
        const failed = all.filter((t) => FAIL_STATES.has(t.status));
        const working = active.filter((t) => !WAITING_STATES.has(t.status));
        const inflight = working[0] || active[0] || null;
        return {
            total,
            activeCount: active.length,
            workingCount: working.length,
            doneCount: done.length,
            failedCount: failed.length,
            inflight,
        };
    }, [importTasks, scTasks]);

    // Reset dismiss when a new import starts
    useEffect(() => {
        if (stats.activeCount > 0) setDismissed(false);
    }, [stats.activeCount]);

    if (dismissed) return null;
    if (stats.activeCount === 0) {
        // Briefly show "All done" toast-style banner if anything finished recently
        return null;
    }

    const overallPct = stats.total > 0 ? Math.round((stats.doneCount / stats.total) * 100) : 0;

    return (
        <div
            className="fixed bottom-4 left-1/2 -translate-x-1/2 z-[80] w-[680px] max-w-[92vw]
                       bg-mx-shell/95 border border-amber2/40 rounded-2xl shadow-2xl backdrop-blur-xl
                       px-4 py-3 animate-fade-in cursor-pointer hover:bg-mx-shell transition-colors"
            onClick={() => onOpenManager && onOpenManager()}
            title="Klicken: Import Manager öffnen"
        >
            <div className="flex items-center gap-3">
                <Loader2 size={18} className="text-amber2 animate-spin shrink-0" />
                <div className="flex-1 min-w-0">
                    <div className="flex items-center justify-between gap-3 mb-1">
                        <span className="text-sm font-bold text-white">
                            Import läuft —{' '}
                            <span className="text-amber2 font-mono">
                                {stats.doneCount}/{stats.total}
                            </span>{' '}
                            <span className="text-ink-muted text-[11px] font-normal">
                                ({stats.workingCount} aktiv
                                {stats.activeCount > stats.workingCount
                                    ? `, ${stats.activeCount - stats.workingCount} wartend`
                                    : ''}
                                {stats.failedCount ? `, ${stats.failedCount} Fehler` : ''})
                            </span>
                        </span>
                        <div className="flex items-center gap-2 shrink-0">
                            <span className="font-mono text-xs text-amber2">{overallPct}%</span>
                            <button
                                onClick={(e) => {
                                    e.stopPropagation();
                                    setDismissed(true);
                                }}
                                className="p-1 rounded hover:bg-white/10 text-ink-muted hover:text-white"
                                title="Schließen"
                            >
                                <X size={12} />
                            </button>
                            <ChevronRight size={14} className="text-ink-muted" />
                        </div>
                    </div>

                    {/* Aggregate progress bar */}
                    <div className="w-full h-1 bg-white/5 rounded-full overflow-hidden">
                        <div
                            className="h-full bg-gradient-to-r from-amber2 via-orange-400 to-amber2 transition-all"
                            style={{ width: `${overallPct}%` }}
                        />
                    </div>

                    {/* Currently active track */}
                    {stats.inflight && (
                        <div className="flex items-center gap-2 mt-2 text-[11px] text-ink-muted truncate">
                            <span
                                className={`px-1.5 py-0.5 rounded text-[8px] font-bold uppercase tracking-wider shrink-0 ${
                                    stats.inflight._src === 'import'
                                        ? 'bg-blue-500/20 text-blue-300 border border-blue-500/30'
                                        : 'bg-orange-500/20 text-orange-300 border border-orange-500/30'
                                }`}
                            >
                                {stats.inflight._src === 'import' ? 'Lokal' : 'SC'}
                            </span>
                            <span className="text-amber2 font-mono shrink-0">
                                {stats.inflight.status}
                            </span>
                            <span className="text-ink-placeholder">·</span>
                            <span className="truncate">
                                {stats.inflight.title || stats.inflight.file_path}
                            </span>
                            {(stats.inflight.bpm || stats.inflight.key) && (
                                <>
                                    <span className="text-ink-placeholder shrink-0">·</span>
                                    <span className="font-mono text-purple-300 shrink-0">
                                        {stats.inflight.bpm
                                            ? `${Math.round(stats.inflight.bpm)} BPM`
                                            : ''}
                                        {stats.inflight.bpm && stats.inflight.key ? ' · ' : ''}
                                        {stats.inflight.key || ''}
                                    </span>
                                </>
                            )}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
};

export default ImportProgressBanner;
