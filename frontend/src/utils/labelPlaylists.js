/**
 * Toast for a `POST /api/library/smart-playlists` answer (`app/services.py`
 * `_generate_label_playlists`): one line with the new / updated / unchanged / failed
 * label playlists. `ok` false means an error toast.
 */
export const labelPlaylistsSummary = (data, threshold) => {
    const d = data || {};
    const failed = Array.isArray(d.labels_failed) ? d.labels_failed : [];
    if (d.ok === false && failed.length === 0) {
        // The route answers like this when the "Auto Playlists" folder cannot be created.
        return {
            ok: false,
            text: 'Label playlists failed: the "Auto Playlists" folder could not be created.',
        };
    }
    const created = d.labels_created ?? 0;
    const updated = d.labels_updated ?? 0;
    const unchanged = d.labels_unchanged ?? 0;
    let text =
        `Label playlists: ${created} new, ${updated} updated (+${d.tracks_added ?? 0} tracks), ` +
        `${unchanged} unchanged, ${failed.length} failed`;
    if (failed.length) {
        text += ` (${failed.slice(0, 3).join(', ')}${failed.length > 3 ? ', …' : ''})`;
    }
    if (!created && !updated && !unchanged && !failed.length) {
        text += ` — no label has ${threshold}+ tracks`;
    }
    // Part of the same toast: two toasts in one millisecond share ToastContext's id.
    if (d.legacy_by_artist) {
        text +=
            `. An old "By Artist" folder with ${d.legacy_by_artist.playlists} playlist(s) ` +
            'is still in your library, untouched — the Artist Hub replaces it.';
    }
    return { ok: d.ok !== false && failed.length === 0, text };
};
