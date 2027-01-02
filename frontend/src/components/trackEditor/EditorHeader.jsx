import React, { useState } from 'react';
import { Info, Music, Redo2, Undo2 } from 'lucide-react';
import api from '../../api/api';

const BUTTON =
    'h-[26px] px-[9px] rounded-mx-sm border border-line bg-mx-card text-[11px] text-ink-primary flex items-center gap-1 whitespace-nowrap hover:bg-mx-hover disabled:opacity-35 disabled:pointer-events-none transition-colors';

const Artwork = ({ path }) => {
    const [failed, setFailed] = useState(null);
    if (!path || failed === path) {
        return (
            <div className="w-9 h-9 shrink-0 rounded-mx-sm bg-mx-card border border-line-subtle flex items-center justify-center text-ink-placeholder">
                <Music size={14} />
            </div>
        );
    }
    return (
        <img
            src={`${api.defaults.baseURL || ''}/api/artwork?path=${encodeURIComponent(path)}`}
            alt=""
            onError={() => setFailed(path)}
            className="w-9 h-9 shrink-0 rounded-mx-sm object-cover"
        />
    );
};

/** `status` is the line of editStatus; its Retry or its choice goes to `onAction`. */
const Status = ({ status, onAction }) => {
    const { text, tone, action, detail } = status;
    const act = () => onAction(status);
    return (
        <span
            role="status"
            title={detail || undefined}
            className="min-w-0 flex items-center gap-2 text-[12px] text-ink-secondary"
        >
            {tone === 'app' && <Info size={13} className="shrink-0 text-info" />}
            {tone === 'warn' ? (
                <button
                    type="button"
                    onClick={act}
                    className="truncate text-amber2 underline underline-offset-2 hover:text-amber2-hover"
                >
                    {text}
                </button>
            ) : (
                <span className={`truncate ${tone === 'bad' ? 'text-bad' : ''}`}>
                    {text}
                    {tone === 'bad' && detail && ` - ${detail}`}
                </span>
            )}
            {tone === 'bad' && action && (
                <button type="button" onClick={act} className={BUTTON}>
                    Retry
                </button>
            )}
        </span>
    );
};

/**
 * Open track, where its cues come from, and the buttons for the edits as a whole. `gridBpm`
 * is the tempo of a grid that was edited here, 0 without one.
 */
const EditorHeader = ({ track, info, gridBpm, status, editing }) => {
    if (!track) {
        return (
            <header className="h-12 shrink-0 px-[10px] flex items-center gap-3 bg-mx-shell border-b border-line-subtle">
                <h1 className="text-[14px] font-semibold text-ink-primary">Track-Editor</h1>
                <span className="text-[12px] text-ink-secondary">
                    Double-click a track to edit its cues, loops and beatgrid
                </span>
            </header>
        );
    }
    const bpm = gridBpm || Number(info?.bpm ?? track.BPM) || 0;
    const key = info?.key || track.Key;
    return (
        <header className="h-12 shrink-0 px-[10px] flex items-center gap-3 bg-mx-shell border-b border-line-subtle">
            <Artwork path={track.Artwork} />
            <div className="min-w-0">
                <h1 className="text-[14px] font-semibold text-ink-primary truncate">
                    {info?.title || track.Title}
                </h1>
                <p className="text-[12px] text-ink-secondary truncate">
                    {info?.artist || track.Artist}
                </p>
            </div>
            {bpm > 0 && (
                <span className="flex items-baseline gap-1.5">
                    <span className="text-[10px] uppercase text-ink-muted">BPM</span>
                    <span className="font-mono text-[13px] text-amber2">{bpm.toFixed(2)}</span>
                </span>
            )}
            {key && (
                <span className="px-1.5 py-0.5 rounded-mx-xs border border-line bg-mx-card text-[10px] font-bold text-ink-primary">
                    {key}
                </span>
            )}
            <Status status={status} onAction={editing.act} />
            <span className="flex-1" />
            <div className="shrink-0 flex items-center gap-[6px]">
                <button
                    type="button"
                    title="Undo (Ctrl+Z)"
                    disabled={!editing.canUndo}
                    onClick={editing.undo}
                    className={BUTTON}
                >
                    <Undo2 size={12} />
                    Undo
                </button>
                <button
                    type="button"
                    title="Redo (Ctrl+Y)"
                    disabled={!editing.canRedo}
                    onClick={editing.redo}
                    className={BUTTON}
                >
                    <Redo2 size={12} />
                    Redo
                </button>
                <button
                    type="button"
                    title="Back to the cues and loops of Rekordbox"
                    disabled={!editing.canDiscard}
                    onClick={editing.discard}
                    className={BUTTON}
                >
                    Discard my edits
                </button>
            </div>
        </header>
    );
};

export default EditorHeader;
