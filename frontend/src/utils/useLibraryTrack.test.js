// node --test frontend/src/utils/useLibraryTrack.test.js
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { mountHook, settle } from './reactHook.test.helper.mjs';
import { announceLibrarySwitched } from './libraryEvents.js';
import useLibraryTrack from './useLibraryTrack.js';

const TRACK = { id: '7', Title: 'Old library' };
const NONE = { loaded: false, tracks: 0, playlists: 0 };
const LIVE = { loaded: true, mode: 'live', path: '/db/master.db', replaced: 0, tracks: 5 };
const XML = { loaded: true, mode: 'xml', path: '/a.xml', replaced: 0, tracks: 5 };

const useTrackUnderTest = ({ status }) => useLibraryTrack(status);

/** The hook with TRACK picked while `status` is open; `show(status)` is the App's next one. */
const playing = async (t, status) => {
    const hook = mountHook(useTrackUnderTest, { status: { ...NONE, mode: 'live' } });
    t.after(hook.unmount);
    const show = async (next) => {
        hook.render({ status: next });
        await settle();
        return hook.current[0];
    };
    await show(status);
    hook.current[1](TRACK);
    await settle();
    assert.equal(hook.current[0], TRACK);
    return { hook, show };
};

for (const [from, to] of [
    [LIVE, XML],
    [XML, LIVE],
]) {
    test(`Settings: ${from.mode} to ${to.mode} drops the track at once`, async (t) => {
        const { hook, show } = await playing(t, from);
        announceLibrarySwitched(to.mode);
        // As main.jsx does; stays like this when the XML file is missing or broken.
        assert.equal(await show({ ...NONE, mode: to.mode }), null);
        await show(to);
        hook.current[1](TRACK);
        assert.equal(await show(to), TRACK, 'a pick from the new library stays');
    });
}

test('Settings: the mode that is open already keeps the track', async (t) => {
    const { show } = await playing(t, LIVE);
    announceLibrarySwitched('live');
    assert.equal(await show({ ...NONE, mode: 'live' }), TRACK);
    assert.equal(await show(LIVE), TRACK);
});

test('the same library read again keeps the track', async (t) => {
    const { hook, show } = await playing(t, XML);
    assert.equal(await show({ ...XML, loading: true, tracks: 2 }), TRACK);
    assert.equal(await show({ ...NONE, mode: 'xml' }), TRACK);
    assert.equal(await show({ ...XML, tracks: 9 }), TRACK);
    assert.equal(hook.current[3], 0);
});

test('another XML file, an import and unload + open drop the track', async (t) => {
    for (const next of [
        { ...XML, path: '/b.xml' },
        { ...XML, replaced: 1 },
    ]) {
        const { hook, show } = await playing(t, XML);
        assert.equal(await show(next), null);
        assert.equal(hook.current[3], 1);
    }
    const { show } = await playing(t, XML);
    await show({ ...NONE, mode: 'live' });
    assert.equal(await show(LIVE), null);
});

/** The App's "Unload library" handler, run from the source: main.jsx cannot be imported. */
const unloadHandler = (scope) => {
    const main = readFileSync(new URL('../main.jsx', import.meta.url), 'utf8');
    const [, code] = main.match(
        /const handleUnloadLibrary = useCallback\(([^]*?\r?\n {4}\}), \[[^\]]*\]\);/
    );
    return new Function(...Object.keys(scope), `return ${code}`)(...Object.values(scope));
};

for (const [name, answers, kept] of [
    ['drops the track at once', {}, null],
    ['keeps it when the user says no', { confirmed: false }, TRACK],
    ['keeps it when the backend refuses', { refused: true }, TRACK],
]) {
    test(`"Unload library" ${name}`, async (t) => {
        const { confirmed = true, refused = false } = answers;
        const player = await playing(t, LIVE);
        const picked = await playing(t, LIVE);
        const post = async () => {
            if (refused) throw new Error('refused');
        };
        await unloadHandler({
            api: { post },
            confirmModal: async () => confirmed,
            console: { error() {} },
            dropActiveTrack: picked.hook.current[2],
            setAppMode() {},
            setLibraryStatus: (status) =>
                [player, picked].forEach((p) => p.hook.render({ status })),
            setPlayerTrack: player.hook.current[1],
        })();
        await settle();
        assert.equal(player.hook.current[0], kept, 'player');
        assert.equal(picked.hook.current[0], kept, 'picked for the Studio');
        assert.equal(picked.hook.current[3], kept ? 0 : 1, 'told the Studio');
    });
}

test('the App keeps the player and the picked track this way', () => {
    const main = readFileSync(new URL('../main.jsx', import.meta.url), 'utf8');
    for (const name of [
        'activeTrack, setActiveTrack, dropActiveTrack, droppedPicks',
        'playerTrack, setPlayerTrack',
    ])
        assert.ok(
            main.replace(/\s+/g, ' ').includes(`const [${name}] = useLibraryTrack(libraryStatus);`),
            name
        );
    assert.match(main, /<DjEditDaw[^>]*\sdroppedPicks=\{droppedPicks\}/);
    assert.match(main, /<DjEditDaw[^>]*\slibraryKey=\{libraryKey\}/);
});
