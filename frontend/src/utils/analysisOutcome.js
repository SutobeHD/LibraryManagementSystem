// What POST /api/track/{id}/analyze-full answered, for the track row and the toast.

/**
 * `{ skipped, updates, text }`. `updates` are the row fields to show.
 *
 * The key comes from `library_key`, the name the library stores ("2A" or "Ebm", in its own
 * notation), never from `key`, which is the analyser's spelling ("D#m"). A track that is
 * already analysed is skipped by the backend: nothing ran, so that is no "fertig".
 */
export const analysisOutcome = (data) => {
    const bpm = data?.bpm;
    const key = data?.library_key;
    const updates = {};
    if (bpm) updates.BPM = bpm;
    if (key) updates.Key = key;
    if (data?.status === 'skipped') {
        const known = bpm ? ` (${bpm} BPM)` : '';
        return {
            skipped: true,
            updates,
            text: `Übersprungen: Track ist bereits analysiert${known}. Nichts geändert.`,
        };
    }
    return { skipped: false, updates, text: `Analyse fertig: ${bpm || '?'} BPM, ${key || '?'}` };
};
