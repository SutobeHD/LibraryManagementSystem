import test from 'node:test';
import assert from 'node:assert/strict';
import { analysisOutcome } from './analysisOutcome.js';

test('row and toast show the key as the library stores it', () => {
    const data = { status: 'ok', bpm: 140, key: 'D#m', camelot: '2A', library_key: '2A' };
    assert.deepEqual(analysisOutcome(data), {
        skipped: false,
        updates: { BPM: 140, Key: '2A' },
        text: 'Analyse fertig: 140 BPM, 2A',
    });
    // A library in classic notation keeps it.
    assert.equal(analysisOutcome({ ...data, library_key: 'Ebm' }).updates.Key, 'Ebm');
});

test('a skipped track is not reported as analysed', () => {
    const out = analysisOutcome({ status: 'skipped', reason: 'already_analyzed', bpm: 140 });
    assert.equal(out.skipped, true);
    assert.deepEqual(out.updates, { BPM: 140 });
    assert.equal(
        out.text,
        'Übersprungen: Track ist bereits analysiert (140 BPM). Nichts geändert.'
    );
});

test('missing values never blank the row', () => {
    const out = analysisOutcome({ status: 'ok', bpm: 0, library_key: '' });
    assert.deepEqual(out.updates, {});
    assert.equal(out.text, 'Analyse fertig: ? BPM, ?');
    assert.deepEqual(analysisOutcome(undefined).updates, {});
});
