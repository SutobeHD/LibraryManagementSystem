import { useCallback, useEffect, useRef, useState } from 'react';
import {
    AlertTriangle,
    Check,
    CheckCircle2,
    Copy,
    FileCheck,
    FileCode,
    FolderOpen,
    Loader2,
    X,
} from 'lucide-react';
import api from '../api/api';
import { notifyError } from '../utils/notifyError';
import {
    XML_CLEAN_MAX_POLL_FAILURES,
    XML_CLEAN_POLL_MS,
    XML_CLEAN_PREVIEW_DELAY_MS,
    XML_IMPORT_TIMEOUT_MS,
} from '../config/constants';
import {
    amount,
    checkRows,
    copyLine,
    formatSize,
    initialPicks,
    stageText,
    toFixes,
} from '../utils/xmlCleaner';
import { useContextMenu } from './shared/ContextMenu';
import { MENU_ACTIONS } from './shared/menuActions';
import { xmlCleanMenuItems } from './shared/viewMenus';
import XmlCleanReport from './XmlCleanReport';

const URL = '/api/xml/clean';
const reason = (err, fallback) => {
    const detail = err?.response?.data?.detail;
    return typeof detail === 'string' ? detail : fallback;
};

// Survives a tab switch: the view unmounts, the job in the backend goes on.
let saved = { job: null, scan: null, picks: {}, result: null };

function Progress({ label, percent, onCancel }) {
    return (
        <div className="px-6 py-2 border-b border-line-subtle bg-mx-shell shrink-0" role="status">
            <div className="flex items-center justify-between text-tiny mb-1">
                <span className="text-ink-muted">{label}</span>
                <span className="flex items-center gap-3">
                    <span className="font-mono text-amber2">{percent}%</span>
                    {onCancel && (
                        <button className="text-ink-secondary hover:text-white" onClick={onCancel}>
                            Cancel
                        </button>
                    )}
                </span>
            </div>
            <div className="w-full h-1 bg-line-subtle rounded-full overflow-hidden">
                <div
                    className="h-full bg-amber2 rounded-full transition-all duration-300"
                    style={{ width: `${percent}%` }}
                />
            </div>
        </div>
    );
}

/** Nothing chosen yet: file dialog, typed path or drop. */
function Start({ busy, audio, setAudio, onBrowse, onPath, onFile }) {
    const [path, setPath] = useState('');
    const [over, setOver] = useState(false);
    const drag = (e, inside) => {
        e.preventDefault();
        setOver(inside);
    };
    return (
        <div
            className={`flex-1 overflow-y-auto p-6 ${over ? 'bg-amber2/5' : ''}`}
            onDragOver={(e) => drag(e, true)}
            onDragLeave={(e) => drag(e, false)}
            onDrop={(e) => {
                drag(e, false);
                if (!busy && e.dataTransfer.files?.[0]) onFile(e.dataTransfer.files[0]);
            }}
        >
            <div className="max-w-2xl space-y-4 text-[12px] text-ink-secondary leading-relaxed">
                <p>
                    Looks for duplicate TrackIDs, tracks listed twice, missing files, blank titles
                    and more. You choose what to fix, then a clean copy is written under a new name.
                    The original file and the library you have open stay as they are.
                </p>
                <form
                    className="flex gap-2"
                    onSubmit={(e) => {
                        e.preventDefault();
                        if (path.trim()) onPath(path.trim());
                    }}
                >
                    <button
                        type="button"
                        onClick={onBrowse}
                        disabled={busy}
                        className="btn-primary flex items-center gap-2 py-1.5 text-[12px] shrink-0 disabled:opacity-40"
                    >
                        <FolderOpen size={13} /> Choose XML file…
                    </button>
                    <input
                        className="input-glass flex-1 min-w-0 text-[12px]"
                        placeholder="or type the full path of the file"
                        aria-label="Path of the XML file"
                        value={path}
                        disabled={busy}
                        onChange={(e) => setPath(e.target.value)}
                    />
                    <button
                        type="submit"
                        disabled={busy || !path.trim()}
                        className="btn-secondary py-1.5 text-[12px] disabled:opacity-40"
                    >
                        Check
                    </button>
                </form>
                <label className="flex items-start gap-2 cursor-pointer">
                    <input
                        type="checkbox"
                        className="mt-[3px] accent-amber2"
                        checked={audio}
                        disabled={busy}
                        onChange={(e) => setAudio(e.target.checked)}
                    />
                    <span>
                        Compare the sound of files that look alike
                        <span className="block text-[11px] text-ink-muted">
                            Finds one recording saved as two files. A large library takes a minute
                            or two the first time.
                        </span>
                    </span>
                </label>
                <p className="text-[11px] text-ink-muted">
                    The copy is written next to the original. A file you drop here is sent to the
                    app without its folder, so its copy goes to the app&apos;s export folder.
                </p>
            </div>
        </div>
    );
}

