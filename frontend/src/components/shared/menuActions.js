// Side effects shared by context-menu items: clipboard, Explorer, external links.
// The item builders in viewMenus.js take these as arguments, so node:test can
// check the menus without a clipboard, a backend or a browser.
import toast from 'react-hot-toast';
import api from '../../api/api';
import { openExternal } from '../../utils/openExternal';

const TOAST_PREVIEW_CHARS = 80;

const preview = (text) => {
    const first = String(text).split('\n')[0];
    return first.length > TOAST_PREVIEW_CHARS ? `${first.slice(0, TOAST_PREVIEW_CHARS)}…` : first;
};

export async function copyText(text) {
    try {
        await navigator.clipboard.writeText(String(text));
        toast.success(`Kopiert: ${preview(text)}`);
        return true;
    } catch (err) {
        console.error('[ContextMenu] clipboard write failed', err);
        toast.error('Zwischenablage nicht verfügbar');
        return false;
    }
}

/** Explorer with the file selected; the backend only reveals audio files it may see. */
export async function revealPath(path) {
    try {
        await api.post('/api/file/reveal', { path });
        return true;
    } catch (err) {
        console.error('[ContextMenu] reveal failed', err);
        toast.error('Konnte Datei nicht im Explorer öffnen');
        return false;
    }
}

export async function openUrl(url) {
    try {
        await openExternal(url);
        return true;
    } catch (err) {
        console.error('[ContextMenu] opening link failed', err);
        toast.error('Link konnte nicht geöffnet werden');
        return false;
    }
}

/** The `{ copy, reveal, openUrl }` set every view-menu builder accepts. */
export const MENU_ACTIONS = Object.freeze({ copy: copyText, reveal: revealPath, openUrl });
