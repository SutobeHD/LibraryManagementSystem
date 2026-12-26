/**
 * node --test frontend/src/components/import/importTasks.test.js
 *
 * The import view's rows against GET /api/import/tasks: when polling may stop and what a
 * finished row shows (converted file, backup, note, error).
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { rowFromTask, runningTaskIds } from './importTasks.js';

const row = { id: 'r1', taskId: 't1', status: 'uploading', progress: 30, error: null };

test('polling goes on while a task runs or is not listed yet', () => {
    const tasks = {
        a: { status: 'Converting' },
        b: { status: 'Completed' },
        c: { status: 'Failed' },
        d: { status: 'Skipped' },
        e: { status: 'ANLZ' },
    };
    assert.deepEqual(
        [...runningTaskIds(['a', 'b', 'c', 'd', 'e', 'new'], tasks)],
        ['a', 'e', 'new']
    );
    assert.equal(runningTaskIds(new Set(['b', 'c', 'd']), tasks).size, 0);
});

test('a running task moves the bar and names its stage', () => {
    const out = rowFromTask(row, { status: 'Converting', progress: 20 });
    assert.equal(out.status, 'uploading');
    assert.equal(out.stage, 'Converting');
    assert.equal(out.progress, 20);
});

test('a converted row shows the new file, its backup and the note', () => {
    const out = rowFromTask(row, {
        status: 'Completed',
        progress: 100,
        converted_path: 'C:/m/a.mp3',
        backup_path: 'C:/b/2026-12-19/a.aiff',
        note: 'Original not backed up',
        local_track_id: '42',
        bpm: 128.5,
    });
    assert.equal(out.status, 'success');
    assert.equal(out.convertedPath, 'C:/m/a.mp3');
    assert.equal(out.backupPath, 'C:/b/2026-12-19/a.aiff');
    assert.equal(out.note, 'Original not backed up');
    assert.equal(out.trackId, '42');
    assert.equal(out.bpm, 128.5);
});

test('failed keeps the reason, skipped counts as done', () => {
    const failed = rowFromTask(row, { status: 'Failed', progress: 100, error: 'no encoder' });
    assert.equal(failed.status, 'error');
    assert.equal(failed.error, 'no encoder');
    assert.equal(rowFromTask(row, { status: 'Failed' }).error, 'Import failed');
    const skipped = rowFromTask(row, { status: 'Skipped', error: 'Already in library' });
    assert.equal(skipped.status, 'success');
    assert.equal(skipped.error, null);
});

test('a task the tracker does not list yet leaves the row alone', () => {
    assert.equal(rowFromTask(row, undefined), row);
});

test('the view decides about polling outside the state updater', () => {
    const view = readFileSync(new URL('../ImportView.jsx', import.meta.url), 'utf8');
    const loop = view.slice(
        view.indexOf('const pollImportTasks'),
        view.indexOf('const startImport')
    );
    const asked = loop.indexOf('runningTaskIds(tracked, tasks)');
    assert.ok(asked > 0, 'pollImportTasks asks runningTaskIds');
    assert.ok(asked < loop.indexOf('setFiles('), 'and does so before it updates the rows');
});
