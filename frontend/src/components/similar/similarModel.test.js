import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
    NO_FILE_DETAIL,
    NO_LIBRARY_VECTORS_DETAIL,
    NO_MATCH_NOTE,
    NO_OTHER_NOTE,
    NO_TRACK_VECTOR_DETAIL,
    SHUTTING_DOWN_DETAIL,
    etaText,
    formatBpm,
    hasNoLocalFile,
    matchPercent,
    needsReload,
    normalPlaylists,
    noteText,
    reasonsText,
    requestErrorText,
    scanView,
    seedFailure,
    trackCount,
    viewState,
    wasAdded,
} from './similarModel.js';
import {
    closeSimilarTracks,
    getSimilarSeed,
    openSimilarTracks,
    subscribeSimilarSeed,
} from './similarStore.js';

const httpError = (status, detail) => ({ response: { status, data: { detail } } });

test('match and BPM are formatted for the list', () => {
    assert.equal(matchPercent(0.874), 87);
    assert.equal(matchPercent(1.02), 100);
    assert.equal(matchPercent(-0.1), 0);
    assert.equal(matchPercent(null), 0);
    assert.equal(formatBpm(128), '128.00');
    assert.equal(formatBpm(null), '-');
    assert.equal(formatBpm(0), '-');
});

test('reasons are listed as the API says them', () => {
    assert.equal(
        reasonsText([
            { feature: 'timbre', text: 'very similar sound (instruments and voices)' },
            { feature: 'tempo', text: 'close tempo (126 and 128 BPM)' },
            { feature: 'key', text: 'same key (8A)' },
        ]),
        'Very similar sound (instruments and voices) · Close tempo (126 and 128 BPM) · Same key (8A)'
    );
    assert.equal(reasonsText(undefined), '');
});

test('notes: no doubled "nothing found", correct singular, the rest unchanged', () => {
    assert.equal(
        noteText(
            'No similar track found: 12 differ too much in tempo, 11 have another key, ' +
                '1 are by the same artist, 1 have too little in common. ' +
                'Not filtered by length and key: unknown for this track. ' +
                'Only 13 tracks have sound data, so the comparison is rough.'
        ),
        'None of the tracks with sound data fits: 12 differ too much in tempo, ' +
            '11 have another key, 1 is by the same artist, 1 has too little in common. ' +
            'Not filtered by length and key: unknown for this track. ' +
            'Only 13 tracks have sound data, so the comparison is rough.'
    );
    assert.equal(
        noteText(
            'No similar track found: no other track has sound data. ' +
                'Only 1 tracks have sound data, so the comparison is rough.'
        ),
        'No other track has sound data. Only 1 track has sound data, so the comparison is rough.'
    );
    assert.equal(noteText('Something new.'), 'Something new.');
    assert.equal(noteText(null), '');
    assert.equal(trackCount(1), '1 track');
    assert.equal(trackCount(0), '0 tracks');
});

test('the panel tells its states apart', () => {
    const kind = (state) => viewState(state).kind;
    assert.equal(kind({ data: null, error: null }), 'loading');
    assert.equal(kind({ data: { results: [] } }), 'empty');
    assert.equal(kind({ data: { results: [{}] } }), 'results');
    assert.equal(kind({ error: httpError(422, `${NO_FILE_DETAIL}, so …`) }), 'no-file');
    assert.equal(
        kind({ error: httpError(422, `${NO_LIBRARY_VECTORS_DETAIL}. Start …`) }),
        'no-library-vectors'
    );
    assert.equal(
        kind({ error: httpError(422, `${NO_TRACK_VECTOR_DETAIL}. Analyse …`) }),
        'no-track-vector'
    );
    assert.deepEqual(viewState({ error: httpError(404, 'Track not found in the library.') }), {
        kind: 'error',
        text: 'The track is no longer in the library.',
    });
});

