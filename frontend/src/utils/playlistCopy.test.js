import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    PLAYLIST_COPY_GAP_MS,
    PLAYLIST_COPY_MAX_NAMES,
    PLAYLIST_COPY_TIMEOUT_MS,
    duplicatePlaylist,
} from './playlistCopy.js';

const httpError = (status, detail) =>
    Object.assign(new Error(`Request failed with status code ${status}`), {
        response: { status, data: { detail } },
    });
const timeoutError = () =>
    Object.assign(new Error('timeout of 1200000ms exceeded'), { code: 'ECONNABORTED' });

/**
 * Backend stand-in with the answers of app/main.py. `lists`: id -> track ids. `onPost` /
 * `onGet` may throw or return an answer of their own; `keep` decides what a new list takes.
 */
const fakeApi = ({ lists = {}, onPost, onGet, keep = (ids) => ids } = {}) => {
    const stored = { ...lists };
    const posts = [];
    const gets = [];
    let next = 0;
    return {
        posts,
        gets,
        async get(url) {
            gets.push(url);
            const own = await onGet?.(url, gets.length);
            if (own) return own;
            const id = decodeURIComponent(url.split('/')[3]);
            return { data: (stored[id] || []).map((t) => ({ id: t })) };
        },
        async post(url, body, config) {
            posts.push({ url, body, config });
            const own = await onPost?.(body, posts.length);
            if (own) return own;
            const id = `new${++next}`;
            stored[id] = keep(body.track_ids || []);
            return { data: { status: 'success', id } };
        },
    };
};

const list = (ID, Name, over) => ({ ID, Name, Type: '1', ParentID: 'ROOT', ...over });
const folder = (ID, Name, Children, over) => ({
    ID,
    Name,
    Type: '0',
    ParentID: 'ROOT',
    Children,
    ...over,
});
// Rekordbox: rules as XML in `smart_list`, no `SmartList` (app/live_database.py).
const rbSmart = (ID, Name) => list(ID, Name, { Type: '4', smart_list: '<NODE Id="1"/>' });
const RULES = { LogicalOperator: 'all', conditions: [{ Field: 'bpm', Operator: '1' }] };
const noSleep = async () => {};
const copy = (node, api) => duplicatePlaylist(node, api, { sleep: noSleep });

test('a list goes over in one create call: stored order, doubles included', async () => {
    const api = fakeApi({ lists: { 7: ['3', '1', '3', '2'] } });
    const r = await copy(list('7', 'Set', { ParentID: '5' }), api);
    assert.deepEqual(r, { type: 'success', text: '"Set" dupliziert', reload: true });
    assert.equal(api.posts.length, 1);
    assert.equal(api.posts[0].url, '/api/playlists/create');
    assert.deepEqual(api.posts[0].body, {
        name: 'Set (Kopie)',
        parent_id: '5',
        type: '1',
        track_ids: ['3', '1', '3', '2'],
    });
    assert.equal(api.posts[0].config.timeout, PLAYLIST_COPY_TIMEOUT_MS);
    assert.deepEqual(api.gets, ['/api/playlist/7/tracks', '/api/playlist/new1/tracks']);
});

test('empty list, and a name that already ends in "(Kopie)"', async () => {
    const api = fakeApi();
    const r = await copy(list('7', 'Set (Kopie)', { ParentID: undefined }), api);
    assert.equal(r.type, 'success');
    assert.equal(api.posts[0].body.name, 'Set (Kopie) (Kopie)');
    assert.equal(api.posts[0].body.parent_id, 'ROOT');
    assert.deepEqual(api.posts[0].body.track_ids, []);
});

test('fewer tracks than the original: the text has both numbers', async () => {
    const api = fakeApi({
        lists: { 7: ['1', '2', '2'] },
        keep: (ids) => [...new Set(ids)], // what the XML library does with doubles
    });
    const r = await copy(list('7', 'Set'), api);
    assert.equal(r.type, 'error');
    assert.equal(r.text, '"Set (Kopie)": 2 von 3 Tracks kopiert');
    assert.equal(r.reload, true);
});

