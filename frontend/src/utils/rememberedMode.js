// Boot: open the library mode the user told the app to remember.
//
// The settings read waits for the backend first (the desktop sidecar prints its
// token seconds before it listens; a read in that gap failed). The mode screen
// is clickable meanwhile, so the decision is taken after the waits, against the
// mode on screen by then. A mode the user picked stands: opening the remembered
// one on top reloaded the library behind their back, and once the status poll
// had seen it loaded, nothing cleared the loading overlay again.

// The remembered mode to open while the mode screen shows, or null.
export function rememberedModeToOpen(currentMode, settings) {
    if (currentMode !== 'choice' || !settings?.remember_lib_mode) return null;
    return settings.last_lib_mode || null;
}

/**
 * Wait for the backend, read the settings, then open the remembered mode unless
 * the user picked one meanwhile. `currentMode` is a getter, read after both
 * waits. Resolves to the mode it opened, or null.
 */
export async function openRememberedMode({ waitForBackend, readSettings, currentMode, open }) {
    await waitForBackend();
    const settings = await readSettings();
    const mode = rememberedModeToOpen(currentMode(), settings);
    if (mode) open(mode);
    return mode;
}