test('failed requests read as a sentence', () => {
    assert.match(requestErrorText({ code: 'ECONNABORTED' }, 'x'), /did not answer in time/);
    assert.match(requestErrorText({ message: 'Network Error' }, 'x'), /cannot be reached/);
    assert.match(requestErrorText(httpError(401), 'x'), /session/);
    assert.equal(requestErrorText(httpError(500, 'boom'), 'No scan.'), 'No scan. (boom)');
    // FastAPI's validation errors are a list, not a sentence.
    assert.equal(requestErrorText(httpError(422, [{ loc: [] }]), 'No scan.'), 'No scan.');
    assert.equal(
        requestErrorText(
            httpError(409, 'Rekordbox is running. Close it before changing playlists.'),
            'Not added.'
        ),
        'Not added. Rekordbox is running. Close it before changing playlists.'
    );
});

test('a scan refused while the app shuts down has its own sentence', () => {
    const own = 'No scan. The app is shutting down. Start it again first.';
    assert.equal(requestErrorText(httpError(503, SHUTTING_DOWN_DETAIL), 'No scan.'), own);
    assert.equal(requestErrorText(httpError(503), 'No scan.'), own);
    // Another reason for a 503 is not called a shutdown.
    assert.equal(requestErrorText(httpError(503, 'Busy.'), 'No scan.'), 'No scan. Busy.');
});

test('time left', () => {
    assert.equal(etaText(null), '');
    assert.equal(etaText(20), 'less than 1 min left');
    assert.equal(etaText(90), 'about 2 min left');
    assert.equal(etaText(6600), 'about 1 h 50 min left');
    assert.equal(etaText(7200), 'about 2 h left');
});

test('scan progress and its end', () => {
    assert.equal(scanView(undefined), null);
    assert.equal(scanView({ state: 'idle' }), null);
    assert.deepEqual(
        scanView({ state: 'running', done: 999, total: 1000, stored: 990, failed: 9, eta_s: 90 }),
        { percent: 99, text: '999 of 1000 tracks, 9 without a result · about 2 min left' }
    );
    assert.equal(scanView({ state: 'preparing', done: 0, total: 0 }).percent, 0);
    assert.equal(
        scanView({ state: 'finished', done: 1, total: 1, stored: 1, failed: 0 }).text,
        'Scan finished: 1 track added.'
    );
    assert.equal(
        scanView({ state: 'cancelled', done: 3, total: 9, stored: 3 }).text,
        'Scan stopped: 3 tracks added.'
    );
    const failed = scanView({ state: 'failed', error: 'The scan process keeps crashing.' });
    assert.equal(failed.isError, true);
    assert.equal(failed.text, 'The scan process keeps crashing.');
    assert.equal(scanView({ state: 'failed', error: null }).text, 'The scan failed.');
});

// The backend only counts a track without its file; without this the panel offers the same
// scan again and never says why.
test('a scan of a track whose file is gone says so', () => {
    const status = {
        state: 'finished',
        job_id: 'j1',
        total: 0,
        done: 0,
        stored: 0,
        failed: 0,
        missing: 1,
        failures: [],
    };
    assert.equal(scanView(status).text, 'Scan finished: 0 tracks added, 1 file not found.');
    assert.match(scanView({ ...status, missing: 20 }).text, /, 20 files not found\.$/);
    const asked = { jobId: 'j1', trackIds: ['5'] };
    assert.equal(seedFailure(status, 5, asked), 'the file is gone');
    assert.equal(seedFailure({ ...status, missing: 0 }, '5', asked), '');
    assert.equal(seedFailure(status, '6', asked), '');
    assert.equal(seedFailure({ ...status, job_id: 'j2' }, '5', asked), '');
    assert.equal(seedFailure(status, '5', { jobId: 'j1', trackIds: undefined }), '');
    assert.equal(seedFailure(status, '5', null), '');
});

test('a row that names no local file needs no request', () => {
    assert.equal(hasNoLocalFile({ path: '' }), true);
    assert.equal(hasNoLocalFile({ path: 'soundcloud:tracks:1' }), true);
    assert.equal(hasNoLocalFile({ path: 'C:/Music/a.mp3' }), false);
    assert.equal(hasNoLocalFile({ id: '1' }), false);
    assert.equal(hasNoLocalFile(null), false);
    assert.deepEqual(viewState({ noFile: true, data: null, error: null }), { kind: 'no-file' });
});

