/**
 * Opening and creating XML libraries (standalone mode) without losing one.
 *
 * `POST /api/library/new` starts an empty library ON the file it is given, so it
 * may only follow a load that says the file is missing. A damaged file, a timeout
 * or a dead backend must never lead there.
 */

/** Backend message of a failed answer or request, with the file unless it is named already. */
export function libraryErrorText(source, fallback) {
    const data = source?.response?.data ?? source?.data ?? null;
    const text = data?.message || data?.detail || source?.message || fallback;
    const file = data?.file;
    return file && !text.includes(file) ? `${text} (${file})` : text;
}

/**
 * Put the backend into XML mode without loading a file: the caller opens or creates one
 * next, and loading a big `rekordbox.xml` first takes half a minute for nothing.
 * Throws when the backend did not switch.
 */
export async function switchToXmlMode(setMode) {
    const res = await setMode({ mode: 'xml', load: false });
    if (res.data?.status !== 'success') {
        throw new Error(libraryErrorText(res, 'The backend did not switch to XML mode.'));
    }
}

/**
 * Open the app's own library file, creating it only when the backend reports it missing.
 * Throws an Error with a text for the user; nothing has been written then.
 */
export async function openStandaloneLibrary({ load, create, path }) {
    const res = await load(path);
    if (res.data?.status === 'success') return { created: false };
    if (res.data?.reason !== 'missing') {
        throw new Error(libraryErrorText(res, 'The library file could not be opened.'));
    }
    const made = await create({ path });
    if (made.data?.status !== 'success') {
        throw new Error(libraryErrorText(made, 'The library file could not be created.'));
    }
    return { created: true };
}

/**
 * Start an empty library. A file that already has content is only replaced after the
 * user agreed; the backend keeps a dated copy of it, returned as `backup`.
 * Resolves to `{ created: false }` when the user declined.
 */
export async function createEmptyLibrary({ create, confirm }) {
    let res;
    try {
        res = await create({});
    } catch (err) {
        const refused = err?.response?.data;
        if (refused?.reason !== 'file_exists') throw err;
        const ok = await confirm({
            title: 'Replace the existing library?',
            message: `${refused.file} already holds a library. It is kept as a dated copy beside it, then an empty one takes its place.`,
            confirmLabel: 'Keep copy and replace',
            danger: true,
        });
        if (!ok) return { created: false, backup: null };
        res = await create({ replace: true });
    }
    if (res.data?.status !== 'success') {
        throw new Error(libraryErrorText(res, 'The empty library could not be created.'));
    }
    return { created: true, backup: res.data.backup || null };
}

/** Text of one entry of `GET /api/library/notices`. */
export function libraryNoticeText(notice) {
    return notice.copy && !notice.message.includes(notice.copy)
        ? `${notice.message} Copy: ${notice.copy}`
        : notice.message;
}
