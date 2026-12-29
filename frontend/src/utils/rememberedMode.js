// Boot: open the library mode the user told the app to remember.
//
// The settings read waits for the backend first (the desktop sidecar prints its
// token seconds before it listens; a read in that gap failed). Until the
// decision the App shows the start screen (components/BootScreen.jsx), whose
// button leads to the mode screen, so the user can pick meanwhile. The decision
// is therefore taken after the waits, against the mode set by then. A mode the
// user picked stands: opening the remembered one on top reloaded the library
// behind their back, and once the status poll had seen it loaded, nothing
// cleared the loading overlay again.

// The remembered mode to open while no mode is picked, or null.
export function rememberedModeToOpen(currentMode, settings) {
    if (currentMode !== 'choice' || !settings?.remember_lib_mode) return null;
    return settings.last_lib_mode || null;
}

/**
 * Wait for the backend, read the settings, then open the remembered mode unless
 * the user picked one meanwhile. `currentMode` is a getter, read after both
 * waits. Resolves to the mode it opened, or null (also when the backend did not
 * answer in time). `onDecided` runs once in every case, also when the settings
 * read throws, and always after `open`: the start screen it takes away must not
 * uncover the mode screen on the way to the remembered mode.
 */
export async function openRememberedMode({
    waitForBackend,
    readSettings,
    currentMode,
    open,
    onDecided,
}) {
    try {
        if (!(await waitForBackend())) return null;
        const settings = await readSettings();
        const mode = rememberedModeToOpen(currentMode(), settings);
        if (mode) open(mode);
        return mode;
    } finally {
        onDecided();
    }
}
