import test from 'node:test';
import assert from 'node:assert/strict';
import { libraryOutcome, renderErrorText } from './renderOutcome.js';

test('a written row is announced', () => {
    assert.deepEqual(libraryOutcome({ track_id: '42', library_note: null }), {
        ok: true,
        text: 'New track added to library.',
        rowText: 'New track added to library.',
    });
});

test('no row: file saved plus the reason, never "added"', () => {
    const note = 'Not added to the library: Rekordbox was started during the export.';
    assert.deepEqual(libraryOutcome({ track_id: null, library_note: note }), {
        ok: false,
        text: `File saved. ${note}`,
        rowText: note,
    });
    assert.equal(libraryOutcome({ track_id: null }).ok, false);
    assert.equal(libraryOutcome({ track_id: null }).rowText, 'Not added to the library.');
    assert.equal(libraryOutcome(undefined).ok, false);
});

test('an incomplete row is not reported as a plain success', () => {
    const out = libraryOutcome({ track_id: '42', library_note: 'Details are incomplete.' });
    assert.deepEqual(out, {
        ok: false,
        text: 'File saved. Details are incomplete.',
        rowText: 'Details are incomplete.',
    });
});

test('the 409 text of the backend wins over the axios message', () => {
    const detail = 'Rekordbox is running. Close it before exporting edits.';
    const err = { message: 'Request failed with status code 409', response: { data: { detail } } };
    assert.equal(renderErrorText(err), detail);
});

test('a detail that is no text (422) falls back to the message', () => {
    const err = { message: 'status code 422', response: { data: { detail: [{ msg: 'x' }] } } };
    assert.equal(renderErrorText(err), 'status code 422');
    assert.equal(renderErrorText(new Error('boom')), 'boom');
});
