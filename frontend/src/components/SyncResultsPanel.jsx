// Result of a SoundCloud sync: one row per playlist. A row with missing tracks or errors
// opens and lists them; a missing track links to its SoundCloud page.

import { useState } from 'react';
import { AlertTriangle, Check, ChevronDown, ChevronRight, ExternalLink } from 'lucide-react';
import toast from 'react-hot-toast';
import { SYNC_MISSING_MAX_ROWS } from '../config/constants';
import { log } from '../utils/log';
import { openExternal } from '../utils/openExternal';
import { soundcloudLink, syncResultRow } from '../utils/syncResults';

const openTrack = (url) => {
    openExternal(url).catch((e) => {
        log.error('[SC] opening a track page failed', e);
        toast.error('Link konnte nicht geöffnet werden.');
    });
};

const MissingTrack = ({ track }) => {
    const url = soundcloudLink(track.url);
    return (
        <li className="flex items-center gap-3 py-1">
            <span className="text-ink-primary truncate flex-1" title={track.title}>
                {track.title}
            </span>
            <span className="text-ink-muted truncate w-1/3" title={track.artist}>
                {track.artist}
            </span>
            {url ? (
                <button
                    type="button"
                    onClick={() => openTrack(url)}
                    title={url}
                    className="flex items-center gap-1 shrink-0 text-amber2 hover:text-amber2-hover transition-colors"
                >
                    <ExternalLink size={11} /> SoundCloud
                </button>
            ) : (
                <span className="shrink-0 text-ink-placeholder">kein Link</span>
            )}
        </li>
    );
};

const ResultRow = ({ result }) => {
    const [open, setOpen] = useState(false);
    const row = syncResultRow(result, SYNC_MISSING_MAX_ROWS);
    const Chevron = open ? ChevronDown : ChevronRight;

    return (
        <div
            data-testid="sync-result-row"
            className={`text-xs border-b border-white/5 last:border-0 ${row.failed ? 'bg-bad/10' : ''}`}
        >
            <button
                type="button"
                disabled={!row.expandable}
                aria-expanded={row.expandable ? open : undefined}
                onClick={() => setOpen(!open)}
                className="w-full flex items-center justify-between py-1.5 px-1 text-left enabled:hover:bg-white/5 transition-colors"
            >
                <span
                    className={`flex items-center gap-1.5 font-medium min-w-0 mr-4 ${row.failed ? 'text-bad' : 'text-ink-primary'}`}
                >
                    <Chevron
                        size={12}
                        className={`shrink-0 ${row.expandable ? '' : 'invisible'}`}
                    />
                    {row.failed && <AlertTriangle size={12} className="shrink-0" />}
                    <span className="truncate">{result.playlist_title}</span>
                </span>
                <span className="flex items-center gap-3 shrink-0">
                    {row.failed && <span className="text-bad">{row.errors.length} Fehler</span>}
                    <span className={result.added > 0 ? 'text-ok' : 'text-ink-placeholder'}>
                        +{result.added} hinzugefügt
                    </span>
                    <span className="text-amber2">{result.matched} erkannt</span>
                    <span className="text-ink-placeholder">{result.unmatched} nicht gefunden</span>
                </span>
            </button>
            {row.failed && (
                <ul className="pl-6 pr-1 pb-1.5 text-bad max-h-32 overflow-y-auto">
                    {(open ? row.errors : row.errors.slice(0, 1)).map((err, i) => (
                        <li key={i}>{err}</li>
                    ))}
                </ul>
            )}
            {open && row.missing.length > 0 && (
                <ul className="pl-6 pr-1 pb-2 max-h-64 overflow-y-auto">
                    {row.missing.map((track, i) => (
                        <MissingTrack key={i} track={track} />
                    ))}
                    {row.hiddenCount > 0 && (
                        <li className="py-1 text-ink-muted">+{row.hiddenCount} weitere</li>
                    )}
                </ul>
            )}
        </div>
    );
};

const SyncResultsPanel = ({ results, onClose }) => {
    const failed = results.some((r) => r.errors?.length > 0);
    return (
        <div
            className={`mb-6 glass-panel rounded-2xl p-4 border ${failed ? 'border-bad/30 bg-bad/5' : 'border-ok/20 bg-ok/5'}`}
        >
            <h3
                className={`text-sm font-bold mb-3 flex items-center gap-2 ${failed ? 'text-bad' : 'text-ok'}`}
            >
                {failed ? <AlertTriangle size={16} /> : <Check size={16} />}
                {failed ? 'Sync mit Fehlern' : 'Sync Ergebnisse'}
            </h3>
            <div>
                {results.map((r, i) => (
                    <ResultRow key={i} result={r} />
                ))}
            </div>
            <button
                onClick={onClose}
                className="mt-3 text-[10px] text-ink-muted hover:text-ink-primary transition-colors"
            >
                Ergebnisse schließen
            </button>
        </div>
    );
};

export default SyncResultsPanel;
