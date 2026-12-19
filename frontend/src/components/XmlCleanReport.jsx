import { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowRight, Loader2 } from 'lucide-react';
import api from '../api/api';
import { XML_CLEAN_PAGE_SIZE } from '../config/constants';
import {
    isPicked,
    keepTwin,
    KIND_TEXT,
    showBlanks,
    toggleKind,
    toggleRow,
    TWIN_KINDS,
} from '../utils/xmlCleaner';

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** Left column: every kind that was found, with a check box where there is a fix. */
function KindList({ kinds, picks, active, onSelect, onPicks, disabled }) {
    return (
        <div className="w-72 shrink-0 border-r border-line-subtle overflow-y-auto">
            {kinds.map((k) => {
                const pick = picks[k.kind];
                const left = pick?.on ? pick.exclude.size : 0;
                return (
                    <div
                        key={k.kind}
                        className={`flex items-center gap-2 pl-4 pr-3 border-b border-line-subtle text-[12px] transition-colors ${
                            active === k.kind ? 'bg-mx-selected' : 'hover:bg-mx-hover'
                        }`}
                    >
                        {pick ? (
                            <input
                                type="checkbox"
                                className="accent-amber2"
                                aria-label={`Fix: ${KIND_TEXT[k.kind].label}`}
                                checked={pick.on}
                                disabled={disabled}
                                onChange={() => onPicks((p) => toggleKind(p, k.kind))}
                            />
                        ) : (
                            <span className="w-[13px] shrink-0" />
                        )}
                        <button
                            onClick={() => onSelect(k.kind)}
                            className="flex-1 min-w-0 flex items-center justify-between gap-2 py-2 text-left"
                        >
                            <span
                                className={`truncate ${pick || k.kind === 'illegal_char' ? 'text-ink-primary' : 'text-ink-muted'}`}
                            >
                                {KIND_TEXT[k.kind].label}
                            </span>
                            <span className="font-mono text-[11px] text-ink-muted">
                                {left ? `${k.count - left} of ${k.count}` : k.count}
                            </span>
                        </button>
                    </div>
                );
            })}
        </div>
    );
}

function TwinRow({ kind, item, picks, picked, onPicks, disabled }) {
    const keep = picks[kind]?.keep[item.index] ?? item.keep;
    return (
        <div className="mt-1 space-y-1">
            {item.members.map((m) => (
                <label
                    key={m.track}
                    className={`flex items-start gap-2 text-[11px] ${picked && !disabled ? 'cursor-pointer' : 'opacity-60'}`}
                >
                    <input
                        type="radio"
                        className="mt-[2px] accent-amber2"
                        name={`${kind}-${item.index}`}
                        checked={keep === m.track}
                        disabled={!picked || disabled}
                        onChange={() => onPicks((p) => keepTwin(p, kind, item.index, m.track))}
                    />
                    <span className="min-w-0">
                        <span className={keep === m.track ? 'text-ok' : 'text-ink-secondary'}>
                            {keep === m.track ? 'Stays: ' : 'Goes: '}
                            {m.label}
                        </span>
                        <span className="text-ink-muted">
                            {' '}
                            ·{' '}
                            {[
                                m.detail,
                                plural(m.cues, 'cue point', 'cue points'),
                                plural(m.entries, 'playlist entry', 'playlist entries'),
                            ]
                                .filter(Boolean)
                                .join(' · ')}
                        </span>
                        <span className="block font-mono text-[10px] text-ink-muted break-all">
                            {m.path}
                        </span>
                    </span>
                </label>
            ))}
        </div>
    );
}

function FindingRow({ kind, item, picks, onPicks, disabled, onMenu }) {
    const on = !!picks[kind]?.on;
    const picked = item.after !== null && isPicked(picks, kind, item.index);
    const twins = TWIN_KINDS.has(kind);
    const toggle = () => onPicks((p) => toggleRow(p, kind, item.index));
    return (
        <div
            data-row={item.index}
            className={`flex items-start gap-3 px-4 py-2 border-b border-line-subtle text-[12px] ${on && !picked && item.after !== null ? 'opacity-60' : ''}`}
            onContextMenu={(e) =>
                onMenu(e, { path: item.path, picked, fixable: on && item.after !== null, toggle })
            }
        >
            {item.after !== null && picks[kind] ? (
                <input
                    type="checkbox"
                    className="mt-[3px] accent-amber2"
                    aria-label={`Fix ${item.label}`}
                    checked={picked}
                    disabled={!on || disabled}
                    onChange={toggle}
                />
            ) : (
                <span className="w-[13px] shrink-0" />
            )}
            <div className="min-w-0 flex-1">
                <div className="flex items-baseline gap-2 min-w-0">
                    <span className="truncate text-ink-primary">{item.label}</span>
                    <span className="truncate text-[11px] text-ink-muted">{item.where}</span>
                </div>
                {twins ? (
                    <TwinRow {...{ kind, item, picks, picked, onPicks, disabled }} />
                ) : (
                    <div className="flex items-start gap-2 mt-0.5 font-mono text-[11px] min-w-0">
                        <span className="break-all text-ink-secondary">
                            {showBlanks(item.before) || '(empty)'}
                        </span>
                        {item.after !== null && (
                            <>
                                <ArrowRight
                                    size={11}
                                    className="mt-[3px] shrink-0 text-ink-muted"
                                />
                                <span
                                    className={`break-all ${item.after === 'removed' ? 'text-bad' : 'text-ok'}`}
                                >
                                    {item.after || '(empty)'}
                                </span>
                            </>
                        )}
                    </div>
                )}
                {item.note && <p className="mt-0.5 text-[10px] text-ink-muted">{item.note}</p>}
            </div>
        </div>
    );
}

