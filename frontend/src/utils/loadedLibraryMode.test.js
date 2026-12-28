import test from 'node:test';
import assert from 'node:assert/strict';
import { canEditBpmKey, setLibraryMode } from './loadedLibraryMode.js';

test('BPM and Key can be edited in every library but a live one', () => {
    assert.equal(canEditBpmKey(), true);
    setLibraryMode('live');
    assert.equal(canEditBpmKey(), false);
    setLibraryMode('xml');
    assert.equal(canEditBpmKey(), true);
    setLibraryMode('live');
    setLibraryMode(undefined);
    assert.equal(canEditBpmKey(), true);
});
