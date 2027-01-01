/**
 * The stick USB Settings opens with: the first connected one that is registered, because only
 * its values can be read; else any connected one, else a stored one.
 */
export const defaultStickId = (connected, profiles) => {
    const registered = connected.find((d) => profiles.some((p) => p.device_id === d.device_id));
    return (registered ?? connected[0] ?? profiles[0])?.device_id || '';
};

/** Why the values of the selected stick could not be read. */
export const stickReadError = (exc) =>
    exc.response?.status === 404
        ? 'This stick is not registered yet. Set it up in USB Export first, then retry.'
        : exc.response?.data?.detail || 'Failed to read settings from stick';
