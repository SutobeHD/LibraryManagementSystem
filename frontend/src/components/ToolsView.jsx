/**
 * ToolsView — Smart Rename and Batch Comment, one tool per Utilities tab
 * (`util-rename` / `util-comments`; UtilitiesView passes `tool`). Each works on
 * a scope: the whole library or one playlist.
 *
 * The old in-view tab bar and its duplicate manager are gone: duplicates live in
 * DuplicateView (`util-duplicates`), and every Utilities tool is its own flat tab.
 */

import { useState, useEffect, useMemo } from 'react';
import { Wand2, MessageSquare, AlertTriangle, Eye, Loader2, Check, PlayCircle } from 'lucide-react';
import api, { fetchLibraryTracks } from '../api/api';
import { useToast } from './ToastContext';
import { confirmModal } from './ConfirmModal';
import { log } from '../utils/log';
import { announceLibraryTracksChanged } from '../utils/libraryEvents';
import { lastPlaylistId, startScope } from '../utils/lastPlaylist';
import { RENAME_TOKENS, renamePreviewRow } from '../utils/renamePattern';
import { LIBRARY_TOOL_TIMEOUT_MS, RENAME_PREVIEW_ROWS } from '../config/constants';

const RENAME_PATTERN_LS_KEY = 'rb-editor:smart-rename:last-pattern';
const DEFAULT_RENAME_PATTERN = '%Artist% - %Title% [%BPM%]';
const LIBRARY_SCOPE = 'LIB';
const COMMENT_ACTIONS = ['remove', 'replace', 'append', 'set'];

const BTN_SECONDARY =
    'px-3 py-2 text-tiny font-medium bg-amber2/10 hover:bg-amber2/20 disabled:opacity-40 border border-amber2/30 rounded-mx-sm transition-colors flex items-center gap-1.5';
const BTN_DANGER =
    'px-3 py-2 text-tiny font-medium bg-rose-500/10 hover:bg-rose-500/20 disabled:opacity-30 border border-rose-500/30 text-rose-300 rounded-mx-sm transition-colors flex items-center gap-1.5';
const LABEL = 'block text-tiny text-ink-muted mb-1.5';
const INPUT = 'input-glass w-full text-[13px]';

// Smart Rename preview, per renamePreviewRow status.
const PREVIEW_TONE = {
    rename: 'text-amber2',
    keep: 'text-ink-muted',
    no_tag: 'text-bad',
    empty: 'text-bad',
    too_long: 'text-bad',
    stream: 'text-ink-muted',
};
const PREVIEW_NOTE = {
    no_tag: '(no artist or title, skipped)',
    empty: '(empty name, skipped)',
    too_long: '(name too long, skipped)',
    stream: '(streaming, no file, skipped)',
};

/** Regular playlists (Type 1) of the tree, depth-first, with their folder depth. */
const flattenPlaylists = (nodes, depth = 0) =>
    Array.isArray(nodes)
        ? nodes.flatMap((n) => [
              ...(n.Type === '1' ? [{ id: String(n.ID), name: n.Name, depth }] : []),
              ...flattenPlaylists(n.Children, depth + 1),
          ])
        : [];

/** `loaded` turns true with the answer, also when it is an error. */
const usePlaylistOptions = () => {
    const [playlists, setPlaylists] = useState([]);
    const [loaded, setLoaded] = useState(false);
    useEffect(() => {
        let alive = true;
        api.get('/api/playlists/tree')
            .then((res) => {
                if (alive) setPlaylists(flattenPlaylists(res.data));
            })
            .catch((err) => log.error('[ToolsView] playlist tree load failed', err))
            .finally(() => {
                if (alive) setLoaded(true);
            });
        return () => {
            alive = false;
        };
    }, []);
    return { playlists, loaded };
};

const scopeLabel = (scope, playlists) =>
    scope === LIBRARY_SCOPE
        ? 'the whole library'
        : `playlist "${playlists.find((p) => p.id === scope)?.name ?? scope}"`;

const errorDetail = (err) => err?.response?.data?.detail || err?.message || String(err);

