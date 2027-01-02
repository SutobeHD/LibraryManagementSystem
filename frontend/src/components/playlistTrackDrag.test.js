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

import { FOLDER_OPEN_HOLD_MS } from '../config/constants.js';

const TREE = [
    { ID: '10', Name: 'Warmup', Type: '1', ParentID: 'ROOT' },
    {
        ID: '20',
        Name: 'Sets',
        Type: '0',
        ParentID: 'ROOT',
        Children: [
            { ID: '21', Name: 'Peak', Type: '1', ParentID: '20' },
            {
                ID: '22',
                Name: 'Old sets',
                Type: '0',
                ParentID: '20',
                Children: [{ ID: '23', Name: 'Closing', Type: '1', ParentID: '22' }],
            },
        ],
    },
    { ID: '30', Name: 'Fast', Type: '4', ParentID: 'ROOT' },
];
const [PLAYLIST, FOLDER, SMART] = TREE;
const CLOSED_FOLDER = FOLDER.Children[1]; // only the first level starts open
const TRACKS = ['501', '502', '503'].map((id) => ({ id, Title: `T${id}`, Artist: 'A', BPM: 128 }));

// PlaylistBrowser's first useState calls are tree, selected playlist, collection shown,
// playlist tracks, all tracks. Setters only log: nothing renders again on the server.
const React = createRequire(import.meta.url)('react');
const jsxRuntimes = ['react/jsx-runtime', 'react/jsx-dev-runtime'].map(
    createRequire(import.meta.url)
);
const real = {
    useState: React.useState,
    useLayoutEffect: React.useLayoutEffect,
    useEffect: React.useEffect,
    useSyncExternalStore: React.useSyncExternalStore,
};
const realJsx = jsxRuntimes.map((runtime) => ({ ...runtime }));
let seeds = [];
let marks = [];
let elements = [];
let nodes = []; // the PlaylistNode elements, to mount one of them alone
let cleanups = null; // a list: effects run and leave their cleanup here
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
    // The server runs no effects; `mountNode` needs those of a tree node.
    React.useEffect = (effect) => {
        if (cleanups) cleanups.push(effect());
    };
    // The analysis bar names no snapshot for the server, where React wants one.
    React.useSyncExternalStore = (subscribe, snapshot) =>
        real.useSyncExternalStore(subscribe, snapshot, snapshot);
    for (const runtime of jsxRuntimes) {
        for (const name of ['jsx', 'jsxs', 'jsxDEV']) {
            const make = runtime[name];
            if (!make) continue;
            runtime[name] = (type, props, ...rest) => {
                if (typeof type === 'string') elements.push({ type, props });
                else if (type.name === 'PlaylistNode') nodes.push({ type, props });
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
    // lastPlaylist.js listens on `window` while it loads; with one around for longer,
    // react-hot-toast would take this for a browser and ask for `document`.
    globalThis.window = new EventTarget();
    await vite.ssrLoadModule('/src/utils/lastPlaylist.js');
    delete globalThis.window;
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
        nodes = [];
        seeds = [TREE, selected, !selected, selected ? TRACKS : [], TRACKS];
        renderToStaticMarkup(React.createElement(Browser, { libraryStatus: { mode: 'live' } }));
        marks = [];
        calls.length = 0;
        return {
            rows: trackRows(),
            node: ({ ID }) => elements.find((e) => e.props['data-pl-id'] === ID).props,
            mountNode: ({ ID }) => {
                const { type, props } = nodes.find((n) => n.props.node.ID === ID);
                elements = [];
                cleanups = [];
                renderToStaticMarkup(React.createElement(type, props));
                const unmount = cleanups;
                cleanups = null;
                return {
                    row: elements.find((e) => e.props['data-pl-id'] === ID).props,
                    unmount: () => unmount.forEach((cleanup) => cleanup?.()),
                };
            },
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
        leave: (target, to = null) =>
            fire((e) => {
                e.relatedTarget = to;
                e.currentTarget.contains = (other) => other === 'inside the row';
                target.onDragLeave(e);
            }),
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

/** Runs `steps` on a stopped clock; `opened()` tells whether a folder was opened since. */
const onStoppedClock = (t, steps) => {
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const page = (globalThis.document = new EventTarget());
    try {
        steps({
            page,
            wait: (ms) => t.mock.timers.tick(ms),
            opened: () => marks.includes(true),
        });
    } finally {
        delete globalThis.document;
    }
};

test('a closed folder opens when a track is held over it, and takes no track itself', (t) => {
    assert.ok(FOLDER_OPEN_HOLD_MS >= 600 && FOLDER_OPEN_HOLD_MS <= 800);
    const { rows, node } = show(null);
    onStoppedClock(t, ({ wait, opened }) => {
        const folder = node(CLOSED_FOLDER);
        const drag = startDrag(rows[0]);
        // The browser repeats `dragover` also while the pointer rests.
        assert.deepEqual(drag.over(folder), { allowed: false, effect: 'none', mark: null });
        wait(FOLDER_OPEN_HOLD_MS / 2);
        drag.over(folder);
        drag.leave(folder, 'inside the row'); // from the icon to the name
        wait(FOLDER_OPEN_HOLD_MS / 2 - 1);
        assert.equal(opened(), false);
        wait(1);
        assert.equal(opened(), true);
    });
    assert.deepEqual(calls, []);
});

test('leaving the folder, dropping, ending the drag or unmounting stops the wait', (t) => {
    const { rows, mountNode } = show(null);
    onStoppedClock(t, ({ page, wait, opened }) => {
        const ends = {
            leave: (drag, { row }) => drag.leave(row, 'another row'),
            'leave the window': (drag, { row }) => drag.leave(row),
            drop: (drag, { row }) => drag.drop(row),
            'drag end': () => page.dispatchEvent(new Event('dragend')),
            unmount: (drag, { unmount }) => unmount(),
        };
        for (const [name, end] of Object.entries(ends)) {
            const folder = mountNode(CLOSED_FOLDER);
            const drag = startDrag(rows[0]);
            drag.over(folder.row);
            wait(FOLDER_OPEN_HOLD_MS - 1);
            end(drag, folder);
            wait(FOLDER_OPEN_HOLD_MS * 2);
            assert.equal(opened(), false, name);
            // Coming back starts from zero.
            drag.over(folder.row);
            wait(FOLDER_OPEN_HOLD_MS - 1);
            assert.equal(opened(), false, name);
            wait(1);
            assert.equal(opened(), true, name);
        }
    });
});

test('nothing opens over an open folder, a playlist or while a tree node is dragged', (t) => {
    const { rows, node } = show(null);
    onStoppedClock(t, ({ wait, opened }) => {
        for (const [from, over] of [
            [rows[0], FOLDER],
            [rows[0], PLAYLIST],
            [rows[0], SMART],
            [node(PLAYLIST), CLOSED_FOLDER],
            [node(FOLDER), CLOSED_FOLDER],
        ]) {
            startDrag(from).over(node(over));
            wait(FOLDER_OPEN_HOLD_MS * 2);
            assert.equal(opened(), false, over.Name);
        }
    });
});