test('same number in another order is not reported as a full copy', async () => {
    const api = fakeApi({ lists: { 7: ['1', '2'] }, keep: (ids) => [...ids].reverse() });
    const r = await copy(list('7', 'Set'), api);
    assert.equal(r.type, 'error');
    assert.match(r.text, /Reihenfolge/);
});

test('an original that changes meanwhile is compared with what was read at the start', async () => {
    const api = fakeApi({ lists: { 7: ['1', '2'] } });
    let reads = 0;
    const get = api.get;
    api.get = async (url) => {
        if (url === '/api/playlist/7/tracks' && ++reads > 1) return { data: [{ id: '9' }] };
        return get(url);
    };
    assert.equal((await copy(list('7', 'Set'), api)).type, 'success');
    assert.equal(reads, 1);
});

test('a folder: children in order, folders in folders, parents are the new ids', async () => {
    const api = fakeApi({ lists: { a: ['1'], b: ['2', '2'], c: [] } });
    const tree = folder(
        '1',
        'Sets',
        [
            list('a', 'A'),
            folder('2', 'Old', [list('b', 'B'), folder('3', 'Empty', [])]),
            list('c', 'C'),
        ],
        { ParentID: '77' }
    );
    const r = await copy(tree, api);
    assert.deepEqual(r, { type: 'success', text: '"Sets" dupliziert', reload: true });
    assert.deepEqual(
        api.posts.map(({ body }) => [body.name, body.type, body.parent_id, body.track_ids]),
        [
            ['Sets (Kopie)', '0', '77', undefined],
            ['A', '1', 'new1', ['1']],
            ['Old', '0', 'new1', undefined],
            ['B', '1', 'new3', ['2', '2']],
            ['Empty', '0', 'new3', undefined],
            ['C', '1', 'new1', []],
        ]
    );
});

test('an empty folder needs no children key', async () => {
    const api = fakeApi();
    assert.equal((await copy(folder('1', 'F', undefined), api)).type, 'success');
    assert.equal(api.posts.length, 1);
});

test('an intelligent list of Rekordbox: a text and no request', async () => {
    const api = fakeApi();
    for (const node of [rbSmart('9', 'Trance'), list('9', 'Trance', { Type: '4' })]) {
        const r = await copy(node, api);
        assert.equal(r.type, 'error');
        assert.match(r.text, /"Trance" ist eine intelligente Liste von Rekordbox/);
        assert.equal(r.reload, false);
    }
    assert.equal(api.posts.length + api.gets.length, 0);
});

test('inside a folder intelligent lists are skipped and named', async () => {
    const api = fakeApi({ lists: { a: ['1'] } });
    const tree = folder('1', 'F', [
        rbSmart('8', 'S1'),
        list('a', 'A'),
        folder('2', 'Sub', [rbSmart('9', 'S2')]),
    ]);
    const r = await copy(tree, api);
    assert.deepEqual(
        api.posts.map(({ body }) => body.name),
        ['F (Kopie)', 'A', 'Sub']
    );
    assert.equal(r.type, 'info');
    assert.equal(
        r.text,
        '"F" nicht vollständig dupliziert. ' +
            'Intelligente Listen von Rekordbox nicht kopiert: "S1", "S2"'
    );
});

test('tracks stored on a folder itself, in none of its lists, are counted in the text', async () => {
    // Live mode answers a folder with the tracks of its lists plus its own rows.
    const api = fakeApi({ lists: { f: ['1', '2', '8', '9'], a: ['1', '2'] } });
    const r = await copy(folder('f', 'F', [list('a', 'A')]), api);
    assert.equal(r.type, 'info');
    assert.equal(
        r.text,
        '"F" nicht vollständig dupliziert. ' +
            'Direkt im Ordner statt in einer Liste, nicht kopiert: 2 Tracks'
    );
    assert.equal(api.posts.length, 2);
});

