// node --test frontend/src/utils/scDownloadTask.test.js

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
    isLoadingTask,
    playlistDownloadText,
    startedTaskId,
    urlAfterStart,
} from './scDownloadTask.js';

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

test('a playlist download tells its counts', () => {
    assert.equal(playlistDownloadText({ queued: 3 }), '3 Downloads gestartet.');
    assert.equal(playlistDownloadText(undefined), '0 Downloads gestartet.');
    const all = {
        queued: 9,
        already_downloaded: 5,
        already_running: 2,
        skipped: 1,
        force_reset: 4,
    };
    assert.equal(
        playlistDownloadText(all),
        '4 Downloads gestartet (1 übersprungen) · 3 bereits vorhanden · 2 laufen bereits · Registry-Reset: 4.'
    );
});

test('a playlist download says that only the first likes were taken', () => {
    assert.equal(
        playlistDownloadText({ queued: 500, already_downloaded: 20, likes_cut_at: 500 }),
        '480 Downloads gestartet · 20 bereits vorhanden. Nur die ersten 500 Likes, auf SoundCloud gibt es mehr.'
    );
});

test('the SoundCloud view shows that text', () => {
    const view = readFileSync(
        new URL('../components/SoundCloudSyncView.jsx', import.meta.url),
        'utf8'
    );
    assert.match(view, /toast\.success\(playlistDownloadText\(res\.data\)\)/);
});
