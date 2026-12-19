// DAW Save: which file in the project folder a project goes to.
//
// A project saves over its own file once it has one: saved before, or opened from the
// project list. Its first save never replaces another project. Every library-track edit
// is named "<Title> (Edit)", so a second edit of the same track (or of another track with
// that title) used to overwrite the first one without a word.

const UNTITLED = 'Untitled Project';
// app/rbep_parser.py _MAX_NAME_LEN: keeps the path under Windows' MAX_PATH.
const MAX_NAME_LENGTH = 150;
// Characters Windows refuses in a file name: the path separators and control characters too.
// eslint-disable-next-line no-control-regex
const BAD_CHARS = /[<>:"/\\|?*\u0000-\u001f]/g;
const RESERVED_NAME = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i;

/** The file name (no `.rbep`) a project name is saved under: what the project list shows. */
export function projectFileName(name) {
    let stem = String(name ?? '')
        .replace(BAD_CHARS, '_')
        .trim()
        .slice(0, MAX_NAME_LENGTH)
        .replace(/[.\s]+$/u, ''); // Windows drops a trailing dot or blank
    if (RESERVED_NAME.test(stem)) stem = `_${stem}`;
    return stem || UNTITLED;
}

/**
 * SET_PROJECT payload for the name typed into the toolbar, null if it is the one shown.
 * A renamed project gives up its file: its next save is a first save, so it goes to a new
 * file and the project saved under the old name stays.
 */
export function renamedProject(project, typed) {
    const name = typed.trim() || UNTITLED;
    if (name === (project.name || UNTITLED).trim()) return null;
    return { name, filepath: '', dirty: true };
}

/** The project's own file from `state.project.filepath` ('<name>.rbep'), '' if it has none. */
export function ownFileName(filepath) {
    return String(filepath || '')
        .split(/[\\/]/)
        .pop()
        .replace(/\.rbep$/i, '');
}

/** `name`, or the first numbered variant no listed project has ("X (Edit)" -> "X (Edit 2)"). */
export function freeProjectName(name, takenNames) {
    const taken = new Set(takenNames.map((n) => n.toLowerCase()));
    const isFree = (candidate) => !taken.has(projectFileName(candidate).toLowerCase());
    if (isFree(name)) return name;
    const edit = /^(.*) \(Edit(?: \d+)?\)$/.exec(name);
    const [base, open] = edit ? [edit[1], ' (Edit '] : [name.replace(/ \(\d+\)$/, ''), ' ('];
    for (let n = 2; n < 10000; n += 1) {
        const suffix = `${open}${n})`;
        const candidate = `${base.slice(0, MAX_NAME_LENGTH - suffix.length)}${suffix}`;
        if (isFree(candidate)) return candidate;
    }
    return name; // not reached with a real folder; the backend's 409 still guards
}

/**
 * Save the DAW's project into the project folder.
 *
 * @param {Object} opts
 * @param {string} opts.own - The project's own file name in the folder, '' before its first save
 * @param {string} opts.name - The project's name
 * @param {() => Promise<string[]>} opts.listNames - Names in the project folder
 * @param {(req: Object) => Promise<string|null>} opts.askName - promptModal
 * @param {(req: { fileName: string, overwrite: boolean }) => Promise<void>} opts.write - Rejects
 *   with `response.status` 409 when the name is taken and overwrite is false
 * @returns {Promise<{ name: string, fileName: string } | null>} As saved; null if cancelled
 */
export async function saveProject({ own, name, listNames, askName, write }) {
    if (own) {
        await write({ fileName: own, overwrite: true });
        return { name: name || own, fileName: own };
    }

    let chosen = name;
    if (!chosen || chosen === UNTITLED) {
        chosen = (
            await askName({
                title: 'Save project',
                message: 'Enter project name:',
                defaultValue: chosen || UNTITLED,
            })
        )?.trim();
        if (!chosen) return null;
    }

    const taken = await listNames();
    for (;;) {
        const fileName = projectFileName(chosen);
        if (taken.some((t) => t.toLowerCase() === fileName.toLowerCase())) {
            chosen = (
                await askName({
                    title: 'Save project',
                    message: `A project named "${fileName}" already exists. Save this one as:`,
                    defaultValue: freeProjectName(chosen, taken),
                })
            )?.trim();
            if (!chosen) return null;
            continue;
        }
        try {
            await write({ fileName, overwrite: false });
            return { name: chosen, fileName };
        } catch (err) {
            if (err?.response?.status !== 409) throw err;
            taken.push(fileName); // saved from elsewhere since the list was read
        }
    }
}
