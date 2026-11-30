/** Toast body for a backend that ended without being asked to (hooks/useBackendLifecycle). */
export default function BackendExitedHint({ code, onRestart }) {
    return (
        <div className="flex items-center gap-3">
            <span>
                The backend stopped unexpectedly{code == null ? '' : ` (exit code ${code})`}.
                Library actions fail until it runs again.
            </span>
            <button
                onClick={onRestart}
                className="shrink-0 text-xs border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 text-amber-400 rounded-lg px-3 py-1.5 transition-all"
            >
                Restart backend
            </button>
        </div>
    );
}
