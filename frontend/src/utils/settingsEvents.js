/**
 * settingsEvents — app-wide notice that /api/settings was saved.
 *
 * Views that stay mounted while the user is in Settings (the DJ Edit DAW is
 * kept alive after its first visit) read their settings once on mount; they
 * listen for this event to pick up a save without an app reload.
 */

/** Fired on `window`; `event.detail` is the saved settings object. */
export const SETTINGS_SAVED_EVENT = 'lms:settings-saved';

export function announceSettingsSaved(settings) {
    window.dispatchEvent(new CustomEvent(SETTINGS_SAVED_EVENT, { detail: settings }));
}
