import { useEffect, useRef } from 'react';
import toast from 'react-hot-toast';

import api from '../api/api';
import {
    BACKEND_EXITED_EVENT,
    BACKEND_EXITED_TOAST_ID,
    BACKEND_RESTARTED_EVENT,
    isTauriWindow,
    restartBackend,
} from '../api/backendRestart';
import { restoreLibrary } from '../api/restoreLibrary';
import BackendExitedHint from '../components/BackendExitedHint';
import { onLibraryTracksChanged } from '../utils/libraryEvents';

/**
 * Keeps the App in step with the backend process.
 *
 * - After a restart (BACKEND_RESTARTED_EVENT) the library counts as unloaded, so
 *   the views reload once the status poll sees it loaded again. A fresh backend
 *   boots in live mode when master.db exists; the UI's mode (and XML file) is put
 *   back first.
 * - When the desktop app reports that the sidecar died (BACKEND_EXITED_EVENT), a
 *   toast that stays says so and offers the same restart as Settings > Network.
 * - When a background import brought tracks (LIBRARY_TRACKS_CHANGED_EVENT), the status
 *   is read again: the status poll stops once the library is loaded, so the sidebar's
 *   track count would stay old.
 */
export default function useBackendLifecycle({
    appMode,
    libraryStatus,
    setLibraryStatus,
    checkLibraryStatus,
}) {
    const appModeRef = useRef(appMode);
    const statusRef = useRef(libraryStatus);
    useEffect(() => {
        appModeRef.current = appMode;
        statusRef.current = libraryStatus;
    }, [appMode, libraryStatus]);

    useEffect(() => {
        // Resolves to false when the backend is not back in the UI's library mode.
        const reloadLibrary = async () => {
            const mode = appModeRef.current;
            // A path of the other mode is not a file to open in this one.
            const shown = statusRef.current?.mode === mode ? statusRef.current : null;
            const path = shown?.path;
            const wasOpen = Boolean(shown?.loaded);
            setLibraryStatus((prev) => ({ ...prev, loaded: false }));
            let cause = '';
            const onError = (text) => (cause = text);
            const restored = await restoreLibrary(api, { mode, path, wasOpen, onError });
            if (!restored) {
                toast.error(`Backend restarted, but the library did not reload: ${cause}`);
            }
            checkLibraryStatus();
            return restored;
        };
        const onRestarted = (event) => event.detail.waitFor(reloadLibrary());
        window.addEventListener(BACKEND_RESTARTED_EVENT, onRestarted);
        return () => window.removeEventListener(BACKEND_RESTARTED_EVENT, onRestarted);
    }, [setLibraryStatus, checkLibraryStatus]);

    useEffect(() => onLibraryTracksChanged(() => checkLibraryStatus()), [checkLibraryStatus]);

    useEffect(() => {
        if (!isTauriWindow()) return undefined;
        let unlisten = null;
        let disposed = false;
        import('@tauri-apps/api/event')
            .then(({ listen }) =>
                listen(BACKEND_EXITED_EVENT, (event) => {
                    toast.error(
                        (t) => (
                            <BackendExitedHint
                                code={event.payload?.code}
                                onRestart={() => {
                                    toast.dismiss(t.id);
                                    restartBackend();
                                }}
                            />
                        ),
                        { id: BACKEND_EXITED_TOAST_ID, duration: Infinity }
                    );
                })
            )
            .then((stop) => {
                if (disposed) stop();
                else unlisten = stop;
            })
            .catch((err) => console.error('[useBackendLifecycle] listen failed', err));
        return () => {
            disposed = true;
            if (unlisten) unlisten();
        };
    }, []);
}