const ToolPage = ({ icon: Icon, title, subtitle, children }) => (
    <div className="h-full overflow-y-auto bg-mx-deepest p-6 animate-fade-in">
        <div className="max-w-4xl mx-auto space-y-6">
            <div className="flex items-center gap-2.5">
                <div className="p-2 bg-amber2/10 rounded-mx-md border border-amber2-dim">
                    <Icon size={18} className="text-amber2" />
                </div>
                <div>
                    <h1 className="text-[18px] font-semibold tracking-tight">{title}</h1>
                    <span className="font-mono text-tiny text-amber2">{subtitle}</span>
                </div>
            </div>
            {children}
        </div>
    </div>
);

const ToolWarning = ({ children }) => (
    <div className="mx-card p-4 flex items-start gap-3 border-l-4 border-amber2">
        <AlertTriangle size={18} className="text-amber2 shrink-0 mt-0.5" />
        <div className="text-tiny text-ink-secondary leading-relaxed">{children}</div>
    </div>
);

const ScopeSelect = ({ value, onChange, playlists, disabled }) => (
    <div>
        <label className={LABEL}>Scope</label>
        <select
            className={INPUT}
            value={value}
            onChange={(e) => onChange(e.target.value)}
            disabled={disabled}
        >
            {value === '' && <option value="">Loading playlists…</option>}
            <option value={LIBRARY_SCOPE}>Whole library</option>
            {playlists.map((pl) => (
                <option key={pl.id} value={pl.id}>
                    {' '.repeat(pl.depth * 3)}
                    {pl.name}
                </option>
            ))}
        </select>
    </div>
);

const NameRow = ({ from, to, tone }) => (
    <div className="grid grid-cols-[1fr_auto_1fr] gap-3 px-3 py-1.5 text-[11px] font-mono">
        <span className="truncate text-ink-secondary" title={from}>
            {from}
        </span>
        <span className="text-ink-muted">→</span>
        <span className={`truncate ${tone}`} title={to}>
            {to}
        </span>
    </div>
);

