/**
 * Run from the project root:
 *   node --test frontend/src/components/daw/clipboardGuards.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { canDuplicate, canPaste } from './clipboardGuards.js';

const regions = [{ id: 'a' }, { id: 'b' }];

test('paste needs something in the clipboard', () => {
    assert.equal(canPaste([]), false);
    assert.equal(canPaste([{ id: 'a' }]), true);
});

test('duplicate needs a selected region that still exists', () => {
    assert.equal(canDuplicate(regions, new Set()), false);
    assert.equal(canDuplicate(regions, new Set(['deleted'])), false);
    assert.equal(canDuplicate([], new Set(['a'])), false);
    assert.equal(canDuplicate(regions, new Set(['b'])), true);
});
