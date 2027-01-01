/**
 * Dragging a track row onto the playlist tree: the real PlaylistBrowser and TrackTable,
 * rendered once on the server, their drag handlers called with a browser-like DataTransfer.
 * Only the HTTP client and the toasts are stand-ins.
 *
 *   node --test frontend/src/components/playlistTrackDrag.test.js
 */
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

import { createServer } from 'vite';

const TREE = [
    { ID: '10', Name: 'Warmup', Type: '1', ParentID: 'ROOT' },
    {
        ID: '20',
        Name: 'Sets',
        Type: '0',
        ParentID: 'ROOT',
        Children: [{ ID: '21', Name: 'Peak', Type: '1', ParentID: '20' }],
    },
    { ID: '30', Name: 'Fast', Type: '4', ParentID: 'ROOT' },
];
const [PLAYLIST, FOLDER, SMART] = TREE;
const TRACKS = ['501', '502', '503'].map((id) => ({ id, Title: `T${id}`, Artist: 'A', BPM: 128 }));

// PlaylistBrowser's first useState calls are tree, selected playlist, collection shown,
// playlist tracks, all tracks. Setters only log: nothing renders again on the server.
const React = createRequire(import.meta.url)('react');
const jsxRuntimes = ['react/jsx-runtime', 'react/jsx-dev-runtime'].map(
    createRequire(import.meta.url)
);
const real = { useState: React.useState, useLayoutEffect: React.useLayoutEffect };
const realJsx = jsxRuntimes.map((runtime) => ({ ...runtime }));
let seeds = [];
let marks = [];
let elements = [];
const calls = (globalThis.__dragTestCalls = []);

let vite;
let show;
let showTable;

before(async () => {
    globalThis.localStorage ??= { getItem: () => null, setItem() {} };
    React.useState = (initial) => {
        const [value] = real.useState(seeds.length ? seeds.shift() : initial);
        return [value, (next) => marks.push(next)];
    };
    // The handlers read the newest props from refs that a layout effect fills.
    React.useLayoutEffect = (effect, deps) => {
        if (!deps) effect();
    };
    for (const runtime of jsxRuntimes) {
        for (const name of ['jsx', 'jsxs', 'jsxDEV']) {
            const make = runtime[name];
            if (!make) continue;
            runtime[name] = (type, props, ...rest) => {
                if (typeof type === 'string') elements.push({ type, props });
                return make(type, props, ...rest);
            };
        }
    }
    const stubs = {
        api: `const post = async (url, body) => { globalThis.__dragTestCalls.push([url, body]); return { data: {} }; };
            const never = () => new Promise(() => {});
            export default { post, get: never, patch: never, delete: never };
            export const getScAuthMode = never, fetchLibraryTracks = never, exportRekordboxXml = never;
            export const rekordboxXmlExportSummary = String;`,
        toast: `const say = (text) => globalThis.__dragTestCalls.push(['toast', text]);
            export const useToast = () => ({ success: say, error: say, info: say });`,
    };
    const stubOf = (id) =>
        /\/api\/api(\.js)?$/.test(id) ? 'api' : /\/ToastContext(\.jsx)?$/.test(id) ? 'toast' : null;
    vite = await createServer({
        root: fileURLToPath(new URL('../../', import.meta.url)),
        configFile: false,
        logLevel: 'error',
        appType: 'custom',
        server: { middlewareMode: true, hmr: false, ws: false, watch: null },
        optimizeDeps: { noDiscovery: true },
        esbuild: { jsx: 'automatic' },
        css: { postcss: {} },
        plugins: [
            {
                name: 'drag-test-stubs',
                enforce: 'pre',
                resolveId: (id) => (stubOf(id) ? `\0stub-${stubOf(id)}` : null),
                load: (id) => (id.startsWith('\0stub-') ? stubs[id.slice(6)] : null),
            },
        ],
    });
    const { renderToStaticMarkup } = await import('react-dom/server');
    const { default: Browser } = await vite.ssrLoadModule('/src/components/PlaylistBrowser.jsx');

    const { default: TrackTable } = await vite.ssrLoadModule('/src/components/TrackTable.jsx');
    const has = (e, text) => e.props.className?.split(' ').includes(text);
    const trackRows = () =>
        elements.filter((e) => e.type === 'tr' && has(e, 'tt-row')).map((e) => e.props);

    showTable = (props) => {
        elements = [];
        renderToStaticMarkup(React.createElement(TrackTable, { tracks: TRACKS, ...props }));
        return trackRows();
    };

    /** Renders the view with `selected` open (null: the Collection) and returns its parts. */
    show = (selected) => {
        elements = [];
        seeds = [TREE, selected, !selected, selected ? TRACKS : [], TRACKS];
        renderToStaticMarkup(React.createElement(Browser, { libraryStatus: { mode: 'live' } }));
        marks = [];
        calls.length = 0;
        return {
            rows: trackRows(),
            node: ({ ID }) => elements.find((e) => e.props['data-pl-id'] === ID).props,
            root: elements.find((e) => e.props.onDrop && has(e, 'pb-4')).props,
        };
    };
});

