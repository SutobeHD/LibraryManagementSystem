// node --test frontend/src/utils/scDownloadTask.test.js

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { isLoadingTask, startedTaskId, urlAfterStart } from './scDownloadTask.js';

test('the task id is read from the body the route sends', () => {
    // The end of soundcloud_download in app/main.py; axios puts the body into `data`.
    const body = { status: 'ok', data: { task_id: 'sc_1_1765000000' } };
    assert.equal(startedTaskId({ status: 200, data: body }), 'sc_1_1765000000');
    assert.equal(startedTaskId({ status: 200, data: { status: 'ok' } }), null);
    assert.equal(startedTaskId(undefined), null);
});

test('a task locks the button until its file is loaded', () => {
    for (const status of ['Queued', 'Resolving', 'Downloading']) {
        assert.equal(isLoadingTask({ status }), true, status);
    }
    for (const status of ['Processing', 'Converting', 'Waiting', 'Analyzing', 'Completed']) {
        assert.equal(isLoadingTask({ status }), false, status);
    }
    for (const status of ['Failed', 'Error', 'Skipped', 'Linked']) {
        assert.equal(isLoadingTask({ status }), false, status);
    }
    assert.equal(isLoadingTask(undefined), false);
});

test('a started download clears only the URL it was started with', () => {
    const first = 'https://soundcloud.com/artist/first';
    const next = 'https://soundcloud.com/artist/next';
    assert.equal(urlAfterStart(first, first), '');
    assert.equal(urlAfterStart(next, first), next);
    assert.equal(urlAfterStart('', first), '');
});
