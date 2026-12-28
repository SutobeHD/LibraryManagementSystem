import { useEffect } from 'react';
import toast from 'react-hot-toast';

import api from '../api/api';
import {
    LIBRARY_NOTICE_SEEN_KEY,
    LIBRARY_NOTICE_TOAST_MS,
    LIBRARY_NOTICES_INTERVAL_MS,
} from '../config/constants';
import { libraryNoticeText } from '../utils/xmlLibrary';

/**
 * Shows what the backend did to the XML library file on its own: another program had
 * replaced it (a dated copy was kept) or a save failed. Saves run in the background,
 * so no request of the UI carries these. Each notice shows once per window.
 */
export default function useLibraryNotices(active) {
    useEffect(() => {
        if (!active) return undefined;
        let stopped = false;
        let running = false;
        const poll = async () => {
            if (running || document.hidden) return; // the notice stays in the backend
            running = true;
            try {
                const after = Number(sessionStorage.getItem(LIBRARY_NOTICE_SEEN_KEY)) || 0;
                const res = await api.get('/api/library/notices', { params: { after } });
                if (stopped) return;
                for (const notice of res.data?.notices ?? []) {
                    toast.error(libraryNoticeText(notice), {
                        id: `library-notice-${notice.id}`,
                        duration: LIBRARY_NOTICE_TOAST_MS,
                    });
                    sessionStorage.setItem(LIBRARY_NOTICE_SEEN_KEY, String(notice.id));
                }
            } catch {
                // Backend busy or restarting: the notice stays there, the next poll gets it.
            } finally {
                running = false;
            }
        };
        poll();
        const timer = setInterval(poll, LIBRARY_NOTICES_INTERVAL_MS);
        return () => {
            stopped = true;
            clearInterval(timer);
        };
    }, [active]);
}
