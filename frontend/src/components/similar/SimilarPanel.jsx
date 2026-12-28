// "Ähnliche Tracks": the panel beside the library list, opened from the right-click menu of
// any track table (similarStore.js). Lists the library tracks that sound like the seed
// track, with the reasons; play and "Zur Playlist hinzufügen" per row. Without sound data it
// offers the scan of the library and shows its progress. Texts and states: similarModel.js.
import { useCallback, useEffect, useState } from 'react';
import { AlertTriangle, AudioLines, Loader2, Play, Plus, RefreshCw, Square, X } from 'lucide-react';

import api from '../../api/api';
import { announceLibraryTracksChanged } from '../../utils/libraryEvents';
import { log } from '../../utils/log';
import { useContextMenu } from '../shared/ContextMenu';
import { similarRowMenuItems, trackIdOf } from '../shared/viewMenus';
import { useToast } from '../ToastContext';
import {
    formatBpm,
    isScanRunning,
    matchPercent,
    normalPlaylists,
    noteText,
    reasonsText,
    requestErrorText,
    scanView,
    seedFailure,
    wasAdded,
} from './similarModel';
import { openSimilarTracks } from './similarStore';
import { useSimilarTracks } from './useSimilarTracks';

const SCAN_HINT =
    'Dafür wird jeder Track einmal angehört (etwa 1,6 s pro Track). Der Scan läuft im Hintergrund, lässt sich anhalten und macht später dort weiter.';

const Message = ({ icon: Icon, title, children, spin = false }) => (
    <div className="flex flex-col items-center text-center gap-2 px-6 py-8">
        <Icon size={22} className={`text-ink-muted ${spin ? 'animate-spin' : ''}`} />
        <p className="text-[13px] text-ink-primary">{title}</p>
        {children}
    </div>
);

const Hint = ({ children }) => (
    <p className="text-[11px] leading-relaxed text-ink-muted">{children}</p>
);

const ScanProgress = ({ scan, onStop }) => {
    const view = scanView(scan);
    if (!view) return null;
    const running = isScanRunning(scan);
    return (
        <div className="px-3 py-2 border-b border-line-subtle bg-mx-shell" data-testid="scan">
            <div className="flex items-center gap-2">
                <p
                    role={view.isError ? 'alert' : 'status'}
                    className={`flex-1 min-w-0 text-[11px] ${view.isError ? 'text-bad' : 'text-ink-secondary'}`}
                >
                    {view.text}
                </p>
                {running && (
                    <button
                        type="button"
                        onClick={onStop}
                        disabled={scan.state === 'stopping'}
                        className="btn-ghost flex items-center gap-1 text-[11px] disabled:opacity-50"
                    >
                        <Square size={10} /> Anhalten
                    </button>
                )}
            </div>
            {running && (
                <div
                    className="mt-1.5 h-1 rounded-full bg-mx-deepest overflow-hidden"
                    role="progressbar"
                    aria-label="Klangdaten-Scan"
                    aria-valuenow={view.percent}
                    aria-valuemin={0}
                    aria-valuemax={100}
                >
                    <div className="h-full bg-amber2" style={{ width: `${view.percent}%` }} />
                </div>
            )}
        </div>
    );
};

const ResultRow = ({ track, onPlay, onAdd, onMenu }) => (
    <li
        className="group flex items-start gap-2 px-3 py-2 border-b border-line-subtle hover:bg-mx-hover"
        onDoubleClick={() => onPlay(track)}
        onContextMenu={(e) => onMenu(e, track)}
    >
        <button
            type="button"
            onClick={() => onPlay(track)}
            title="Abspielen"
            aria-label={`${track.title} abspielen`}
            className="mt-0.5 p-1 text-ink-muted hover:text-amber2"
        >
            <Play size={12} className="fill-current" />
        </button>
        <div className="flex-1 min-w-0">
            <p className="text-[12px] font-medium text-ink-primary truncate" title={track.title}>
                {track.title || '-'}
            </p>
            <p className="text-[11px] text-ink-secondary truncate" title={track.artist}>
                {track.artist || '-'}
            </p>
            <p className="mt-0.5 text-[10px] leading-snug text-ink-muted">
                {reasonsText(track.reasons)}
            </p>
        </div>
        <div className="shrink-0 text-right font-mono text-[11px]">
            <p className="text-ink-primary font-bold">{matchPercent(track.score)} %</p>
            <p className="text-amber2">{formatBpm(track.bpm)}</p>
            <p className="text-ink-secondary">{track.camelot || '-'}</p>
        </div>
        <button
            type="button"
            onClick={(e) => onAdd(e, track)}
            title="Zur Playlist hinzufügen"
            aria-label={`${track.title} zur Playlist hinzufügen`}
            className="mt-0.5 p-1 text-ink-muted hover:text-amber2"
        >
            <Plus size={13} />
        </button>
    </li>
);