function Result({ result, onBack, onReset }) {
    const rows = checkRows(result.check);
    const ok = rows.every((r) => r.clean);
    const s = result.summary;
    const extras = [
        s.twins_merged && `${amount(s.twins_merged, 'double track')} merged`,
        s.cues_taken_over && `${amount(s.cues_taken_over, 'cue point')} taken over`,
        s.cues_left_out &&
            `${amount(s.cues_left_out, 'cue point')} left out, all memory cue places are full`,
        s.grids_taken_over && `${amount(s.grids_taken_over, 'beat grid')} taken over`,
    ].filter(Boolean);
    return (
        <div className="flex-1 overflow-y-auto p-6 space-y-4 text-[12px]">
            <div className="flex items-start gap-2">
                {ok ? (
                    <CheckCircle2 size={16} className="mt-[1px] shrink-0 text-ok" />
                ) : (
                    <AlertTriangle size={16} className="mt-[1px] shrink-0 text-amber2" />
                )}
                <div className="min-w-0">
                    <p className="text-ink-primary">
                        {ok
                            ? 'Clean copy written and checked'
                            : 'Copy written, some findings are left'}
                    </p>
                    <p className="font-mono text-[11px] text-ink-secondary break-all">
                        {result.path}
                    </p>
                    <p className="mt-1 text-[11px] text-ink-muted">
                        {[formatSize(result.size), copyLine(s), ...extras].join(' · ')}
                    </p>
                    <p className="mt-1 text-[11px] text-ink-muted">
                        The original is unchanged (SHA-256 {result.original_sha256.slice(0, 12)}…,
                        compared before and after).
                    </p>
                </div>
            </div>
            <table className="w-full max-w-2xl text-left">
                <thead className="text-[11px] text-ink-muted">
                    <tr className="border-b border-line-subtle">
                        <th className="py-1.5 font-normal">Defect</th>
                        <th className="py-1.5 font-normal text-right">Original</th>
                        <th className="py-1.5 font-normal text-right">Copy</th>
                        <th className="py-1.5 pl-4 font-normal" />
                    </tr>
                </thead>
                <tbody>
                    {rows.map((r) => (
                        <tr key={r.kind} className="border-b border-line-subtle">
                            <td className="py-1.5 text-ink-primary">{r.label}</td>
                            <td className="py-1.5 text-right font-mono">{r.before}</td>
                            <td
                                className={`py-1.5 text-right font-mono ${r.after ? 'text-amber2' : 'text-ok'}`}
                            >
                                {r.after}
                            </td>
                            <td className="py-1.5 pl-4 text-[11px] text-ink-muted">{r.why}</td>
                        </tr>
                    ))}
                </tbody>
            </table>
            <div className="flex gap-2">
                <button
                    onClick={() => MENU_ACTIONS.copy(result.path)}
                    className="btn-secondary flex items-center gap-2 py-1.5 text-[12px]"
                >
                    <Copy size={13} /> Copy path
                </button>
                <button onClick={onBack} className="btn-secondary py-1.5 text-[12px]">
                    Back to the findings
                </button>
                <button onClick={onReset} className="btn-secondary py-1.5 text-[12px]">
                    Check another file
                </button>
            </div>
        </div>
    );
}

