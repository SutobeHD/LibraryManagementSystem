/**
 * Opening a library shows Playlists, but a page the user picks while it loads stays.
 * main.jsx cannot be imported here (JSX, styles), so its two handlers are run from the source.
 * node --test frontend/src/utils/startView.test.js
 */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import * as xmlLibrary from './xmlLibrary.js';

const START = 'lib-playlists';
const main = readFileSync(new URL('../main.jsx', import.meta.url), 'utf8').replace(/\r\n/g, '\n');

const handlerFrom = (name, scope) => {
    const end = '\\n {4}(?:\\}, \\[[^\\]]*\\])?\\);';
    const [, code] = main.match(new RegExp(`\\n {4}const ${name} = (useCallback\\([^]*?${end})`));
    return new Function(...Object.keys(scope), `return ${code}`)(...Object.values(scope));
};

/** The App around a handler: which page is open, and what the user does while a POST runs. */
const app = ({ tab, during = () => {}, answer = () => ({ status: 'success' }) }) => {
    const state = { tab, mode: 'choice', loading: false };
    const setActiveTab = (next) => (state.tab = next);
    const post = async (url, body) => {
        await Promise.resolve();
        // The mode screen covers every page until the library is being opened.
        if (state.mode !== 'choice' && state.mode !== 'xml-submode') during(setActiveTab);
        return { data: answer(url, body) };
    };
    const scope = {
        ...xmlLibrary,
        api: { post },
        checkLibraryStatus: async () => {},
        confirmModal: async () => true,
        console: { error() {} },
        LIBRARY_NOTICE_TOAST_MS: 1,
        promptModal: async () => '/a.xml',
        setActiveTab,
        setAppMode: (mode) => (state.mode = mode),
        setIsInitialLoading: (loading) => (state.loading = loading),
        toast: { error() {}, success() {} },
        useCallback: (fn) => fn,
        XML_IMPORT_TIMEOUT_MS: 1,
    };
    return { state, run: (name, arg) => handlerFrom(name, scope)(arg) };
};

const OPENINGS = [
    ['handleModeSelect', 'live'],
    ['handleXmlSubmode', 'standalone'],
    ['handleXmlSubmode', 'defined-path'],
    ['handleXmlSubmode', 'new-empty'],
];

for (const [handler, arg] of OPENINGS) {
    test(`${arg}: opens on Playlists, from whatever page was open before`, async () => {
        for (const tab of [START, 'settings', 'xml']) {
            const { state, run } = app({ tab });
            await run(handler, arg);
            assert.equal(state.tab, START);
        }
    });
}

for (const [handler, arg] of OPENINGS.slice(0, 3)) {
    test(`${arg}: a page picked while the library loads stays`, async () => {
        const { state, run } = app({ tab: 'settings', during: (pick) => pick('lib-artists') });
        await run(handler, arg);
        assert.equal(state.tab, 'lib-artists');
    });
}

test('a refused mode goes back to the start screen, a slow one stays', async () => {
    const refused = app({ tab: START, answer: () => ({ status: 'error', mode: 'xml' }) });
    await refused.run('handleModeSelect', 'live');
    assert.deepEqual([refused.state.mode, refused.state.loading], ['choice', false]);

    for (const [response, mode] of [
        [{ status: 500, data: {} }, 'choice'],
        [undefined, 'live'], // timeout: the library may still be loading
    ]) {
        const answer = () => {
            throw Object.assign(new Error('failed'), { response });
        };
        const { state, run } = app({ tab: START, answer });
        await run('handleModeSelect', 'live');
        assert.deepEqual([state.mode, state.loading], [mode, false]);
    }
});
