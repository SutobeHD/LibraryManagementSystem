// Which drops the playlist tree accepts, and when an answer counts as done.
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    canDrop,
    dropPosition,
    findParentId,
    isInSubtree,
    requireSuccess,
} from './playlistTree.js';

const node = (ID, Type, Children = []) => ({ ID, Type, Children });
// ZA > ZB > (ZC, P2); F; P1; S (smart)
const tree = [
    node('ZA', '0', [node('ZB', '0', [node('ZC', '0'), node('P2', '1')])]),
    node('F', '0'),
    node('P1', '1'),
    node('S', '4'),
];

test('a folder cannot go into itself or anything below it', () => {
    for (const position of ['inside', 'before', 'after']) {
        assert.equal(canDrop(tree, 'ZA', 'ZA', position), false);
        assert.equal(canDrop(tree, 'ZA', 'ZB', position), false);
        assert.equal(canDrop(tree, 'ZA', 'ZC', position), false);
    }
    assert.equal(canDrop(tree, 'ZA', 'P2', 'after'), false);
});

test('the usual moves stay possible', () => {
    assert.equal(canDrop(tree, 'ZA', 'F', 'inside'), true);
    assert.equal(canDrop(tree, 'ZA', 'P1', 'before'), true);
    assert.equal(canDrop(tree, 'ZC', 'ZA', 'inside'), true); // up into its grandparent
    assert.equal(canDrop(tree, 'ZB', 'ZA', 'after'), true);
    assert.equal(canDrop(tree, 'P2', 'ROOT', 'inside'), true);
    assert.equal(canDrop(tree, 'P1', 'P2', 'after'), true);
});

test('nothing goes inside a playlist or a smart list, the middle means after', () => {
    assert.equal(canDrop(tree, 'F', 'P1', 'inside'), false);
    assert.equal(canDrop(tree, 'P1', 'S', 'inside'), false);
    assert.equal(dropPosition(node('P1', '1'), 'inside'), 'after');
    assert.equal(dropPosition(node('S', '4'), 'inside'), 'after');
    assert.equal(dropPosition(node('F', '0'), 'inside'), 'inside');
    assert.equal(dropPosition(node('P1', '1'), 'before'), 'before');
});

test('a target that left the tree, or no source, is refused', () => {
    assert.equal(canDrop(tree, 'P1', 'gone', 'after'), false);
    assert.equal(canDrop(tree, undefined, 'F', 'inside'), false);
    assert.equal(canDrop([], 'P1', 'F', 'inside'), false);
});

test('parent and subtree lookups', () => {
    assert.equal(findParentId(tree, 'P2'), 'ZB');
    assert.equal(findParentId(tree, 'ZB'), 'ZA');
    assert.equal(findParentId(tree, 'P1'), 'ROOT');
    assert.equal(isInSubtree(tree, 'ZA', 'P2'), true);
    assert.equal(isInSubtree(tree, 'F', 'P2'), false);
});

test('a 200 answer with status error is a failure', () => {
    assert.throws(() => requireSuccess({ data: { status: 'error' } }));
    const ok = { data: { status: 'success' } };
    assert.equal(requireSuccess(ok), ok);
});
