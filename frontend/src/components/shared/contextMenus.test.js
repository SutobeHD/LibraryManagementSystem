/**
 * node --test frontend/src/components/shared/contextMenus.test.js
 *
 * The app-wide context-menu system: the item model (separator tidy-up, submenu search,
 * which targets keep the input menu) and every surface's item builder — which items a
 * right-click shows, when they are disabled and which handler each one calls.
 */

import assert from 'node:assert/strict';
import test from 'node:test';

import {
    SEPARATOR,
    filterSubmenu,
    isEditableTarget,
    isTextInput,
    normalizeItems,
    selectionAt,
} from './contextMenuModel.js';
import {
    artistTitle,
    catalogItemMenuItems,
    catalogViewMenuItems,
    columnMenuItems,
    downloadTaskMenuItems,
    downloadViewMenuItems,
    duplicateGroupMenuItems,
    duplicateTrackMenuItems,
    duplicateViewMenuItems,
    formatConverterFileMenuItems,
    formatConverterMenuItems,
    importFileMenuItems,
    importViewMenuItems,
    playlistMenuItems,
    rankingSourceMenuItems,
    scTaskMenuItems,
    scViewMenuItems,
    trackMenuItems,
    usbDeviceMenuItems,
    usbViewMenuItems,
    xmlCleanMenuItems,
} from './viewMenus.js';

const ids = (items) => items.map((i) => (i.separator ? '|' : i.id));
const byId = (items, id) => items.find((i) => i.id === id);

/** Records every call as [name, ...args]; any property read is a handler. */
const recorder = () => {
    const calls = [];
    const handlers = new Proxy(
        {},
        {
            get:
                (_, name) =>
                (...args) =>
                    calls.push([name, ...args]),
        }
    );
    return { calls, handlers };
};

// ── model ────────────────────────────────────────────────────────────────────

test('normalizeItems drops falsy entries and stray separators', () => {
    const a = { id: 'a' };
    const b = { id: 'b' };
    assert.deepEqual(
        ids(normalizeItems([SEPARATOR, false, a, SEPARATOR, null, SEPARATOR, b, SEPARATOR])),
        ['a', '|', 'b']
    );
    assert.deepEqual(normalizeItems([SEPARATOR, undefined]), []);
    assert.deepEqual(normalizeItems(null), []);
});

test('filterSubmenu matches labels case-insensitively and drops separators', () => {
    const items = [{ id: 'x', label: 'Techno Peak' }, SEPARATOR, { id: 'y', label: 'House' }];
    assert.deepEqual(ids(filterSubmenu(items, '')), ['x', '|', 'y']);
    assert.deepEqual(ids(filterSubmenu(items, '  peak ')), ['x']);
    assert.deepEqual(filterSubmenu(items, 'dnb'), []);
});

test('text fields keep the input menu, other controls do not', () => {
    assert.equal(isTextInput({ tagName: 'INPUT', type: 'text' }), true);
    assert.equal(isTextInput({ tagName: 'INPUT', type: '' }), true);
    assert.equal(isTextInput({ tagName: 'INPUT', type: 'search' }), true);
    assert.equal(isTextInput({ tagName: 'INPUT', type: 'checkbox' }), false);
    assert.equal(isTextInput({ tagName: 'INPUT', type: 'range' }), false);
    assert.equal(isTextInput({ tagName: 'TEXTAREA' }), true);
    assert.equal(isEditableTarget({ tagName: 'DIV', isContentEditable: true }), true);
    assert.equal(isEditableTarget({ tagName: 'DIV' }), false);
    assert.equal(isEditableTarget(null), false);
});

test('selectionAt offers a selection only when the click lies in it', () => {
    const target = { tagName: 'SPAN' };
    const sel = (text, inside) => ({
        toString: () => text,
        containsNode: (node, partial) => partial === true && node === target && inside,
    });
    assert.equal(selectionAt(sel('Daft Punk', true), target), 'Daft Punk');
    assert.equal(selectionAt(sel('Daft Punk', false), target), '');
    assert.equal(selectionAt(sel('   ', true), target), '');
    assert.equal(selectionAt(null, target), '');
});