/** Found kinds on the left, the findings of the open one on the right. */
export default function XmlCleanReport({ scan, picks, onPicks, disabled, onMenu }) {
    const found = scan.kinds.filter((k) => k.count > 0);
    const [active, setActive] = useState(found[0]?.kind ?? null);
    const [rows, setRows] = useState([]);
    const [total, setTotal] = useState(0);
    const [loading, setLoading] = useState(false);
    const [failed, setFailed] = useState(false);
    const listed = active && active !== 'illegal_char';
    const request = useRef(0); // a slow answer must not land in the list of another kind

    const load = useCallback(
        async (offset) => {
            const mine = ++request.current;
            setLoading(true);
            setFailed(false);
            try {
                const { data } = await api.get(`/api/xml/clean/scans/${scan.scan_id}/items`, {
                    params: { kind: active, offset, limit: XML_CLEAN_PAGE_SIZE },
                });
                if (mine !== request.current) return;
                setRows((old) => (offset ? [...old, ...data.items] : data.items));
                setTotal(data.total);
            } catch (err) {
                console.error('[XmlClean] loading the findings failed', err);
                if (mine === request.current) setFailed(true);
            } finally {
                if (mine === request.current) setLoading(false);
            }
        },
        [scan.scan_id, active]
    );

    useEffect(() => {
        setRows([]);
        setTotal(0);
        if (listed) load(0);
    }, [listed, load]);

    if (!found.length) {
        return (
            <div className="flex-1 flex items-center justify-center text-[12px] text-ink-muted">
                No defects found. This file needs no cleaning.
            </div>
        );
    }
    const repairs = scan.repairs;
    return (
        <div className="flex-1 flex min-h-0">
            <KindList
                {...{ kinds: found, picks, active, onPicks, disabled }}
                onSelect={setActive}
            />
            <div className="flex-1 min-w-0 overflow-y-auto">
                <p className="px-4 py-3 border-b border-line-subtle text-[11px] text-ink-secondary">
                    {KIND_TEXT[active].fix}
                    {active === 'missing_file' &&
                        picks.missing_file &&
                        !scan.kinds.find((k) => k.kind === active).preselected && (
                            <span className="block mt-1 text-amber2">
                                Not ticked, because most files are gone: the music folder may have
                                moved, or this file comes from another computer.
                            </span>
                        )}
                </p>
                {active === 'illegal_char' && (
                    <p className="px-4 py-3 text-[12px] text-ink-primary">
                        {[
                            repairs.control_chars &&
                                plural(
                                    repairs.control_chars,
                                    'invisible control character',
                                    'invisible control characters'
                                ),
                            repairs.ampersands &&
                                plural(repairs.ampersands, 'unmasked &', 'unmasked &'),
                            repairs.bad_bytes &&
                                plural(
                                    repairs.bad_bytes,
                                    'character in the wrong encoding',
                                    'characters in the wrong encoding'
                                ),
                        ]
                            .filter(Boolean)
                            .join(', ')}
                    </p>
                )}
                {listed &&
                    rows.map((item) => (
                        <FindingRow
                            key={item.index}
                            {...{ kind: active, item, picks, onPicks, disabled, onMenu }}
                        />
                    ))}
                {failed && (
                    <p className="px-4 py-3 text-[12px] text-bad">
                        The list could not be loaded.{' '}
                        <button className="underline" onClick={() => load(rows.length)}>
                            Try again
                        </button>
                    </p>
                )}
                {loading && (
                    <div className="px-4 py-3">
                        <Loader2 size={14} className="animate-spin text-amber2" />
                    </div>
                )}
                {listed && !loading && rows.length < total && !failed && (
                    <button
                        onClick={() => load(rows.length)}
                        className="m-4 btn-secondary py-1.5 text-[12px]"
                    >
                        Show more ({total - rows.length} left)
                    </button>
                )}
            </div>
        </div>
    );
}