/** `raised`: the player bar covers the bottom of the view. */
export default function SimilarPanel({ seed, onPlayTrack, onClose, raised = false }) {
    const toast = useToast();
    const seedId = String(trackIdOf(seed));
    const { view, answer, scan, search, startScan, stopScan } = useSimilarTracks(seedId);
    const [playlists, setPlaylists] = useState([]);
    const [starting, setStarting] = useState(false);
    const menu = useContextMenu();
    const running = isScanRunning(scan);

    const loadPlaylists = useCallback(async () => {
        try {
            const res = await api.get('/api/playlists/tree');
            setPlaylists(normalPlaylists(res.data));
        } catch (e) {
            log.error('similar panel: playlists not loaded', e);
        }
    }, []);
    useEffect(() => {
        loadPlaylists();
    }, [loadPlaylists]);

    const start = async (trackIds) => {
        setStarting(true);
        try {
            await startScan(trackIds);
        } catch (e) {
            // 409: one runs already; its progress shows with the next poll.
            if (e.response?.status !== 409) {
                toast.error(requestErrorText(e, 'Der Scan konnte nicht gestartet werden.'));
            }
        } finally {
            setStarting(false);
        }
    };

    const stop = async () => {
        try {
            await stopScan();
        } catch (e) {
            // 409: it ended by itself in the meantime.
            if (e.response?.status !== 409) {
                toast.error(requestErrorText(e, 'Der Scan konnte nicht angehalten werden.'));
            }
        }
    };

    const play = async (track) => {
        try {
            const res = await api.get(`/api/track/${encodeURIComponent(track.track_id)}`);
            onPlayTrack({ ...res.data, id: track.track_id }); // the row comes without its id
        } catch (e) {
            toast.error(requestErrorText(e, 'Der Track konnte nicht geladen werden.'));
        }
    };

    const addToPlaylist = async (playlist, track) => {
        const failed = `Nicht zu "${playlist.Name}" hinzugefügt.`;
        try {
            const res = await api.post('/api/playlists/add-track', {
                pid: String(playlist.ID),
                track_id: track.track_id,
            });
            if (!wasAdded(res)) {
                toast.error(failed);
                return;
            }
            toast.success(`"${track.title}" zu "${playlist.Name}" hinzugefügt`);
            // The library view re-reads the open playlist, which may be this one.
            announceLibraryTracksChanged([{ id: track.track_id }]);
        } catch (e) {
            toast.error(requestErrorText(e, failed));
        }
    };

    const openMenu = (e, track, onlyPlaylists) => {
        loadPlaylists(); // one created since the panel opened
        menu.open(e, { track, onlyPlaylists }, track.title);
    };
    const buildMenu = ({ track, onlyPlaylists }) =>
        similarRowMenuItems(track, {
            play: onlyPlaylists ? undefined : play,
            similar: onlyPlaylists
                ? undefined
                : (t) => openSimilarTracks({ id: t.track_id, Title: t.title, Artist: t.artist }),
            playlists,
            addToPlaylist,
        });

    const startButton = (label, trackIds, className = 'btn-primary') => (
        <button
            type="button"
            onClick={() => start(trackIds)}
            disabled={starting || running}
            className={`${className} text-[12px] disabled:opacity-50`}
        >
            {label}
        </button>
    );

    const failure = seedFailure(scan, seedId);

    return (
        <aside
            aria-label="Ähnliche Tracks"
            className={`absolute right-0 top-0 w-96 flex flex-col bg-mx-panel border-l border-line-subtle z-20 ${raised ? 'bottom-20' : 'bottom-0'}`}
        >
            <header className="flex items-start gap-2 px-3 py-2 border-b border-line-subtle">
                <div className="flex-1 min-w-0">
                    <p className="mx-caption">Ähnliche Tracks</p>
                    <p className="text-[12px] text-ink-primary truncate" title={seed.Title}>
                        {seed.Title || '-'}
                    </p>
                    <p className="text-[11px] text-ink-secondary truncate" title={seed.Artist}>
                        {seed.Artist || '-'}
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => search()}
                    title="Neu suchen"
                    aria-label="Neu suchen"
                    className="p-1 text-ink-muted hover:text-ink-primary"
                >
                    <RefreshCw size={13} />
                </button>
                <button
                    type="button"
                    onClick={onClose}
                    title="Schließen"
                    aria-label="Ähnliche Tracks schließen"
                    className="p-1 text-ink-muted hover:text-ink-primary"
                >
                    <X size={14} />
                </button>
            </header>

            <ScanProgress scan={scan} onStop={stop} />

            <div className="flex-1 min-h-0 overflow-y-auto">
                {view.kind === 'loading' && (
                    <Message icon={Loader2} spin title="Suche ähnliche Tracks…" />
                )}
                {view.kind === 'no-file' && (
                    <Message icon={AlertTriangle} title="Dieser Track hat keine lokale Datei.">
                        <Hint>Ohne Datei lässt sich sein Klang nicht vergleichen.</Hint>
                    </Message>
                )}
                {view.kind === 'no-library-vectors' && (
                    <Message icon={AudioLines} title="Noch keine Klangdaten in der Bibliothek.">
                        <Hint>{SCAN_HINT}</Hint>
                        {!running && startButton('Bibliothek scannen')}
                    </Message>
                )}
                {view.kind === 'no-track-vector' && (
                    <Message icon={AudioLines} title="Dieser Track hat noch keine Klangdaten.">
                        {failure && <Hint>Beim letzten Scan: {failure}.</Hint>}
                        {!running && (
                            <>
                                {startButton('Nur diesen Track scannen', [seedId])}
                                {startButton('Bibliothek scannen', undefined, 'btn-secondary')}
                            </>
                        )}
                    </Message>
                )}
                {view.kind === 'error' && (
                    <Message icon={AlertTriangle} title={view.text}>
                        <button
                            type="button"
                            onClick={() => search()}
                            className="btn-secondary text-[12px]"
                        >
                            Erneut versuchen
                        </button>
                    </Message>
                )}
                {view.kind === 'empty' && (
                    <Message icon={AudioLines} title="Kein ähnlicher Track gefunden.">
                        <Hint>{noteText(answer.note)}</Hint>
                    </Message>
                )}
                {view.kind === 'results' && (
                    <>
                        {answer.note && (
                            <p className="px-3 py-2 text-[11px] text-ink-muted border-b border-line-subtle">
                                {noteText(answer.note)}
                            </p>
                        )}
                        <ul>
                            {answer.results.map((track) => (
                                <ResultRow
                                    key={track.track_id}
                                    track={track}
                                    onPlay={play}
                                    onAdd={(e, t) => openMenu(e, t, true)}
                                    onMenu={(e, t) => openMenu(e, t, false)}
                                />
                            ))}
                        </ul>
                    </>
                )}
            </div>

            {answer?.unanalysed_count > 0 && !running && (
                <footer className="flex items-center gap-2 px-3 py-2 border-t border-line-subtle">
                    <p className="flex-1 text-[11px] text-ink-muted">
                        {answer.unanalysed_count} Tracks ohne Klangdaten fehlen im Vergleich.
                    </p>
                    {startButton('Scannen', undefined, 'btn-secondary')}
                </footer>
            )}
            {menu.render(buildMenu)}
        </aside>
    );
}