// ── library: track rows ──────────────────────────────────────────────────────

const TRACK = { id: '42', Title: 'Strobe', Artist: 'deadmau5', path: 'C:/m/strobe.aiff' };

test('track menu keeps every action of the old popup, in order', () => {
    const { calls, handlers } = recorder();
    const a = new Proxy(
        {
            playlists: [
                { ID: '7', Name: 'Peak Time' },
                { ID: '8', Name: 'Warm Up' },
            ],
            contextActions: (t) => [
                { id: 'exclude', label: `Exclude ${t.Title}`, onSelect: handlers.exclude },
            ],
        },
        { get: (target, k) => (k in target ? target[k] : handlers[k]) }
    );
    const items = trackMenuItems(TRACK, a);
    assert.deepEqual(ids(items), [
        'play',
        'edit',
        'edit-meta',
        'analyze',
        'reveal',
        'copy',
        '|',
        'soundcloud',
        'assign-artist',
        '|',
        'exclude',
        '|',
        'add-to-playlist',
        '|',
        'remove-from-playlist',
        '|',
        'delete',
    ]);
    assert.equal(byId(items, 'exclude').label, 'Exclude Strobe');
    assert.equal(byId(items, 'delete').danger, true);

    byId(items, 'copy').onSelect();
    byId(items, 'reveal').onSelect();
    byId(items, 'remove-from-playlist').onSelect();
    byId(items, 'delete').onSelect();
    byId(items, 'exclude').onSelect();
    const sub = byId(items, 'add-to-playlist');
    assert.equal(sub.searchable, true);
    assert.deepEqual(ids(sub.children), ['playlist-7', 'playlist-8']);
    sub.children[1].onSelect();

    assert.deepEqual(calls, [
        ['copy', 'deadmau5 - Strobe'],
        ['reveal', 'C:/m/strobe.aiff'],
        ['remove', '42'],
        ['delete', TRACK],
        ['exclude', TRACK],
        ['addToPlaylist', '8', '42'],
    ]);
});

test('track menu without optional handlers leaves no dangling separators', () => {
    const noop = () => {};
    const items = trackMenuItems(
        { ID: 9, Title: 'x' },
        {
            edit: noop,
            editMeta: noop,
            analyze: noop,
            reveal: noop,
            copy: noop,
            openSoundCloud: noop,
            assignArtist: noop,
            playlists: [{ ID: '1', Name: 'p' }],
        }
    );
    // No addToPlaylist handler → no submenu even with playlists; no path → greyed out.
    assert.deepEqual(ids(items), [
        'edit',
        'edit-meta',
        'analyze',
        'reveal',
        'copy',
        '|',
        'soundcloud',
        'assign-artist',
    ]);
    assert.equal(byId(items, 'analyze').disabled, true);
    assert.equal(byId(items, 'reveal').disabled, true);
    assert.equal(byId(items, 'assign-artist').disabled, false);
    assert.equal(artistTitle({}), '? - ?');
});

test('column menu: optional columns as check items that keep the menu open', () => {
    const toggled = [];
    const items = columnMenuItems(
        [
            { id: 'index', label: '#', fixed: true },
            { id: 'BPM', label: 'BPM' },
            { id: 'Genre', label: 'Genre' },
        ],
        new Set(['index', 'BPM']),
        (id) => toggled.push(id)
    );
    assert.deepEqual(ids(items), ['col-BPM', 'col-Genre']);
    assert.deepEqual(
        items.map((i) => [i.checked, i.keepOpen]),
        [
            [true, true],
            [false, true],
        ]
    );
    items[1].onSelect();
    assert.deepEqual(toggled, ['Genre']);
});

// ── library: playlist tree ───────────────────────────────────────────────────