test('many skipped lists: the first names, then a count', async () => {
    const children = Array.from({ length: PLAYLIST_COPY_MAX_NAMES + 3 }, (_, i) =>
        rbSmart(`s${i}`, `S${i}`)
    );
    const r = await copy(folder('1', 'F', children), fakeApi());
    assert.match(r.text, /"S9" und 3 weitere$/);
    assert.doesNotMatch(r.text, /"S10"/);
});

test('app and XML smart lists keep their rules', async () => {
    const api = fakeApi();
    const app = list('9', 'Fast', { Type: '4', SmartList: RULES, smart_list: null });
    assert.equal((await copy(app, api)).type, 'success');
    assert.equal(api.posts[0].url, '/api/playlists/smart/create');
    assert.deepEqual(api.posts[0].body, {
        name: 'Fast (Kopie)',
        parent_id: 'ROOT',
        criteria: RULES,
    });
    await copy(folder('1', 'F', [app]), api);
    assert.deepEqual(api.posts[2].body, { name: 'Fast', parent_id: 'new2', criteria: RULES });
});

test('Rekordbox runs: the text of the route, nothing created', async () => {
    const api = fakeApi({
        onPost: () => {
            throw httpError(409, 'Rekordbox is running. Close it before changing playlists.');
        },
    });
    for (const node of [list('7', 'Set'), folder('1', 'F', [list('7', 'Set')])]) {
        const before = api.posts.length;
        const r = await copy(node, api);
        assert.equal(r.type, 'error');
        assert.equal(
            r.text,
            'Duplizieren fehlgeschlagen: Rekordbox is running. Close it before changing playlists.'
        );
        assert.equal(api.posts.length, before + 1);
    }
});

test('`status: "error"` inside a 200 answer is a failure', async () => {
    const answers = [
        { data: { status: 'error' } },
        { data: { status: 'error', id: '5' } },
        { data: { status: 'success' } },
        {},
    ];
    for (const answer of answers) {
        const r = await copy(list('7', 'Set'), fakeApi({ onPost: () => answer }));
        assert.equal(r.type, 'error');
        assert.match(r.text, /fehlgeschlagen: "Set \(Kopie\)" konnte nicht angelegt werden/);
    }
});

test('a failure halfway stops, says what is there and is no success', async () => {
    const api = fakeApi({
        lists: { a: ['1'], b: ['2'], c: ['3'] },
        onPost: (body) => {
            if (body.name === 'B') throw httpError(500, 'Could not create the playlist.');
        },
    });
    const tree = folder('1', 'F', [
        list('a', 'A'),
        list('b', 'B'),
        list('c', 'C'),
        rbSmart('9', 'S'),
    ]);
    const r = await copy(tree, api);
    assert.equal(r.type, 'error');
    assert.equal(r.reload, true);
    assert.equal(
        r.text,
        'Duplizieren abgebrochen bei "B": Could not create the playlist. ' +
            '1 von 3 Listen sind in "F (Kopie)". ' +
            'Intelligente Listen von Rekordbox nicht kopiert: "S"'
    );
    assert.deepEqual(
        api.posts.map(({ body }) => body.name),
        ['F (Kopie)', 'A', 'B']
    );
});

test('no answer to the create call: the list may be incomplete', async () => {
    const api = fakeApi({
        lists: { 7: ['1'] },
        onPost: () => {
            throw timeoutError();
        },
    });
    const r = await copy(list('7', 'Set'), api);
    assert.equal(r.type, 'error');
    assert.match(r.text, /Keine Antwort .*"Set \(Kopie\)" kann unvollständig sein/);
    assert.equal(api.posts.length, 1); // never sent twice: that would make a second list
});

