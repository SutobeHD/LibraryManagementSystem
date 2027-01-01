// POST /api/audio/render, the one way both export dialogs start it.

import { RENDER_SLOW_NOTICE_MS } from '../config/constants.js';

/**
 * Render an edit and wait for the backend's answer, however long it takes.
 *
 * No client timeout: giving up here does not stop the backend. It would still write the
 * file and the library row while the dialog says "failed", and a retry would then make a
 * second copy. `onSlow` is called once when the answer takes longer than `slowMs`.
 */
export const requestRender = async (
    client,
    payload,
    { onSlow = null, slowMs = RENDER_SLOW_NOTICE_MS } = {}
) => {
    const timer = onSlow ? setTimeout(onSlow, slowMs) : null;
    try {
        return await client.post('/api/audio/render', payload, { timeout: 0 });
    } finally {
        clearTimeout(timer);
    }
};