test('playlist menu per node type, root without rename/duplicate/delete', () => {
    const { calls, handlers } = recorder();
    const playlist = { ID: '5', Name: 'Peak', Type: '1' };
    assert.deepEqual(ids(playlistMenuItems(playlist, handlers)), [
        'show-tracks',
        'rename',
        'duplicate',
        'export-xml',
        'delete',
        '|',
        'new-folder',
        'new-playlist',
        'new-smart',
    ]);
    const smart = playlistMenuItems({ ID: '6', Name: 'Smart', Type: '4' }, handlers);
    assert.deepEqual(ids(smart).slice(0, 2), ['show-tracks', 'edit-smart']);
    const folder = playlistMenuItems({ ID: '3', Name: 'Sets', Type: '0' }, handlers);
    assert.equal(byId(folder, 'show-tracks'), undefined);

    const root = playlistMenuItems({ ID: 'ROOT', Name: 'Collection', Type: '0' }, handlers);
    assert.deepEqual(ids(root), ['export-xml', '|', 'new-folder', 'new-playlist', 'new-smart']);
    assert.equal(byId(root, 'export-xml').label, 'Export collection as Rekordbox XML');

    byId(playlistMenuItems(playlist, handlers), 'delete').onSelect();
    byId(folder, 'new-playlist').onSelect();
    assert.deepEqual(calls, [
        ['remove', playlist],
        ['createPlaylist', { ID: '3', Name: 'Sets', Type: '0' }],
    ]);
});

// ── the nine views ───────────────────────────────────────────────────────────

test('library label/album cards and grid background', () => {
    const { calls, handlers } = recorder();
    const items = catalogItemMenuItems({ id: 3, name: 'Drumcode' }, handlers);
    assert.deepEqual(ids(items), ['open', 'merge', '|', 'copy-name']);
    byId(items, 'merge').onSelect();
    byId(items, 'copy-name').onSelect();
    assert.deepEqual(calls, [
        ['merge', 'Drumcode'],
        ['copy', 'Drumcode'],
    ]);
    assert.equal(catalogViewMenuItems({ loading: true }, handlers)[0].disabled, true);
});

test('ranking sources: folders expand, playlists and cards start a run', () => {
    const { handlers } = recorder();
    const folder = rankingSourceMenuItems({ name: 'Sets', folder: true, open: false }, handlers);
    assert.deepEqual(ids(folder), ['toggle', '|', 'copy-name']);
    assert.equal(folder[0].label, 'Expand folder');
    assert.equal(
        rankingSourceMenuItems({ name: 'Sets', folder: true, open: true }, handlers)[0].label,
        'Collapse folder'
    );
    assert.deepEqual(ids(rankingSourceMenuItems({ name: 'Drumcode' }, handlers)), [
        'start',
        '|',
        'copy-name',
    ]);
});

test('import manager task cards', () => {
    const { calls, handlers } = recorder();
    const local = downloadTaskMenuItems(
        { _src: 'import', title: 'Strobe', artist: 'deadmau5', file_path: 'C:/in/strobe.aiff' },
        handlers
    );
    assert.deepEqual(ids(local), ['copy-title', 'copy-path', 'reveal']);
    const failed = downloadTaskMenuItems(
        { _src: 'soundcloud', title: 'X', url: 'https://soundcloud.com/a/x', error: 'HTTP 404' },
        handlers
    );
    assert.deepEqual(ids(failed), ['copy-title', 'open-url', 'copy-error']);
    byId(local, 'copy-title').onSelect();
    byId(failed, 'open-url').onSelect();
    assert.deepEqual(calls, [
        ['copy', 'deadmau5 - Strobe'],
        ['openUrl', 'https://soundcloud.com/a/x'],
    ]);
    // Nothing to offer → empty, so the list's own menu takes the click.
    assert.deepEqual(downloadTaskMenuItems({ _src: 'import' }, handlers), []);
    assert.equal(downloadViewMenuItems({ live: true }, handlers)[1].label, 'Liste pausieren');
    assert.equal(downloadViewMenuItems({ live: false }, handlers)[1].label, 'Live-Aktualisierung');
});

