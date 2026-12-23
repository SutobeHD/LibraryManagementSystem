/**
 * ExportCopiesPanel — the "Advanced" section of the format converter: write copies of the
 * picked scope into a folder instead of converting the library's files.
 *
 * Backend: dry-run with `mode: 'export_copies'`, then POST /api/library/format-swap/export.
 * The library is only read; the batch runs through the same /batch/{id} poll as a
 * conversion, so progress and failed files show up in the view's batch card.
 *
 * Props: target, scope (wire payload | null), busy (a batch runs), onStarted(id, planned).
 */

import React, { useEffect, useState } from 'react';
import { ChevronRight, Copy, FolderOpen, Loader2 } from 'lucide-react';
import api from '../../api/api';
import { useToast } from '../ToastContext';
import { exportBlocker, exportPreviewText } from './exportCopies';

const BUTTON =
    'px-3 py-2 text-tiny font-medium bg-amber2/10 hover:bg-amber2/20 disabled:opacity-40 border border-amber2/30 rounded-mx-sm transition-colors';

const ExportCopiesPanel = ({ target, scope, busy, onStarted }) => {
    const toast = useToast();
    const [destDir, setDestDir] = useState('');
    const [keepCover, setKeepCover] = useState(true);
    const [loading, setLoading] = useState(false);
    const [preview, setPreview] = useState(null);
    const dest = destDir.trim();

    // A preview only speaks for the inputs it was made with.
    useEffect(() => {
        setPreview(null);
    }, [target, scope, dest]);

    const browse = async () => {
        try {
            const { open } = await import('@tauri-apps/plugin-dialog');
            const picked = await open({
                directory: true,
                multiple: false,
                title: 'Export copies to',
                defaultPath: dest || undefined,
            });
            if (picked) setDestDir(picked);
        } catch (err) {
            console.error('[ExportCopies] folder picker failed', err);
            toast.info('Folder picker unavailable in browser mode — type the path.');
        }
    };

    const runPreview = async () => {
        setLoading(true);
        try {
            const res = await api.post('/api/library/format-swap/dry-run', {
                target,
                scope,
                mode: 'export_copies',
                dest_dir: dest,
            });
            setPreview(res.data);
        } catch (err) {
            console.error('[ExportCopies] preview failed', err);
            toast.error(`Preview failed: ${err.response?.data?.detail || err.message}`);
        } finally {
            setLoading(false);
        }
    };

    const runExport = async () => {
        const planned = preview.tracks.length;
        try {
            const res = await api.post('/api/library/format-swap/export', {
                target,
                scope,
                dest_dir: dest,
                keep_cover: keepCover,
            });
            setPreview(null);
            onStarted(res.data.batch_id, planned);
            toast.success(`Export started: ${planned} ${planned === 1 ? 'copy' : 'copies'}`);
        } catch (err) {
            console.error('[ExportCopies] export failed', err);
            toast.error(`Export failed: ${err.response?.data?.detail || err.message}`);
        }
    };

    const blocker = exportBlocker(preview);

    return (
        <details className="group border border-line-subtle rounded-mx-sm">
            <summary className="cursor-pointer px-3 py-2 text-tiny text-ink-muted hover:text-ink-primary flex items-center gap-2">
                <ChevronRight size={12} className="transition-transform group-open:rotate-90" />
                Advanced: export copies to a folder
            </summary>
            <div className="p-3 space-y-3">
                <p className="text-tiny text-ink-muted leading-relaxed">
                    Writes copies of the scope above in the target format. Your library and the
                    original files stay as they are; every copy is checked against its source.
                </p>
                <div className="flex gap-2">
                    <input
                        type="text"
                        className="input-glass flex-1 text-[13px] font-mono"
                        aria-label="Export folder"
                        placeholder="D:\Export"
                        value={destDir}
                        onChange={(e) => setDestDir(e.target.value)}
                    />
                    <button className={BUTTON} onClick={browse}>
                        <FolderOpen size={12} className="inline mr-1.5" />
                        Browse
                    </button>
                </div>
                <label className="flex items-center gap-2 text-tiny text-ink-secondary">
                    <input
                        type="checkbox"
                        checked={keepCover}
                        onChange={(e) => setKeepCover(e.target.checked)}
                    />
                    Keep cover art
                </label>
                <div className="flex items-center gap-2">
                    <button
                        className={BUTTON}
                        onClick={runPreview}
                        disabled={!scope || !dest || loading || busy}
                    >
                        {loading && <Loader2 size={12} className="inline mr-1.5 animate-spin" />}
                        Preview export
                    </button>
                    <button
                        className={BUTTON}
                        onClick={runExport}
                        disabled={!!blocker || loading || busy}
                    >
                        <Copy size={12} className="inline mr-1.5" />
                        Export copies
                    </button>
                </div>
                {preview && (
                    <div
                        className={`text-tiny font-mono ${blocker ? 'text-rose-300' : 'text-ink-secondary'}`}
                    >
                        {blocker || exportPreviewText(preview)}
                        {!blocker && preview.warning && (
                            <div className="text-amber2">{preview.warning}</div>
                        )}
                    </div>
                )}
            </div>
        </details>
    );
};

export default ExportCopiesPanel;
