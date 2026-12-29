/**
 * Worker-thread ESM hooks for `dawProjectFlow.test.js`. Co-loaded by
 * `dawProjectFlow.test.resolver.mjs` via `module.register(...)`.
 *
 * Points `react` at the fake hooks runtime of the artist-hub test and everything that needs a
 * browser (audio engine, waveform peaks, HTTP, prompt, toasts) at `dawProjectFlow.test.stubs.mjs`,
 * and retries Vite-style extensionless relative specifiers with `.js`. No-op for the rest.
 */
import { existsSync } from 'node:fs';
import { dirname, extname, resolve as resolvePath } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const FAKE_REACT = new URL('../artistHub/useArtistCatalogue.test.fake-react.mjs', import.meta.url)
    .href;
const STUBS = new URL('./dawProjectFlow.test.stubs.mjs', import.meta.url).href;
// A module with a default export of its own, re-exported from the one stub file.
const stub = (names) =>
    `data:text/javascript,${encodeURIComponent(`export { ${names} } from ${JSON.stringify(STUBS)};`)}`;

const MAPPED = [
    [/^react$/, FAKE_REACT],
    [/^react-hot-toast$/, stub('toast as default')],
    [/^\..*\/audio\/DawEngine$/, STUBS],
    [/^\..*\/(PromptModal|ConfirmModal)$/, STUBS],
    [/^\..*\/AudioBandAnalyzer$/, stub('analyzer as default')],
    [/^\..*\/api\/api$/, stub('api as default, fetchTrackBeatGrid, fetchLibraryTracks')],
];

// `audio/DawState` is the directory `audio/dawState` on a file system that ignores case.
const UNRESOLVED = new Set(['ERR_MODULE_NOT_FOUND', 'ERR_UNSUPPORTED_DIR_IMPORT']);

export async function resolve(specifier, context, nextResolve) {
    const mapped = MAPPED.find(([pattern]) => pattern.test(specifier.replace(/\.jsx?$/, '')));
    if (mapped) return { url: mapped[1], format: 'module', shortCircuit: true };
    try {
        return await nextResolve(specifier, context);
    } catch (err) {
        if (
            UNRESOLVED.has(err?.code) &&
            specifier.startsWith('.') &&
            !extname(specifier) &&
            context?.parentURL
        ) {
            const parent = fileURLToPath(context.parentURL);
            const guess = resolvePath(dirname(parent), `${specifier}.js`);
            if (existsSync(guess)) return nextResolve(pathToFileURL(guess).href, context);
        }
        throw err;
    }
}