test('soundcloud tasks and page', () => {
    const { calls, handlers } = recorder();
    const items = scTaskMenuItems({ url: 'https://soundcloud.com/a/b' }, handlers);
    assert.deepEqual(ids(items), ['copy-url', 'open-url', 'reuse-url']);
    byId(items, 'reuse-url').onSelect();
    assert.deepEqual(calls, [['reuse', 'https://soundcloud.com/a/b']]);
    assert.deepEqual(scTaskMenuItems({}, handlers), []);
    const page = scViewMenuItems({ loggedIn: true, loggingIn: true }, handlers);
    assert.deepEqual(ids(page), ['open-soundcloud', 'login']);
    assert.equal(byId(page, 'login').label, 'Reconnect account');
    assert.equal(byId(page, 'login').disabled, true);
});

test('usb devices act on the clicked device', () => {
    const { calls, handlers } = recorder();
    const dev = { device_id: 'd1', drive: 'E:' };
    const full = usbDeviceMenuItems(
        dev,
        { connected: true, registered: true, selected: false },
        handlers
    );
    assert.deepEqual(ids(full), [
        'select',
        'copy-drive',
        '|',
        'rename',
        'eject',
        '|',
        'delete-profile',
    ]);
    byId(full, 'eject').onSelect();
    byId(full, 'delete-profile').onSelect();
    assert.deepEqual(calls, [
        ['eject', dev],
        ['deleteProfile', 'd1'],
    ]);
    const offline = usbDeviceMenuItems(
        dev,
        { connected: false, registered: false, selected: true },
        handlers
    );
    assert.deepEqual(ids(offline), ['copy-drive']);
    const view = usbViewMenuItems(
        { scanning: false, syncing: false, connectedProfiles: 0 },
        handlers
    );
    assert.deepEqual(
        view.map((i) => [i.id, !!i.disabled]),
        [
            ['scan', false],
            ['sync-all', true],
        ]
    );
});

test('duplicate finder groups, cards and empty state', () => {
    const { calls, handlers } = recorder();
    const group = { duplicates: [{ path: 'C:/a.mp3' }, { path: 'C:/a.flac' }, {}] };
    const g = duplicateGroupMenuItems(group, handlers);
    assert.deepEqual(ids(g), ['open', 'copy-paths']);
    assert.equal(byId(g, 'copy-paths').label, 'Copy 2 paths');
    byId(g, 'copy-paths').onSelect();
    const card = duplicateTrackMenuItems({ path: 'C:/a.flac' }, { isMaster: true }, handlers);
    assert.deepEqual(ids(card), ['keep', '|', 'reveal', 'copy-path']);
    assert.equal(byId(card, 'keep').disabled, true);
    assert.deepEqual(calls, [['copy', 'C:/a.mp3\nC:/a.flac']]);

    // A non-master card mirrors its Remove tick; without a toggle handler there is none.
    const other = duplicateTrackMenuItems(
        { path: 'C:/a.mp3' },
        { isMaster: false, willRemove: true },
        handlers
    );
    assert.deepEqual(ids(other), ['keep', 'remove-on-merge', '|', 'reveal', 'copy-path']);
    assert.equal(byId(other, 'keep').disabled, false);
    assert.equal(byId(other, 'remove-on-merge').checked, true);
    byId(other, 'remove-on-merge').onSelect();
    assert.deepEqual(calls.at(-1), ['toggleRemove']);
    const noToggle = duplicateTrackMenuItems(
        { path: 'C:/a.mp3' },
        { isMaster: false, willRemove: false },
        { keep() {}, copy() {}, reveal() {} }
    );
    assert.deepEqual(ids(noToggle), ['keep', '|', 'reveal', 'copy-path']);

    // Page menu: Scan when idle, Cancel while a scan runs (off until the job id is known).
    assert.deepEqual(ids(duplicateViewMenuItems({ scanning: false }, handlers)), ['scan']);
    const running = duplicateViewMenuItems({ scanning: true, canCancel: false }, handlers);
    assert.deepEqual(ids(running), ['cancel']);
    assert.equal(running[0].disabled, true);
    const cancellable = duplicateViewMenuItems(
        { scanning: true, canCancel: true, cancelling: false },
        handlers
    );
    assert.equal(cancellable[0].disabled, false);
    cancellable[0].onSelect();
    assert.deepEqual(calls.at(-1), ['cancel']);
    assert.equal(
        duplicateViewMenuItems({ scanning: true, canCancel: true, cancelling: true }, handlers)[0]
            .disabled,
        true
    );
    assert.equal(duplicateViewMenuItems({ scanning: true }, { scan() {} })[0].disabled, true);
});

