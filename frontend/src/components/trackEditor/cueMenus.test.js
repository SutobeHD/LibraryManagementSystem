import assert from 'node:assert/strict';
import test from 'node:test';

import { buildMarkers } from './cueMarkers.js';
import { cueMenuItems } from './cueMenus.js';

const cue = (id, slot, in_ms, over) => ({ id, slot, in_ms, out_ms: null, name: '', ...over });
const MARKERS = buildMarkers([
    cue('hot', 0, 1000),
    cue('hotLoop', 1, 2000, { out_ms: 3000, active_loop: true }),
    cue('memory', -1, 4000),
    cue('memoryLoop', -1, 5000, { out_ms: 6000 }),
    cue('locked', 2, 7000, { readonly: true }),
]);

function menuOf(id, editable = true) {
    const calls = [];
    const log =
        (name) =>
        (...args) =>
            calls.push([name, ...args]);
    const actions = Object.fromEntries(
        ['jump', 'rename', 'toSlot', 'setActive', 'remove'].map((name) => [name, log(name)])
    );
    const marker = MARKERS.find((m) => m.id === id);
    const items = cueMenuItems(marker, { markers: MARKERS, editable, actions });
    const find = (item) =>
        items.concat(items.flatMap((i) => i.children || [])).find((i) => i.id === item);
    return { items, ids: items.map((i) => i.id ?? '-'), find, calls };
}

test('cue menu: entries by kind of cue', () => {
    const edit = ['jump', 'rename', 'to-pad'];
    assert.deepEqual(menuOf('hot').ids, [...edit, 'to-memory', '-', 'remove']);
    assert.deepEqual(menuOf('hotLoop').ids, [...edit, 'to-memory', 'active-loop', '-', 'remove']);
    assert.deepEqual(menuOf('memory').ids, [...edit, '-', 'remove']);
    assert.deepEqual(menuOf('memoryLoop').ids, [...edit, 'active-loop', '-', 'remove']);
    assert.deepEqual(menuOf('locked').ids, ['jump']);
    assert.deepEqual(menuOf('hot', false).ids, ['jump']);
    assert.equal(menuOf('hot').find('remove').label, 'Clear');
    assert.equal(menuOf('memory').find('remove').label, 'Delete');
});

test('cue menu: pads tell a swap, the own and a read-only one are off', () => {
    const pads = menuOf('hot').find('to-pad').children;
    assert.deepEqual(
        pads.map((p) => [p.label, p.hint, p.disabled]),
        [
            ['A', undefined, true],
            ['B', 'swap', false],
            ['C', 'swap', true],
            ...['D', 'E', 'F', 'G', 'H'].map((l) => [l, undefined, false]),
        ]
    );
    assert.ok(!menuOf('memory').find('to-pad').children[0].disabled);
});

test('cue menu: what the entries do', () => {
    const { find, calls } = menuOf('hotLoop');
    assert.equal(find('active-loop').checked, true);
    assert.equal(menuOf('memoryLoop').find('active-loop').checked, false);
    ['jump', 'rename', 'pad-D', 'to-memory', 'active-loop', 'remove'].forEach((id) =>
        find(id).onSelect()
    );
    assert.deepEqual(calls, [
        ['jump', MARKERS[1]],
        ['rename', 'hotLoop'],
        ['toSlot', 'hotLoop', 3],
        ['toSlot', 'hotLoop', -1],
        ['setActive', 'hotLoop', false],
        ['remove', 'hotLoop'],
    ]);
});
