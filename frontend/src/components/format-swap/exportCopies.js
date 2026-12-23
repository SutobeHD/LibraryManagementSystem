/** Texts of the export-copies section (format converter, "Advanced"). Pure, see the test. */

/** One line for an export dry-run: how many files, how they are made, space needed. */
export const exportPreviewText = (dry) => {
    const total = dry?.tracks?.length ?? 0;
    if (total === 0) return 'Nothing to export in this scope.';
    const copied = Number(dry.copy_only_tracks) || 0;
    const parts = [`${total} ${total === 1 ? 'copy' : 'copies'}`];
    if (copied > 0) parts.push(`${total - copied} converted, ${copied} already in this format`);
    parts.push(`~${dry.estimated_target_mb} MB, ${dry.drive_free_mb} MB free`);
    return parts.join(' · ');
};

/** Why the export button stays off, or null when the preview allows it. */
export const exportBlocker = (dry) => {
    if (!dry) return 'Run the preview first.';
    if (dry.error) return dry.error;
    if (!dry.tracks?.length) return 'Nothing to export in this scope.';
    if (dry.encoder_available === false && (dry.copy_only_tracks || 0) < dry.tracks.length)
        return dry.encoder_reason || 'No ffmpeg with this encoder found.';
    if (!dry.drive_check_pass) return 'Not enough space on the target drive.';
    return null;
};

/** `{ key, name, error }` per failed track of a batch (both modes). */
export const failureRows = (failures) =>
    (failures || []).map((f, i) => ({
        key: `${f.id}-${i}`,
        name: f.name || `Track ${f.id}`,
        error: f.error || 'unknown error',
    }));