test('why the seed track got no sound data', () => {
    const status = { failures: [{ track_id: '5', title: 'X', reason: 'the file is gone' }] };
    assert.equal(seedFailure(status, 5), 'the file is gone');
    assert.equal(seedFailure(status, '6'), '');
    assert.equal(seedFailure(null, '6'), '');
});

test('the list asks again when the scan has something new, and only then', () => {
    const base = { queriedAt: 10_000, storedAtQuery: 0 };
    const running = (stored) => ({ state: 'running', stored });
    const ended = (at) => ({ state: 'finished', stored: 3, finished_at: at });
    assert.equal(needsReload({ ...base, status: ended(11), kind: 'results' }), true);
    assert.equal(needsReload({ ...base, status: ended(9), kind: 'results' }), false);
    assert.equal(needsReload({ ...base, status: ended(11), kind: 'loading' }), false);
    assert.equal(needsReload({ ...base, status: running(24), kind: 'no-track-vector' }), false);
    assert.equal(needsReload({ ...base, status: running(25), kind: 'no-track-vector' }), true);
    assert.equal(needsReload({ ...base, status: running(25), kind: 'results' }), false);
    assert.equal(needsReload({ ...base, status: { state: 'idle' }, kind: 'empty' }), false);
    assert.equal(needsReload({ ...base, status: undefined, kind: 'empty' }), false);
});

test('playlists: folders are opened, folders and smart lists left out', () => {
    const tree = [
        {
            ID: '1',
            Type: '0',
            Children: [
                { ID: '2', Type: '1' },
                { ID: '3', Type: '4' },
            ],
        },
        { ID: '4', Type: 1 },
    ];
    assert.deepEqual(
        normalPlaylists(tree).map((p) => p.ID),
        ['2', '4']
    );
    assert.deepEqual(normalPlaylists(undefined), []);
});

test('an add that answers 200 with an error did not work', () => {
    assert.equal(wasAdded({ data: { status: 'success' } }), true);
    assert.equal(wasAdded({ data: { status: 'error' } }), false);
});

test('the store opens, replaces and closes the panel', () => {
    const seen = [];
    const stop = subscribeSimilarSeed(() => seen.push(getSimilarSeed()?.id ?? null));
    openSimilarTracks({ id: '1' });
    openSimilarTracks({ id: '2' });
    closeSimilarTracks();
    stop();
    openSimilarTracks({ id: '3' });
    assert.deepEqual(seen, ['1', '2', null]);
    closeSimilarTracks();
});

// A reworded sentence would turn "no sound data" into a plain error without the scan button.
test('every sentence the panel looks for still exists in the backend', () => {
    const read = (name) =>
        readFileSync(new URL(`../../../../app/${name}`, import.meta.url), 'utf8');
    const similar = read('recommender_similar.py');
    for (const phrase of [
        NO_FILE_DETAIL,
        NO_LIBRARY_VECTORS_DETAIL,
        NO_TRACK_VECTOR_DETAIL,
        NO_MATCH_NOTE.replace(/: $/, ''),
        NO_OTHER_NOTE,
        '{} differ ',
        '{} are ',
        '{} have ',
        'tracks have sound data',
    ]) {
        assert.ok(similar.includes(phrase), `recommender_similar.py lost: ${phrase}`);
    }
    assert.ok(read('similar_routes.py').includes(SHUTTING_DOWN_DETAIL));
    const streaming = read('database.py').match(/^_STREAMING_PREFIXES = \((.+)\)$/m)[1];
    for (const [, prefix] of streaming.matchAll(/"([^"]+)"/g)) {
        assert.ok(hasNoLocalFile({ path: `${prefix}1` }), `streaming prefix unknown: ${prefix}`);
    }
});
