/**
 * node --test frontend/src/components/shared/contextMenus.test.js
 *
 * The app-wide context-menu system: the item model (separator tidy-up, submenu search,
 * when a surface steps aside, which side a flyout opens on) and every surface's item
 * builder — which items a right-click shows, when they are disabled and which handler
 * each one calls.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
    SEPARATOR,
    filterSubmenu,
    flyoutSide,
    isEditableTarget,
    isTextInput,
    normalizeItems,
    selectionAt,
    shouldOpen,
    withSelectionItem,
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
    similarRowMenuItems,
    trackMenuItems,
    usbDeviceMenuItems,
    usbViewMenuItems,
    xmlCleanMenuItems,
    xmlImportMenuItems,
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

test('withSelectionItem puts the copy item on top, only for a selection', () => {
    const own = [{ id: 'own' }];
    const copyItem = (text) => ({ id: 'copy-selection', text });
    assert.deepEqual(withSelectionItem(own, 'Daft Punk', copyItem), [
        { id: 'copy-selection', text: 'Daft Punk' },
        SEPARATOR,
        { id: 'own' },
    ]);
    assert.equal(withSelectionItem(own, '', copyItem), own);
});

/** DOM stand-in: a tree that answers contains / closest / querySelector for dialogs. */
class FakeElement {
    constructor(parent = null, { modal = false, tagName = 'DIV', type } = {}) {
        Object.assign(this, { parent, modal, tagName, type, children: [] });
        parent?.children.push(this);
    }

    contains(other) {
        for (let node = other; node; node = node.parent) if (node === this) return true;
        return false;
    }

    closest(selector) {
        assert.equal(selector, '[aria-modal="true"]');
        for (let node = this; node; node = node.parent) if (node.modal) return node;
        return null;
    }

    querySelector(selector) {
        assert.equal(selector, '[aria-modal="true"]');
        for (const child of this.children) {
            const hit = child.modal ? child : child.querySelector(selector);
            if (hit) return hit;
        }
        return null;
    }
}

test('a surface steps aside on text fields and empty item lists', () => {
    const page = new FakeElement();
    const label = new FakeElement(page);
    const items = [{ id: 'scan' }];
    assert.equal(shouldOpen(label, page, items), true);
    assert.equal(shouldOpen(new FakeElement(page, { tagName: 'INPUT' }), page, items), false);
    assert.equal(shouldOpen(label, page, []), false);
    assert.equal(shouldOpen(label, page, [false, SEPARATOR]), false);
    // A payload (the row itself) is built into items at render time.
    assert.equal(shouldOpen(label, page, { ID: '5', Name: 'Peak' }), true);
});

test('a dialog blocks the menu of the view it covers', () => {
    const items = [{ id: 'sync-all' }];
    // Rendered inside the page (USB format wizard): React bubbles its clicks to the page.
    const page = new FakeElement();
    const button = new FakeElement(page);
    const wizard = new FakeElement(page, { modal: true });
    const warning = new FakeElement(wizard);
    assert.equal(shouldOpen(warning, page, items), false);
    assert.equal(shouldOpen(wizard, page, items), false);
    // Menu key while the focus is still behind the dialog.
    assert.equal(shouldOpen(button, page, items), false);
    // A list inside the dialog keeps its own menu.
    assert.equal(shouldOpen(new FakeElement(warning), warning, items), true);

    // Portal to <body>: not inside the view in the DOM, but React bubbles through it.
    const body = new FakeElement();
    const view = new FakeElement(body);
    const portal = new FakeElement(body, { modal: true });
    assert.equal(shouldOpen(new FakeElement(portal), view, items), false);
    assert.equal(shouldOpen(new FakeElement(view), view, items), true);
});

test('the USB format wizard declares itself a dialog, or the page menu opens over it', () => {
    const source = readFileSync(new URL('../usb/UsbFormatWizard.jsx', import.meta.url), 'utf8');
    assert.match(source, /role="dialog"/);
    assert.match(source, /aria-modal="true"/);
});