const SmartRename = () => {
    const toast = useToast();
    const { playlists, loaded } = usePlaylistOptions();
    // Starts with the playlist open in the Library view, so that a careless click does not
    // rename the whole library. '' until the playlist list is there.
    const [lastId] = useState(lastPlaylistId);
    const [chosen, setChosen] = useState(null);
    const scope = startScope({ chosen, lastId, playlists, loaded, wholeLibrary: LIBRARY_SCOPE });
    const [pattern, setPattern] = useState(() => {
        try {
            return localStorage.getItem(RENAME_PATTERN_LS_KEY) || DEFAULT_RENAME_PATTERN;
        } catch {
            return DEFAULT_RENAME_PATTERN;
        }
    });
    const [tracks, setTracks] = useState([]);
    const [tracksLoading, setTracksLoading] = useState(false);
    const [reloadKey, setReloadKey] = useState(0);
    const [running, setRunning] = useState(false);
    const [result, setResult] = useState(null); // { success: [{id, from, to}], errors: [str] }

    useEffect(() => {
        try {
            localStorage.setItem(RENAME_PATTERN_LS_KEY, pattern);
        } catch (e) {
            log.warn('rename pattern persist failed', e);
        }
    }, [pattern]);

    // The preview is built from the scope's tracks; reloadKey re-reads them after a
    // run so the preview shows the new names.
    useEffect(() => {
        let alive = true;
        setTracksLoading(true);
        setTracks([]);
        if (!scope) return undefined;
        const req =
            scope === LIBRARY_SCOPE
                ? fetchLibraryTracks()
                : api.get(`/api/playlist/${encodeURIComponent(scope)}/tracks`);
        req.then((res) => {
            if (alive) setTracks(Array.isArray(res.data) ? res.data : []);
        })
            .catch((err) => {
                log.error('[ToolsView] rename scope load failed', err);
                if (alive) toast.error(`Could not load the tracks: ${errorDetail(err)}`);
            })
            .finally(() => {
                if (alive) setTracksLoading(false);
            });
        return () => {
            alive = false;
        };
    }, [scope, reloadKey, toast]);

    const preview = useMemo(
        () => tracks.map((t) => renamePreviewRow(t, pattern)),
        [tracks, pattern]
    );
    const byStatus = useMemo(() => {
        const groups = { rename: [], too_long: [], no_tag: [], empty: [], stream: [], keep: [] };
        preview.forEach((row) => groups[row.status].push(row));
        return groups;
    }, [preview]);
    const changing = byStatus.rename;
    const skipped =
        [
            byStatus.keep.length && `${byStatus.keep.length} keep their name`,
            byStatus.too_long.length && `${byStatus.too_long.length} name too long`,
            byStatus.no_tag.length && `${byStatus.no_tag.length} without artist or title`,
            byStatus.empty.length && `${byStatus.empty.length} empty name`,
            byStatus.stream.length && `${byStatus.stream.length} streaming (no file)`,
        ]
            .filter(Boolean)
            .join(' · ') || 'none';
    const shown = [
        ...changing,
        ...byStatus.too_long,
        ...byStatus.no_tag,
        ...byStatus.empty,
        ...byStatus.stream,
        ...byStatus.keep,
    ].slice(0, RENAME_PREVIEW_ROWS);

    const handleApply = async () => {
        // Only `rename` rows: the backend skips unchanged names and answers too-long and
        // empty names and streaming rows with errors.
        const ids = changing.map((r) => r.id).filter(Boolean);
        if (!pattern.trim() || ids.length === 0) return;
        const ok = await confirmModal({
            title: `Rename ${ids.length} file(s)?`,
            message:
                `Scope: ${scopeLabel(scope, playlists)} (${preview.length} tracks)\n` +
                `Pattern: ${pattern}\nSkipped: ${skipped}\n\n` +
                'The files are renamed on disk and their library rows follow. This cannot ' +
                'be undone automatically. Make sure you have a backup.',
            confirmLabel: 'Rename',
            danger: true,
        });
        if (!ok) return;
        setRunning(true);
        setResult(null);
        try {
            const res = await api.post(
                '/api/tools/rename',
                { track_ids: ids, pattern },
                { timeout: LIBRARY_TOOL_TIMEOUT_MS }
            );
            const success = Array.isArray(res.data?.success) ? res.data.success : [];
            const errors = Array.isArray(res.data?.errors) ? res.data.errors : [];
            setResult({ success, errors });
            if (errors.length === 0) toast.success(`Renamed ${success.length} file(s)`);
            else toast.error(`Renamed ${success.length} file(s), ${errors.length} error(s)`);
            setReloadKey((k) => k + 1);
            if (success.length > 0) {
                announceLibraryTracksChanged(success.map(({ id, path }) => ({ id, path })));
            }
        } catch (err) {
            log.error('[ToolsView] rename request failed', err);
            toast.error(`Rename failed: ${errorDetail(err)}`);
            setResult({ success: [], errors: [errorDetail(err)] });
        } finally {
            setRunning(false);
        }
    };

    return (
        <ToolPage
            icon={Wand2}
            title="Smart Rename"
            subtitle="file names from tags · library rows follow the file"
        >
            <ToolWarning>
                <strong className="text-ink-primary">Renames audio files on disk.</strong> The
                library row follows each file; a name another file already has gets{' '}
                <code className="font-mono">_1</code>, <code className="font-mono">_2</code> (the
                result lists the final names). There is no automatic undo. Rekordbox must be closed.
            </ToolWarning>

            <div className="mx-card p-5 space-y-4">
                <h2 className="text-[14px] font-semibold">Scope &amp; pattern</h2>
                <ScopeSelect
                    value={scope}
                    onChange={(next) => {
                        setChosen(next);
                        setResult(null);
                    }}
                    playlists={playlists}
                    disabled={running}
                />
                <div>
                    <label className={LABEL}>Pattern</label>
                    <input
                        value={pattern}
                        onChange={(e) => setPattern(e.target.value)}
                        placeholder={DEFAULT_RENAME_PATTERN}
                        className={`${INPUT} font-mono`}
                    />
                    <div className="flex flex-wrap items-center gap-2 mt-2">
                        {RENAME_TOKENS.map((tok) => (
                            <button
                                key={tok}
                                type="button"
                                onClick={() => setPattern((prev) => `${prev}${tok}`)}
                                className="px-2 py-1 text-[11px] font-mono rounded-mx-sm border border-amber2/30 bg-amber2/10 hover:bg-amber2/20 text-amber2 transition-colors"
                            >
                                {tok}
                            </button>
                        ))}
                    </div>
                </div>
                <div className="flex gap-2 pt-2">
                    <button
                        type="button"
                        className={BTN_DANGER}
                        onClick={handleApply}
                        disabled={running || tracksLoading || changing.length === 0}
                    >
                        {running ? (
                            <Loader2 size={12} className="animate-spin" />
                        ) : (
                            <PlayCircle size={12} />
                        )}
                        {running ? 'Renaming…' : `Rename ${changing.length} file(s)`}
                    </button>
                </div>
            </div>

            <div className="mx-card p-5 space-y-3">
                <div className="flex items-center justify-between gap-3">
                    <h2 className="text-[14px] font-semibold flex items-center gap-2">
                        <Eye size={14} className="text-amber2" /> Preview
                    </h2>
                    <span className="font-mono text-tiny text-ink-muted">
                        {tracksLoading
                            ? 'loading…'
                            : `${preview.length} tracks · ${changing.length} renamed · skipped: ${skipped}`}
                    </span>
                </div>
                {tracksLoading ? (
                    <div className="flex justify-center py-6">
                        <Loader2 size={20} className="animate-spin text-amber2" />
                    </div>
                ) : preview.length === 0 ? (
                    <p className="text-tiny text-ink-muted">No tracks in this scope.</p>
                ) : (
                    <div className="divide-y divide-line-subtle border border-line-subtle rounded-mx-sm max-h-80 overflow-y-auto">
                        {shown.map((row) => (
                            <NameRow
                                key={row.id || row.from}
                                from={row.from}
                                to={PREVIEW_NOTE[row.status] ?? row.to}
                                tone={PREVIEW_TONE[row.status]}
                            />
                        ))}
                    </div>
                )}
                {preview.length > shown.length && (
                    <p className="text-tiny text-ink-muted">
                        … and {preview.length - shown.length} more
                    </p>
                )}
            </div>

            {result && (
                <div className="mx-card p-5 space-y-3">
                    <h2 className="text-[14px] font-semibold flex items-center gap-2">
                        <Check size={14} className="text-ok" /> Last run
                    </h2>
                    <p className="text-tiny">
                        <span className="text-ok">{result.success.length} renamed</span>
                        {result.errors.length > 0 && (
                            <span className="text-bad"> · {result.errors.length} error(s)</span>
                        )}
                    </p>
                    {result.success.length > 0 && (
                        <div className="divide-y divide-line-subtle border border-line-subtle rounded-mx-sm max-h-60 overflow-y-auto">
                            {result.success.slice(0, RENAME_PREVIEW_ROWS).map((s) => (
                                <NameRow key={s.id} from={s.from} to={s.to} tone="text-ok" />
                            ))}
                        </div>
                    )}
                    {result.errors.slice(0, RENAME_PREVIEW_ROWS).map((err, i) => (
                        <p key={i} className="text-[11px] font-mono text-bad break-all">
                            {err}
                        </p>
                    ))}
                </div>
            )}
        </ToolPage>
    );
};