after(async () => {
    Object.assign(React, real);
    jsxRuntimes.forEach((runtime, i) => Object.assign(runtime, realJsx[i]));
    delete globalThis.__dragTestCalls;
    await vite?.close();
});

/** Like the browser: `dragover` shows only the types, the data can be read on `drop`. */
const startDrag = (from) => {
    const data = new Map();
    const dataTransfer = {
        readable: true,
        effectAllowed: 'uninitialized',
        dropEffect: 'none',
        get types() {
            return [...data.keys()];
        },
        setData: (type, value) => data.set(type, value),
        getData: (type) => (dataTransfer.readable && data.get(type)) || '',
    };
    const fire = (handler, clientY = 10) => {
        const e = {
            dataTransfer,
            clientY,
            currentTarget: { getBoundingClientRect: () => ({ top: 0, height: 20 }) },
            prevented: false,
            stopped: false,
            preventDefault: () => (e.prevented = true),
            stopPropagation: () => (e.stopped = true),
        };
        handler(e);
        return e;
    };
    fire(from.onDragStart);
    return {
        dataTransfer,

        over(target, clientY) {
            dataTransfer.readable = false;
            dataTransfer.dropEffect = 'unset';
            marks = [];
            const e = fire(target.onDragOver, clientY);
            dataTransfer.readable = true;
            return { allowed: e.prevented, effect: dataTransfer.dropEffect, mark: marks.at(-1) };
        },
        // Fired even where `dragover` refused, a browser would not do that.
        drop: (target) => fire(target.onDrop),
    };
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test('a Collection row dropped on a playlist is added to it, with a ring and no line', async () => {
    const { rows, node } = show(null);
    assert.deepEqual(
        rows.map((r) => r.draggable),
        [true, true, true]
    );
    for (const target of [PLAYLIST, FOLDER.Children[0]]) {
        const drag = startDrag(rows[1]);
        assert.equal(drag.dataTransfer.effectAllowed, 'copyMove');
        for (const y of [1, 10, 19]) {
            assert.deepEqual(drag.over(node(target), y), {
                allowed: true,
                effect: 'copy',
                mark: 'center',
            });
        }
        calls.length = 0;
        drag.drop(node(target));
        await settle();
        assert.deepEqual(calls, [
            ['/api/playlists/add-track', { pid: target.ID, track_id: '502' }],
            ['toast', 'Track added to playlist!'],
        ]);
    }
});

test('a track does nothing on a folder, a smart list and the empty tree area', async () => {
    const { rows, node, root } = show(null);
    const drag = startDrag(rows[0]);
    for (const target of [node(FOLDER), node(SMART), root]) {
        const { allowed, effect, mark } = drag.over(target);
        assert.equal(allowed, false);
        assert.notEqual(effect, 'copy');
        assert.ok(!mark, 'no ring, no line');
        drag.drop(target);
    }
    await settle();
    assert.deepEqual(calls, []);
});

test('the rows of a list without an order take no track', async () => {
    for (const open of [null, SMART, FOLDER]) {
        const { rows } = show(open);
        const drag = startDrag(rows[0]);
        assert.equal(drag.over(rows[2]).allowed, false);
        drag.drop(rows[2]);
        await settle();
        assert.deepEqual(calls, []);
    }
});

test('a row of an open playlist still moves inside it, and can go to another one', async () => {
    const { rows, node } = show(PLAYLIST);
    const drag = startDrag(rows[0]);
    const over = drag.over(rows[2]);
    assert.deepEqual([over.allowed, over.effect], [true, 'move']);
    drag.drop(rows[2]);
    await settle();
    const [url, body] = calls[0];
    assert.equal(url, '/api/playlists/reorder');
    assert.deepEqual([body.pid, body.track_id, body.from_index], ['10', '501', 0]);

    calls.length = 0;
    drag.drop(node(FOLDER.Children[0]));
    await settle();
    assert.deepEqual(calls[0], ['/api/playlists/add-track', { pid: '21', track_id: '501' }]);
});

test('a dragged playlist is moved as before', async () => {
    const { node, root } = show(null);
    const drag = startDrag(node(PLAYLIST));
    assert.equal(drag.dataTransfer.effectAllowed, 'move');
    assert.deepEqual(
        [1, 10, 19].map((y) => drag.over(node(FOLDER), y)),
        ['top', 'center', 'bottom'].map((mark) => ({ allowed: true, effect: 'move', mark }))
    );
    drag.drop(node(FOLDER));
    await settle();
    assert.deepEqual(calls[0], [
        '/api/playlists/move',
        { pid: '10', parent_id: '20', target_id: '20', position: 'inside' },
    ]);

    calls.length = 0;
    assert.equal(drag.over(root).allowed, true);
    drag.drop(root);
    await settle();
    assert.equal(calls[0][0], '/api/playlists/move');
    assert.equal(calls[0][1].parent_id, 'ROOT');
});

test('a table that does not ask for it keeps its rows in place', () => {
    for (const row of showTable({})) {
        assert.equal(row.draggable, false);
        assert.deepEqual(startDrag(row).dataTransfer.types, []);
    }
});