test('flyouts flip by their real size, not by a minimum', () => {
    const viewport = { width: 1200, height: 800 };
    const at = (left, top) => ({ left, right: left + 220, top, bottom: top + 34 });
    const side = (anchor, width, height) => flyoutSide(anchor, { width, height }, viewport, 8);

    assert.deepEqual(side(at(100, 100), 320, 320), { right: true, down: true });
    // 300 px of room on the right: enough for a short list, not for long playlist names.
    assert.equal(side(at(680, 100), 200, 320).right, true);
    assert.equal(side(at(680, 100), 320, 320).right, false);
    // Near the bottom only a list that does not fit opens upwards.
    assert.equal(side(at(100, 600), 200, 100).down, true);
    assert.equal(side(at(100, 600), 200, 320).down, false);
    // No side fits: the roomier one.
    const narrow = flyoutSide(
        at(100, 100),
        { width: 320, height: 320 },
        { width: 500, height: 800 }
    );
    assert.equal(narrow.right, true);
});

// ── "Ähnliche Tracks" panel: result rows ─────────────────────────────────────

test('similar track row: play, similar and add to playlist hand over the row', () => {
    const row = { track_id: '9', title: 'Ghosts' };
    const { calls, handlers } = recorder();
    const items = similarRowMenuItems(row, {
        play: handlers.play,
        similar: handlers.similar,
        addToPlaylist: handlers.addToPlaylist,
        playlists: [{ ID: '7', Name: 'Peak Time' }],
    });
    assert.deepEqual(ids(items), ['play', 'similar', '|', 'add-to-playlist']);
    byId(items, 'similar').onSelect();
    const sub = byId(items, 'add-to-playlist');
    assert.equal(sub.searchable, true);
    sub.children[0].onSelect();
    assert.deepEqual(calls, [
        ['similar', row],
        ['addToPlaylist', { ID: '7', Name: 'Peak Time' }, row],
    ]);
});