test('the original cannot be read: nothing is created', async () => {
    const api = fakeApi({
        onGet: () => {
            throw timeoutError();
        },
    });
    const r = await copy(list('7', 'Set'), api);
    assert.equal(r.type, 'error');
    assert.equal(api.posts.length, 0);
});

test('the copy cannot be read back: created, but not called a success', async () => {
    const api = fakeApi({
        lists: { 7: ['1'] },
        onGet: (url) => {
            if (url.includes('new')) throw httpError(404);
        },
    });
    const r = await copy(list('7', 'Set'), api);
    assert.equal(r.type, 'error');
    assert.match(r.text, /"Set \(Kopie\)" ist angelegt, konnte aber nicht geprüft werden/);
    assert.doesNotMatch(r.text, /fehlgeschlagen|abgebrochen|Listen sind in/);
    assert.equal(r.reload, true);
});

test('inside a folder a list that cannot be read back is counted as created', async () => {
    const api = fakeApi({
        onGet: (url) => {
            if (url.includes('new3')) throw httpError(404);
        },
    });
    const r = await copy(folder('1', 'F', [list('a', 'A'), list('b', 'B'), list('c', 'C')]), api);
    assert.equal(r.type, 'error');
    assert.match(r.text, /abgebrochen bei "B": "B" ist angelegt/);
    assert.match(r.text, /2 von 3 Listen sind in "F \(Kopie\)"/);
});

const mixedFolder = () =>
    folder('1', 'F', [
        list('s1', 'S1', { Type: '4', SmartList: RULES }),
        list('s2', 'S2', { Type: '4', SmartList: RULES }),
        folder('2', 'Sub', [list('s3', 'S3', { Type: '4', SmartList: RULES }), list('a', 'A')]),
        folder('3', 'Empty', []),
    ]);

test('ids made from a clock with 15.6 ms steps stay distinct', async () => {
    // app/database.py: pl_<ms>. Only the pauses of the helper move this clock.
    let now = 1_000_000;
    const ids = [];
    const api = fakeApi({
        onPost: () => {
            const id = `pl_${Math.floor(Math.floor(now / 15.625) * 15.625)}`;
            ids.push(id);
            return { data: { status: 'success', id } };
        },
    });
    const waits = [];
    const r = await duplicatePlaylist(mixedFolder(), api, {
        sleep: async (ms) => {
            waits.push(ms);
            now += ms;
        },
    });
    assert.equal(r.type, 'success');
    assert.equal(ids.length, 7);
    assert.equal(new Set(ids).size, 7);
    assert.deepEqual(waits, Array(7).fill(PLAYLIST_COPY_GAP_MS));
});

test('an id that comes back twice stops the copy and is no success', async () => {
    const api = fakeApi({ onPost: () => ({ data: { status: 'success', id: 'pl_1' } }) });
    const r = await copy(mixedFolder(), api);
    assert.equal(r.type, 'error');
    assert.match(r.text, /abgebrochen bei "S1": Das Backend hat die ID pl_1 zweimal vergeben/);
    assert.match(r.text, /0 von 4 Listen/);
    assert.equal(api.posts.length, 2);
});

test('a second click while a copy runs does nothing; afterwards it works again', async () => {
    let release;
    const gate = new Promise((resolve) => {
        release = resolve;
    });
    const api = fakeApi({ onPost: () => gate });
    const started = [];
    const click = () =>
        duplicatePlaylist(list('7', 'Set'), api, { onStart: (text) => started.push(text) });
    const first = click();
    assert.equal(await click(), null);
    assert.deepEqual(started, ['"Set" wird dupliziert …']);
    release();
    assert.equal((await first).type, 'success');
    assert.equal(api.posts.length, 1);

    // A failed copy frees the lock too.
    await copy(
        list('7', 'Set'),
        fakeApi({
            onPost: () => {
                throw httpError(500);
            },
        })
    );
    assert.equal((await copy(list('7', 'Set'), api)).type, 'success');
});
