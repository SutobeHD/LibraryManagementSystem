/**
 * In-memory stand-ins for what the DAW hooks talk to in `dawProjectFlow.test.js`: audio decode,
 * waveform peaks, the project folder behind `/api/projects/rbep` (409 included, see
 * `app/main.py`), the name prompt and the toasts.
 */

export const files = new Map(); // lower-case name (Windows) -> { name, content }
export const writes = []; // { name, overwrite } of every save that went through
export const prompts = []; // open name prompts; prompts[i].answer(value) closes one
export const questions = []; // confirm dialogs, answered ones included; .answer(value) closes
export const toasts = new Map(); // toast id -> { type, message }, as on screen
export const cues = new Map(); // track id -> answer of the cue route; an Error is thrown, none = []
export const engine = { stops: 0, missing: new Set() };

const held = new Map();
const buffers = new Map();

/** Let the next calls for `key` wait until the returned function is called. */
export function hold(key) {
    let release;
    const gate = new Promise((resolve) => {
        release = resolve;
    });
    held.set(key, { gate, arrived: false });
    return release;
}

/** Whether a call has got as far as the hold on `key`: all it does before that is done. */
export const arrived = (key) => held.get(key)?.arrived === true;

/** What a call for `key` waits on: nothing unless it is held, and then it is noted as arrived. */
const pass = (key) => {
    const point = held.get(key);
    if (!point) return undefined;
    point.arrived = true;
    return point.gate;
};

export function resetStubs() {
    for (const store of [files, toasts, cues, engine.missing, held, buffers]) store.clear();
    writes.length = 0;
    prompts.length = 0;
    questions.length = 0;
    engine.stops = 0;
}

// audio/DawEngine
export const getAudioContext = () => ({});
export const resumeContext = async () => {};
export const stopPlayback = () => {
    engine.stops += 1;
};
export async function loadAudio(path) {
    await pass(`audio ${path}`);
    if (engine.missing.has(path)) throw new Error('Failed to fetch audio: 404 Not Found');
    if (!buffers.has(path)) {
        buffers.set(path, { path, duration: 30, length: 30 * 44100, sampleRate: 44100 });
    }
    return buffers.get(path);
}

// utils/AudioBandAnalyzer
export const analyzer = {
    generatePeaks: (buffer) => [{ path: buffer.path }],
    generateMultiResolutionPeaks: async (buffer) => ({ path: buffer.path, low: [], lod: {} }),
    _decimatePeaks: (peaks) => peaks,
};

// api/api
export const fetchTrackBeatGrid = async () => [];
export const library = { name: '', rows: [] }; // what is open in the backend; held by its name
export const fetchLibraryTracks = async () => {
    const { name, rows } = library;
    await pass(`library ${name}`);
    return { data: rows };
};
/** The one peak the backend "measures" in a file: differs between the test's tracks. */
export const waveformLevel = (path) => path.split('/').pop().charCodeAt(0) / 100;
const httpError = (status) =>
    Object.assign(new Error(`Request failed with status code ${status}`), {
        response: { status, data: {} },
    });
const projectName = (url) => decodeURIComponent(url.split('/')[4]);
export const api = {
    async get(url, { params } = {}) {
        const cueTrack = url.match(/^\/api\/track\/([^/]+)\/cues$/)?.[1];
        if (cueTrack) {
            const id = decodeURIComponent(cueTrack);
            await pass(`cues ${id}`);
            const answer = cues.get(id) ?? [];
            if (answer instanceof Error) throw answer;
            return { data: answer };
        }
        if (url === '/api/audio/waveform') {
            await pass(`peaks ${params.path}`);
            const level = waveformLevel(params.path);
            return { data: { low: [level], mid: [level], high: [level] } };
        }
        if (url === '/api/projects/rbep/list') {
            return { data: [...files.values()].map(({ name }) => ({ name })) };
        }
        await pass(`project ${projectName(url)}`);
        const file = files.get(projectName(url).toLowerCase());
        if (!file) throw httpError(404);
        return { data: file.content };
    },
    async post(url, { content, overwrite }) {
        await pass('save');
        const name = projectName(url);
        if (!overwrite && files.has(name.toLowerCase())) throw httpError(409);
        files.set(name.toLowerCase(), { name, content });
        writes.push({ name, overwrite });
        return { data: { status: 'success', path: `C:/edit-projects/${name}.rbep` } };
    },
};

// PromptModal
export const promptModal = (request) =>
    new Promise((resolve) => {
        prompts.push({ ...request, answer: resolve });
    });

// ConfirmModal
export const confirmModal = (request) =>
    new Promise((resolve) => {
        questions.push({ ...request, answer: resolve });
        request.signal?.addEventListener('abort', () => resolve(false));
    });

// react-hot-toast
const show =
    (type) =>
    (message, { id = message } = {}) =>
        toasts.set(id, { type, message });
export const toast = {
    loading: show('loading'),
    success: show('success'),
    error: show('error'),
    dismiss: (id) => toasts.delete(id),
};