test('format converter page and dry-run files', () => {
    const { handlers } = recorder();
    assert.deepEqual(ids(formatConverterMenuItems({ canDryRun: false }, handlers)), [
        'dry-run',
        'reload-manifests',
    ]);
    const busy = formatConverterMenuItems(
        { canDryRun: true, batchId: 'b1', manifestPath: 'C:/x/m.json' },
        handlers
    );
    assert.deepEqual(ids(busy), [
        'dry-run',
        'reload-manifests',
        '|',
        'copy-batch',
        'copy-manifest',
    ]);
    assert.equal(byId(busy, 'dry-run').disabled, false);
    assert.deepEqual(ids(formatConverterFileMenuItems({ source: 'C:/m/a.mp3' }, handlers)), [
        'reveal',
        'copy-path',
    ]);
});

test('audio import rows by status, and the page', () => {
    const { calls, handlers } = recorder();
    const pending = importFileMenuItems(
        { id: 'f1', name: 'a.wav', status: 'pending' },
        { importing: false },
        handlers
    );
    assert.deepEqual(ids(pending), ['copy-name', '|', 'remove']);
    assert.deepEqual(
        ids(
            importFileMenuItems(
                { id: 'f1', name: 'a.wav', status: 'pending' },
                { importing: true },
                handlers
            )
        ),
        ['copy-name']
    );
    const done = importFileMenuItems(
        { id: 'f2', name: 'b.wav', status: 'success', trackId: 77 },
        { importing: false },
        handlers
    );
    assert.deepEqual(ids(done), ['open-editor', 'copy-name']);
    const failed = importFileMenuItems(
        { id: 'f3', name: 'c.wav', status: 'error', error: 'decode failed' },
        { importing: false },
        handlers
    );
    assert.deepEqual(ids(failed), ['copy-error', 'copy-name']);
    byId(done, 'open-editor').onSelect();
    byId(pending, 'remove').onSelect();
    assert.deepEqual(calls, [
        ['openInEditor', 77],
        ['remove', 'f1'],
    ]);
    assert.deepEqual(ids(importViewMenuItems({ importing: false, fileCount: 0 }, handlers)), [
        'browse-files',
        'browse-folder',
    ]);
    const page = importViewMenuItems({ importing: true, fileCount: 2 }, handlers);
    assert.deepEqual(ids(page), ['browse-files', 'browse-folder', '|', 'start']);
    assert.equal(byId(page, 'start').disabled, true);
});

test('xml cleaner menu follows the page state', () => {
    const { handlers } = recorder();
    assert.deepEqual(ids(xmlCleanMenuItems({}, handlers)), ['choose']);
    assert.deepEqual(ids(xmlCleanMenuItems({ hasFile: true }, handlers)), ['choose', 'scan']);
    const scanning = xmlCleanMenuItems({ hasFile: true, scanning: true }, handlers);
    assert.equal(byId(scanning, 'scan').disabled, true);
    assert.deepEqual(ids(xmlCleanMenuItems({ hasFile: true, hasResult: true }, handlers)), [
        'reset',
    ]);
    assert.deepEqual(ids(xmlCleanMenuItems({ error: 'bad xml' }, handlers)), [
        'choose',
        '|',
        'copy-error',
    ]);
});
