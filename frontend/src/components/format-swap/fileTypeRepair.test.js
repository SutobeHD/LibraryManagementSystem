// node:test: `node --test frontend/src/components/format-swap/fileTypeRepair.test.js`
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    COUNTS,
    afterPoll,
    cardContent,
    introText,
    isCardVisible,
    progressText,
    repairButtons,
    repairConfirm,
    resultLine,
    undoConfirm,
} from './fileTypeRepair.js';

const JOB = {
    kind: 'repair',
    batch_id: 'b2',
    total: 2868,
    changed: 2868,
    skipped: 0,
    failed: 0,
    finished: true,
    aborted: false,
    error: null,
    names: ['A', 'B', 'C', 'D', 'E'],
    problems: [],
};

test('the card shows only with something to repair, to undo or running', () => {
    const none = { available: true, to_repair: 0, last_batch: null };
    assert.equal(isCardVisible(null, null), false);
    assert.equal(isCardVisible({ available: false }, null), false);
    assert.equal(isCardVisible(none, null), false);
    assert.equal(isCardVisible(none, JOB), false);
    assert.equal(isCardVisible({ ...none, last_batch: { can_undo: false } }, null), false);
    assert.equal(isCardVisible({ ...none, last_batch: { can_undo: true } }, null), true);
    assert.equal(isCardVisible({ ...none, to_repair: 1 }, null), true);
    assert.equal(isCardVisible(none, { ...JOB, finished: false }), true);
});

test('the intro names the number, also for one track and for none', () => {
    assert.equal(
        introText(2868),
        '2,868 AIFF tracks are stored with an old type code. Rekordbox uses 12 for AIFF, earlier versions of this app wrote 6.'
    );
    assert.match(introText(1), /^1 AIFF track is stored/);
    assert.equal(introText(0), 'No AIFF track has the old type code.');
});

test('the intro names tracks with another wrong code and claims nothing about them', () => {
    assert.equal(
        introText(0, 2),
        'No AIFF track has the old type code. 2 tracks have another type code that does not match their file. This repair leaves them as is.'
    );
    assert.match(introText(5, 1), /1 track has another type code .* leaves it as is\.$/);
    assert.doesNotMatch(introText(0, 2), /All AIFF/);
});

test('a finished job is kept from the poll, also when the reload after it fails', () => {
    const running = { ...JOB, finished: false };
    assert.deepEqual(afterPoll({ job: running }), { job: running, reload: false });
    assert.deepEqual(afterPoll({ job: JOB }), { job: JOB, reload: true });
    assert.deepEqual(afterPoll({ job: null }), { job: null, reload: true });
});

test('counts that could not be reloaded after a run are not offered as current', () => {
    const old = { available: true, to_repair: 5, last_batch: null };
    const job = { ...JOB, total: 5, changed: 5 };
    const failed = cardContent(old, job, COUNTS.FAILED, 3);
    assert.equal(isCardVisible(old, job, COUNTS.FAILED), true);
    assert.deepEqual(failed, {
        text: 'The AIFF tracks could not be counted again.',
        repair: [],
        undo: { id: 'b2', count: 5 },
        retry: true,
    });
    const loading = cardContent(old, job, COUNTS.LOADING, 3);
    assert.deepEqual(
        [loading.text, loading.repair, loading.undo, loading.retry],
        ['Counting the AIFF tracks again.', [], { id: 'b2', count: 5 }, false]
    );
});

test('old counts offer no undo that the finished run does not back', () => {
    const old = {
        available: true,
        to_repair: 0,
        last_batch: { id: 'b1', count: 5, can_undo: true },
    };
    const undoOf = (job) => cardContent(old, job, COUNTS.FAILED, 3).undo;
    assert.equal(undoOf({ ...JOB, kind: 'undo', batch_id: 'b1' }), null);
    assert.equal(undoOf({ ...JOB, changed: 0 }), null);
    assert.equal(undoOf(null), null);
    // A first count that fails still means no card.
    assert.equal(isCardVisible(null, null, COUNTS.FAILED), false);
});

test('current counts decide about repair and undo, a running job hides the text', () => {
    const scan = {
        available: true,
        to_repair: 5,
        last_batch: { id: 'b3', count: 2, can_undo: true },
    };
    const got = cardContent(scan, JOB, COUNTS.CURRENT, 3);
    assert.match(got.text, /^5 AIFF tracks/);
    assert.equal(got.repair.length, 2);
    assert.equal(got.undo.id, 'b3');
    assert.equal(got.retry, false);
    const running = cardContent(scan, { ...JOB, finished: false }, COUNTS.FAILED, 3);
    assert.deepEqual([running.text, running.retry, running.undo], [null, false, null]);
});

test('a trial button only when it is less than all', () => {
    assert.deepEqual(
        repairButtons(2868, 3).map((b) => [b.label, b.limit, b.count]),
        [
            ['Repair 3 as a trial', 3, 3],
            ['Repair all 2,868', null, 2868],
        ]
    );
    assert.deepEqual(
        repairButtons(3, 3).map((b) => b.label),
        ['Repair all 3']
    );
    assert.deepEqual(
        repairButtons(1, 3).map((b) => b.label),
        ['Repair 1 track']
    );
    assert.deepEqual(repairButtons(0, 3), []);
});

test('both questions name the count, the backup and the closed Rekordbox', () => {
    for (const q of [repairConfirm(2868), undoConfirm(2868)]) {
        assert.match(q.title, /2,868 tracks/);
        assert.match(q.message, /A backup of the Rekordbox database is made first/);
        assert.match(q.message, /Rekordbox must be closed/);
        assert.match(q.message, /takes about 12 minutes/);
        assert.doesNotMatch(q.title + q.message, /!/);
    }
    assert.doesNotMatch(repairConfirm(3).message, /minute/);
});

test('progress counts every handled row', () => {
    const job = { ...JOB, finished: false, changed: 100, skipped: 5, failed: 1 };
    assert.equal(progressText(job), 'Repairing 106 of 2,868');
    assert.equal(progressText({ ...job, kind: 'undo' }), 'Undoing 106 of 2,868');
});

test('a clean run is one short line, a trial names its tracks', () => {
    assert.deepEqual(resultLine(JOB), { ok: true, text: 'Repaired 2,868 tracks.' });
    assert.equal(
        resultLine({ ...JOB, changed: 3, names: ['A', 'B', 'C'] }).text,
        'Repaired 3 tracks: A, B, C.'
    );
    assert.equal(resultLine({ ...JOB, kind: 'undo' }).text, 'Set back 2,868 tracks.');
});

test('skipped and failed rows are counted and the first ones named', () => {
    const problems = ['1', '2', '3', '4'].map((id) => ({ id, name: `T${id}`, reason: 'gone' }));
    const got = resultLine({ ...JOB, changed: 10, skipped: 3, failed: 2, problems });
    assert.equal(got.ok, false);
    assert.equal(
        got.text,
        'Repaired 10 tracks. 3 skipped. 2 failed. T1 (gone); T2 (gone); T3 (gone) and 2 more.'
    );
});

test('a stopped run and a server error are said', () => {
    const stopped = resultLine({ ...JOB, changed: 10, aborted: true });
    assert.equal(stopped.ok, false);
    assert.match(stopped.text, /Rekordbox was opened/);
    const broken = resultLine({ ...JOB, error: 'The undo list could not be updated.' });
    assert.equal(broken.ok, false);
    assert.match(broken.text, /The undo list could not be updated\.$/);
});