/** Report on a Rekordbox XML, preview of the fixes, clean copy under a new name. */
export default function XmlCleanView() {
    const [job, setJob] = useState(saved.job);
    const [scan, setScan] = useState(saved.scan);
    const [picks, setPicks] = useState(saved.picks);
    const [result, setResult] = useState(saved.result);
    const [numbers, setNumbers] = useState(null);
    const [upload, setUpload] = useState(null); // percent while a file is being sent
    const [audio, setAudio] = useState(true);
    const [error, setError] = useState(null);
    const fileInput = useRef(null);
    const menu = useContextMenu();

    useEffect(() => {
        saved = { job, scan, picks, result };
    }, [job, scan, picks, result]);

    const running = job?.status === 'running';
    const busy = running || upload !== null;

    const finish = useCallback((done) => {
        if (done.status === 'failed') setError(done.error || 'It did not work, see the log.');
        if (done.status !== 'done') return;
        if (done.kind === 'scan') {
            setScan(done.result);
            setPicks(initialPicks(done.result.kinds));
        } else {
            setResult(done.result);
        }
    }, []);

    const jobId = running ? job.job_id : null;
    useEffect(() => {
        if (!jobId) return undefined;
        let stopped = false;
        let failures = 0;
        let timer = null;
        const ask = async () => {
            try {
                const { data } = await api.get(`${URL}/jobs/${jobId}`);
                if (stopped) return;
                failures = 0;
                setJob(data);
                if (data.status !== 'running') {
                    finish(data);
                    return;
                }
            } catch (err) {
                if (stopped) return;
                failures += 1;
                if (err?.response?.status === 404 || failures >= XML_CLEAN_MAX_POLL_FAILURES) {
                    console.error('[XmlClean] lost the job', err);
                    setJob(null);
                    setError(reason(err, 'The app stopped answering. Try again.'));
                    return;
                }
            }
            timer = setTimeout(ask, XML_CLEAN_POLL_MS);
        };
        ask();
        return () => {
            stopped = true;
            clearTimeout(timer);
        };
    }, [jobId, finish]);

    // Numbers of the copy the current picks would give.
    useEffect(() => {
        if (!scan) return undefined;
        let stale = false;
        const timer = setTimeout(async () => {
            try {
                const { data } = await api.post(`${URL}/scans/${scan.scan_id}/preview`, {
                    fixes: toFixes(picks),
                });
                if (!stale) setNumbers(data);
            } catch (err) {
                console.error('[XmlClean] preview failed', err);
                if (!stale) setError(reason(err, 'The preview could not be loaded.'));
            }
        }, XML_CLEAN_PREVIEW_DELAY_MS);
        return () => {
            stale = true;
            clearTimeout(timer);
        };
    }, [scan, picks]);

    const start = useCallback(async (request, fallback) => {
        setError(null);
        try {
            const { data } = await request();
            setJob(data);
        } catch (err) {
            console.error('[XmlClean] start failed', err);
            setError(reason(err, fallback));
        }
    }, []);

    // The backend drops the old scan as soon as a new one starts.
    const clear = () => {
        setScan(null);
        setResult(null);
        setNumbers(null);
        setPicks({});
    };

    const scanPath = (path) => {
        clear();
        start(() => api.post(`${URL}/scan`, { path, audio }), 'The file could not be read.');
    };

    const scanFile = async (file) => {
        const body = new FormData();
        body.append('file', file);
        body.append('audio', String(audio));
        clear();
        setUpload(0);
        await start(
            () =>
                api.post(`${URL}/upload`, body, {
                    timeout: XML_IMPORT_TIMEOUT_MS,
                    onUploadProgress: (e) =>
                        e.total && setUpload(Math.round((100 * e.loaded) / e.total)),
                }),
            'The file could not be sent.'
        );
        setUpload(null);
    };

    const browse = async () => {
        let picked;
        try {
            const { open } = await import('@tauri-apps/plugin-dialog');
            picked = await open({
                title: 'Choose a Rekordbox XML',
                multiple: false,
                filters: [{ name: 'Rekordbox XML', extensions: ['xml'] }],
            });
        } catch (_) {
            // No native dialog in the browser: send the file instead.
            fileInput.current?.click();
            return;
        }
        if (picked) scanPath(picked);
    };

    const write = () => {
        setResult(null);
        start(
            () => api.post(`${URL}/scans/${scan.scan_id}/write`, { fixes: toFixes(picks) }),
            'The copy could not be written.'
        );
    };

    const reset = () => {
        if (scan) {
            api.delete(`${URL}/scans/${scan.scan_id}`).catch((err) => {
                // 404: the backend has already dropped it.
                if (err?.response?.status !== 404) console.error('[XmlClean] discard failed', err);
            });
        }
        clear();
        setJob(null);
        setError(null);
    };

    const cancel = () =>
        api
            .post(`${URL}/jobs/${job.job_id}/cancel`)
            .catch((err) => notifyError('Could not cancel', err));

    const openMenu = (e, row = null) =>
        menu.open(
            e,
            xmlCleanMenuItems(
                { busy, hasReport: !!scan && !result, copyPath: result?.path, error, row },
                {
                    ...MENU_ACTIONS,
                    choose: browse,
                    reset,
                    write,
                    toggleRow: row?.toggle,
                }
            )
        );

    const showReport = scan && !result;
    return (
        <div className="h-full flex flex-col bg-mx-deepest" onContextMenu={(e) => openMenu(e)}>
            {menu.node}
            <input
                ref={fileInput}
                type="file"
                accept=".xml"
                className="hidden"
                data-testid="xml-clean-file"
                onChange={(e) => {
                    const [file] = e.target.files || [];
                    e.target.value = '';
                    if (file) scanFile(file);
                }}
            />
            <div className="flex items-center gap-3 px-6 py-4 border-b border-line-subtle shrink-0">
                <div className="w-8 h-8 rounded-mx-md flex items-center justify-center bg-mx-card">
                    <FileCode size={16} className="text-amber2" />
                </div>
                <div className="min-w-0">
                    <h1 className="text-[14px] font-semibold text-ink-primary">XML Cleaner</h1>
                    <p className="text-ink-muted text-tiny truncate">
                        {scan
                            ? [
                                  scan.name,
                                  formatSize(scan.size),
                                  scan.product,
                                  `checked in ${scan.seconds} s`,
                              ]
                                  .filter(Boolean)
                                  .join(' · ')
                            : 'Finds defects in a Rekordbox XML and writes a clean copy'}
                    </p>
                </div>
                {showReport && (
                    <div className="ml-auto flex items-center gap-3 min-w-0">
                        <span className="text-[11px] text-ink-muted text-right">
                            {copyLine(numbers)}
                        </span>
                        <button
                            onClick={reset}
                            disabled={busy}
                            className="btn-secondary flex items-center gap-2 py-1.5 text-[12px] shrink-0 disabled:opacity-40"
                        >
                            <X size={13} /> Close
                        </button>
                        <button
                            onClick={write}
                            disabled={busy}
                            className="btn-primary flex items-center gap-2 py-1.5 text-[12px] shrink-0 disabled:opacity-40"
                        >
                            {running ? (
                                <Loader2 size={13} className="animate-spin" />
                            ) : (
                                <FileCheck size={13} />
                            )}
                            Write clean copy
                        </button>
                    </div>
                )}
                {result && (
                    <span className="ml-auto flex items-center gap-1 text-[11px] text-ok">
                        <Check size={13} /> {result.name}
                    </span>
                )}
            </div>
            {upload !== null && <Progress label="Sending the file" percent={upload} />}
            {running && (
                <Progress label={stageText(job.stage)} percent={job.percent} onCancel={cancel} />
            )}
            {error && (
                <div
                    role="alert"
                    className="mx-6 mt-4 mb-2 flex items-start gap-2 text-bad text-[11px] bg-bad/5 border border-bad/20 rounded-mx-sm px-3 py-2"
                >
                    <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                    <span className="flex-1">{error}</span>
                    <button aria-label="Close message" onClick={() => setError(null)}>
                        <X size={13} />
                    </button>
                </div>
            )}
            {scan?.audio_note && showReport && (
                <p className="mx-6 mt-2 text-[11px] text-ink-muted">
                    Audio comparison: {scan.audio_note}.
                </p>
            )}
            {showReport && (
                <XmlCleanReport
                    scan={scan}
                    picks={picks}
                    onPicks={setPicks}
                    disabled={busy}
                    onMenu={(e, row) => {
                        e.stopPropagation();
                        openMenu(e, row);
                    }}
                />
            )}
            {result && <Result result={result} onBack={() => setResult(null)} onReset={reset} />}
            {!scan && (
                <Start
                    {...{ busy, audio, setAudio }}
                    onBrowse={browse}
                    onPath={scanPath}
                    onFile={scanFile}
                />
            )}
        </div>
    );
}
