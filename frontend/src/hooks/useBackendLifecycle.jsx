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
import BackendExitedHint from '../components/BackendExitedHint';
import { XML_IMPORT_TIMEOUT_MS } from '../config/constants';
import { onLibraryTracksChanged } from '../utils/libraryEvents';
import { libraryErrorText } from '../utils/xmlLibrary';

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
        const onRestarted = async () => {
            const before = statusRef.current;
            const mode = appModeRef.current;
            setLibraryStatus((prev) => ({ ...prev, loaded: false }));
            if (mode === 'live' || mode === 'xml') {
                try {
                    const slow = { timeout: XML_IMPORT_TIMEOUT_MS };
                    const xmlPath = mode === 'xml' ? before?.path : null;
                    const res = await api.get('/api/library/status');
                    if (res.data?.mode !== mode) {
                        await api.post('/api/library/mode', { mode, load: !xmlPath }, slow);
                    }
                    if (xmlPath) {
                        const loaded = await api.post('/api/library/load', { path: xmlPath }, slow);
                        if (
                            loaded.data?.status !== 'success' &&
                            loaded.data?.reason !== 'missing'
                        ) {
                            throw new Error(libraryErrorText(loaded, 'unknown error'));
                        }
                    }
                } catch (err) {
                    console.error('[useBackendLifecycle] library reload after restart failed', err);
                    toast.error(
                        `Backend restarted, but the library did not reload: ${libraryErrorText(err, 'unknown error')}`
                    );
                }
            }
            checkLibraryStatus();
        };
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