test('similar track row without playlists: the entry is there but disabled', () => {
    const items = similarRowMenuItems({}, { addToPlaylist: () => {}, playlists: [] });
    assert.deepEqual(ids(items), ['add-to-playlist']);
    assert.equal(items[0].disabled, true);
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
        'track-editor',
        'edit',
        'edit-meta',
        'analyze',
        'reveal',
        'copy',
        '|',
        'similar',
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
    assert.equal(byId(items, 'track-editor').label, 'Im Track-Editor öffnen');
    assert.equal(byId(items, 'edit').label, 'Im Studio öffnen');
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

// Tasks as the backend sends them — no field the API does not have. The SoundCloud shape is
// pinned by tests/test_soundcloud_downloader_tasks.py, the import one is
// app/import_tracker.py:register. `_src` is added by DownloadManagerView.
const SC_TASK = {
    id: 'sc_4242_1765000000',
    sc_track_id: '4242',
    url: 'https://soundcloud.com/deadmau5/strobe',
    title: 'Strobe',
    artist: 'deadmau5',
    playlist_title: '',
    status: 'Completed',
    progress: 100,
    error: null,
    start_time: 1765000000.5,
    stage_history: [{ stage: 'Starting', ts: 1765000000.5 }],
    local_track_id: '5099',
    bpm: 128,
    key: 'Am',
    file_path: 'C:/Music/SoundCloud/deadmau5/Strobe.aiff',
};
const IMPORT_TASK = {
    id: '0f3a9c51d2e4',
    file_path: 'C:/in/strobe.aiff',
    title: 'strobe.aiff',
    source: 'drag-drop',
    status: 'Queued',
    progress: 0,
    error: null,
    start_time: 1765000000.5,
    stage_history: [{ stage: 'Queued', ts: 1765000000.5 }],
    bpm: null,
    key: null,
    local_track_id: null,
};

test('import manager task cards', () => {
    const { calls, handlers } = recorder();
    const local = downloadTaskMenuItems({ ...IMPORT_TASK, _src: 'import' }, handlers);
    assert.deepEqual(ids(local), ['copy-title', 'copy-path', 'reveal']);
    const sc = downloadTaskMenuItems({ ...SC_TASK, _src: 'soundcloud' }, handlers);
    assert.deepEqual(ids(sc), ['copy-title', 'copy-path', 'reveal', 'open-url']);
    const failed = downloadTaskMenuItems(
        {
            ...SC_TASK,
            _src: 'soundcloud',
            status: 'Failed',
            error: 'HTTP 404',
            file_path: null,
            local_track_id: null,
        },
        handlers
    );
    assert.deepEqual(ids(failed), ['copy-title', 'open-url', 'copy-error']);
    const converted = downloadTaskMenuItems(
        { ...IMPORT_TASK, _src: 'import', converted_path: 'C:/in/strobe.mp3' },
        handlers
    );
    byId(local, 'copy-title').onSelect();
    byId(sc, 'copy-title').onSelect();
    byId(failed, 'open-url').onSelect();
    byId(converted, 'reveal').onSelect();
    assert.deepEqual(calls, [
        ['copy', 'strobe.aiff'],
        ['copy', 'deadmau5 - Strobe'],
        ['openUrl', 'https://soundcloud.com/deadmau5/strobe'],
        ['reveal', 'C:/in/strobe.mp3'],
    ]);
    // Nothing to offer → empty, so the list's own menu takes the click.
    assert.deepEqual(downloadTaskMenuItems({ _src: 'import' }, handlers), []);
    assert.equal(downloadViewMenuItems({ live: true }, handlers)[1].label, 'Liste pausieren');
    assert.equal(downloadViewMenuItems({ live: false }, handlers)[1].label, 'Live-Aktualisierung');
});

test('soundcloud tasks and page', () => {
    const { calls, handlers } = recorder();
    const items = scTaskMenuItems(SC_TASK, handlers);
    assert.deepEqual(ids(items), ['copy-url', 'open-url', 'reuse-url']);
    byId(items, 'reuse-url').onSelect();
    assert.deepEqual(calls, [['reuse', SC_TASK.url]]);
    // Link unknown to the backend → no items, so the page menu takes the click.
    assert.deepEqual(scTaskMenuItems({ ...SC_TASK, url: '' }, handlers), []);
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
    // Live library: the tick merges, nothing is removed; a merged duplicate has no tick.
    const live = duplicateTrackMenuItems(
        { path: 'C:/a.mp3' },
        { isMaster: false, willRemove: true, live: true },
        handlers
    );
    assert.equal(byId(live, 'remove-on-merge').label, 'Merge into the kept track');
    const merged = duplicateTrackMenuItems(
        { path: 'C:/a.mp3' },
        { isMaster: false, willRemove: false, live: true, merged: true },
        handlers
    );
    assert.deepEqual(ids(merged), ['keep', '|', 'reveal', 'copy-path']);
    assert.equal(byId(merged, 'keep').disabled, true);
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

test('xml import menu follows the page state', () => {
    const { handlers } = recorder();
    assert.deepEqual(ids(xmlImportMenuItems({}, handlers)), ['choose']);
    assert.deepEqual(ids(xmlImportMenuItems({ hasFile: true }, handlers)), ['choose', 'scan']);
    const scanning = xmlImportMenuItems({ hasFile: true, scanning: true }, handlers);
    assert.equal(byId(scanning, 'scan').disabled, true);
    assert.deepEqual(ids(xmlImportMenuItems({ hasFile: true, hasResult: true }, handlers)), [
        'reset',
    ]);
    assert.deepEqual(ids(xmlImportMenuItems({ error: 'bad xml' }, handlers)), [
        'choose',
        '|',
        'copy-error',
    ]);
});

test('xml cleaner menu: page, report and one finding', () => {
    const { calls, handlers } = recorder();
    assert.deepEqual(ids(xmlCleanMenuItems({}, handlers)), ['choose']);
    assert.deepEqual(ids(xmlCleanMenuItems({ copyPath: 'C:/x-clean.xml' }, handlers)), [
        'copy-path',
        'choose',
    ]);
    const row = { path: 'C:/a.mp3', picked: true, fixable: true };
    const items = xmlCleanMenuItems({ hasReport: true, error: 'no room', row }, handlers);
    assert.deepEqual(ids(items), [
        'toggle-row',
        'copy-row-path',
        '|',
        'write',
        'choose',
        '|',
        'copy-error',
    ]);
    assert.equal(byId(items, 'toggle-row').label, 'Leave this as it is');
    byId(items, 'copy-row-path').onSelect();
    byId(items, 'choose').onSelect();
    assert.deepEqual(calls, [['copy', 'C:/a.mp3'], ['reset']]);
    const busy = xmlCleanMenuItems({ busy: true, hasReport: true, row }, handlers);
    assert.ok(['toggle-row', 'write', 'choose'].every((id) => byId(busy, id).disabled));
    const info = xmlCleanMenuItems({ hasReport: true, row: { path: '' } }, handlers);
    assert.deepEqual(ids(info), ['write', 'choose']);
});