const describeCommentEdit = (action, find, text) => {
    if (action === 'remove') return `Remove "${find}" from the comment`;
    if (action === 'replace') return `Replace "${find}" with "${text}" in the comment`;
    if (action === 'append') return `Append "${text}" to the comment (where it is not there yet)`;
    return text ? `Set the comment to "${text}"` : 'Clear the comment';
};

const BatchComment = () => {
    const toast = useToast();
    const { playlists } = usePlaylistOptions();
    const [scope, setScope] = useState(LIBRARY_SCOPE);
    const [action, setAction] = useState('remove');
    const [find, setFind] = useState('');
    const [text, setText] = useState('');
    const [running, setRunning] = useState(false);
    const [lastRun, setLastRun] = useState(null); // { count, what, where }

    const needsFind = action === 'remove' || action === 'replace';
    const needsText = action !== 'remove';
    // A remove/replace without search text or an append without text changes nothing.
    const incomplete = (needsFind && !find) || (action === 'append' && !text);

    const handleApply = async () => {
        const what = describeCommentEdit(action, find, text);
        const where = scopeLabel(scope, playlists);
        const ok = await confirmModal({
            title: 'Edit comments?',
            message:
                `${what} on every track of ${where}.\n\n` +
                'Writes the library (master.db) only; audio files are not touched. ' +
                'Rekordbox must be closed.',
            confirmLabel: 'Apply',
            danger: action === 'set',
        });
        if (!ok) return;
        setRunning(true);
        try {
            const res = await api.post(
                '/api/tools/batch-comment',
                { source_id: scope, action, find, replace: text },
                { timeout: LIBRARY_TOOL_TIMEOUT_MS }
            );
            const count = res.data?.count ?? 0;
            setLastRun({ count, what, where });
            toast.success(`Comment changed on ${count} track(s)`);
            if (count > 0) announceLibraryTracksChanged(res.data?.changes);
        } catch (err) {
            log.error('[ToolsView] batch comment failed', err);
            toast.error(`Comment edit failed: ${errorDetail(err)}`);
        } finally {
            setRunning(false);
        }
    };

    return (
        <ToolPage
            icon={MessageSquare}
            title="Batch Comment"
            subtitle="find / replace / append / set · master.db only, files untouched"
        >
            <ToolWarning>
                <strong className="text-ink-primary">Needs the live Rekordbox library</strong> with
                Rekordbox closed. Every track of the scope is checked; only comments that change are
                written. A library-wide run takes minutes.
            </ToolWarning>

            <div className="mx-card p-5 space-y-4">
                <h2 className="text-[14px] font-semibold">Scope &amp; edit</h2>
                <ScopeSelect
                    value={scope}
                    onChange={setScope}
                    playlists={playlists}
                    disabled={running}
                />
                <div>
                    <label className={LABEL}>Action</label>
                    <div className="flex gap-2">
                        {COMMENT_ACTIONS.map((act) => (
                            <button
                                key={act}
                                type="button"
                                onClick={() => setAction(act)}
                                className={`flex-1 px-3 py-2 text-tiny font-medium capitalize rounded-mx-sm border transition-colors ${
                                    action === act
                                        ? 'bg-amber2/15 border-amber2/50 text-amber2'
                                        : 'bg-mx-card border-line-subtle text-ink-secondary hover:bg-mx-hover hover:text-ink-primary'
                                }`}
                            >
                                {act}
                            </button>
                        ))}
                    </div>
                </div>
                <div className="grid grid-cols-2 gap-4">
                    {needsFind && (
                        <div className={action === 'remove' ? 'col-span-2' : ''}>
                            <label className={LABEL}>Find text</label>
                            <input
                                value={find}
                                onChange={(e) => setFind(e.target.value)}
                                className={INPUT}
                                placeholder="Text to find…"
                            />
                        </div>
                    )}
                    {needsText && (
                        <div className={action === 'replace' ? '' : 'col-span-2'}>
                            <label className={LABEL}>
                                {action === 'replace' ? 'Replace with' : 'Text'}
                            </label>
                            <input
                                value={text}
                                onChange={(e) => setText(e.target.value)}
                                className={INPUT}
                                placeholder={
                                    action === 'set' ? 'Empty = clear the comment' : 'Text…'
                                }
                            />
                        </div>
                    )}
                </div>
                <div className="flex items-center gap-3 pt-2">
                    <button
                        type="button"
                        className={action === 'set' ? BTN_DANGER : BTN_SECONDARY}
                        onClick={handleApply}
                        disabled={running || incomplete}
                    >
                        {running ? (
                            <Loader2 size={12} className="animate-spin" />
                        ) : (
                            <PlayCircle size={12} />
                        )}
                        {running ? 'Applying…' : 'Apply'}
                    </button>
                    {lastRun && !running && (
                        <span className="text-tiny text-ink-muted">
                            Last run: <span className="text-ok">{lastRun.count} changed</span> ·{' '}
                            {lastRun.what} · {lastRun.where}
                        </span>
                    )}
                </div>
            </div>
        </ToolPage>
    );
};

const ToolsView = ({ tool = 'rename' }) =>
    tool === 'comments' ? <BatchComment /> : <SmartRename />;

export default ToolsView;
