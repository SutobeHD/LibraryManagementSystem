import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import {
    FILTER_PHRASES,
    NO_FILE_DETAIL,
    NO_LIBRARY_DETAIL,
    NO_LIBRARY_VECTORS_DETAIL,
    NO_TRACK_VECTOR_DETAIL,
    REKORDBOX_RUNS_DETAIL,
    etaText,
    failureText,
    formatBpm,
    hasNoLocalFile,
    matchPercent,
    needsReload,
    normalPlaylists,
    noteText,
    reasonText,
    reasonsText,
    requestErrorText,
    scanView,
    seedFailure,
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

test('reasons are said in German, values unchanged', () => {
    const cases = [
        ['timbre', 'very similar sound (instruments and voices)', 'Klang: sehr ähnlich'],
        ['harmony', 'similar harmonies', 'Harmonien: ähnlich'],
        [
            'dynamics',
            'roughly similar loudness and dynamics',
            'Lautheit und Dynamik: entfernt ähnlich',
        ],
        ['tempo', 'same tempo (128 BPM)', 'Gleiches Tempo (128 BPM)'],
        ['tempo', 'close tempo (126 and 128 BPM)', 'Nahes Tempo (126 und 128 BPM)'],
        ['key', 'matching key (8A and 9A)', 'Passende Tonart (8A und 9A)'],
        ['genre', 'same genre (Drum and Bass (Liquid))', 'Gleiches Genre (Drum and Bass (Liquid))'],
        ['tags', 'shared tags (Dark, Peak)', 'Gemeinsame Tags (Dark, Peak)'],
        ['mood', 'same mood', 'same mood'],
    ];
    for (const [feature, text, german] of cases) {
        assert.equal(reasonText({ feature, text }), german);
    }
    assert.equal(
        reasonsText([
            { feature: 'harmony', text: 'similar harmonies' },
            { feature: 'key', text: 'same key (8A)' },
        ]),
        'Harmonien: ähnlich · Gleiche Tonart (8A)'
    );
    assert.equal(reasonsText(undefined), '');
});

test('notes are said in German, an unknown sentence stays', () => {
    assert.equal(
        noteText(
            'No similar track found: 12 differ too much in tempo, 1 are by the same artist. ' +
                'Not filtered by length and key: unknown for this track. ' +
                'Only 13 tracks have sound data, so the comparison is rough.'
        ),
        'Von den Tracks mit Klangdaten passt keiner: 12 weichen im Tempo zu stark ab, ' +
            '1 ist vom selben Artist. ' +
            'Nicht gefiltert nach Länge und Tonart: bei diesem Track unbekannt. ' +
            'Erst 13 Tracks mit Klangdaten, der Vergleich ist deshalb noch ungenau.'
    );
    assert.equal(
        noteText('No similar track found: no other track has sound data.'),
        'Noch kein anderer Track hat Klangdaten.'
    );
    assert.equal(noteText('Something new.'), 'Something new.');
    assert.equal(noteText(null), '');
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
        text: 'Der Track steht nicht mehr in der Bibliothek.',
    });
});

test('failed requests read as a sentence', () => {
    assert.match(requestErrorText({ code: 'ECONNABORTED' }, 'x'), /nicht rechtzeitig/);
    assert.match(requestErrorText({ message: 'Network Error' }, 'x'), /nicht erreichbar/);
    assert.match(requestErrorText(httpError(401), 'x'), /Sitzung/);
    assert.equal(requestErrorText(httpError(500, 'boom'), 'Ging nicht.'), 'Ging nicht. (boom)');
    // FastAPI's validation errors are a list, not a sentence.
    assert.equal(requestErrorText(httpError(422, [{ loc: [] }]), 'Ging nicht.'), 'Ging nicht.');
});

test('refusals of the backend are said in German', () => {
    assert.equal(
        requestErrorText(
            httpError(409, 'Rekordbox is running. Close it before changing playlists.'),
            'Nicht hinzugefügt.'
        ),
        'Nicht hinzugefügt. Rekordbox läuft gerade, bitte zuerst schließen.'
    );
    assert.equal(
        requestErrorText(httpError(422, 'No library is loaded.'), 'Kein Scan.'),
        'Kein Scan. Es ist keine Bibliothek geladen.'
    );
});

test('time left', () => {
    assert.equal(etaText(null), '');
    assert.equal(etaText(20), 'noch unter 1 Min.');
    assert.equal(etaText(90), 'noch etwa 2 Min.');
    assert.equal(etaText(6600), 'noch etwa 1 Std. 50 Min.');
    assert.equal(etaText(7200), 'noch etwa 2 Std.');
});

test('scan progress and its end', () => {
    assert.equal(scanView(undefined), null);
    assert.equal(scanView({ state: 'idle' }), null);
    assert.deepEqual(
        scanView({ state: 'running', done: 999, total: 1000, stored: 990, failed: 9, eta_s: 90 }),
        { percent: 99, text: '999 von 1000 Tracks, 9 ohne Ergebnis · noch etwa 2 Min.' }
    );
    assert.equal(scanView({ state: 'preparing', done: 0, total: 0 }).percent, 0);
    assert.equal(
        scanView({ state: 'finished', done: 1, total: 1, stored: 1, failed: 0 }).text,
        'Scan fertig: 1 Track neu erfasst.'
    );
    assert.equal(
        scanView({ state: 'cancelled', done: 3, total: 9, stored: 3 }).text,
        'Scan angehalten: 3 Tracks neu erfasst.'
    );
    const failed = scanView({ state: 'failed', error: 'The scan process keeps crashing.' });
    assert.equal(failed.isError, true);
    assert.equal(failed.text, 'Scan abgebrochen: der Scan-Prozess stürzt immer wieder ab.');
    const text = (error) => scanView({ state: 'failed', error }).text;
    assert.equal(
        text('The scan broke off (OSError).'),
        'Scan abgebrochen: unerwarteter Fehler (OSError).'
    );
    assert.equal(
        text('The scan could not start (OSError).'),
        'Scan abgebrochen: er konnte nicht starten (OSError).'
    );
    assert.equal(text(null), 'Scan abgebrochen.');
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
    assert.equal(
        scanView(status).text,
        'Scan fertig: 0 Tracks neu erfasst, 1 Datei nicht gefunden.'
    );
    assert.match(scanView({ ...status, missing: 20 }).text, /, 20 Dateien nicht gefunden\.$/);
    const asked = { jobId: 'j1', trackIds: ['5'] };
    assert.equal(seedFailure(status, 5, asked), 'die Datei fehlt');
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
    assert.equal(seedFailure(status, 5), 'die Datei fehlt');
    assert.equal(seedFailure(status, '6'), '');
    assert.equal(seedFailure(null, '6'), '');
    assert.equal(failureText('only 0.4 s of audible sound'), 'nur 0.4 s hörbarer Ton');
    assert.equal(
        failureText('the file cannot be read (LibsndfileError)'),
        'die Datei ist nicht lesbar (LibsndfileError)'
    );
    assert.equal(
        failureText('this file makes the scan process crash'),
        'diese Datei bringt den Scan-Prozess zum Absturz'
    );
    assert.equal(failureText('something else'), 'something else');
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

// The API answers in English. A reworded sentence there would reach the user untranslated,
// or turn "no sound data" into a plain error without the scan button.
test('every translated phrase still exists in the backend', () => {
    const read = (name) =>
        readFileSync(new URL(`../../../../app/${name}`, import.meta.url), 'utf8');
    const similar = read('recommender_similar.py');
    for (const phrase of [
        NO_FILE_DETAIL,
        NO_LIBRARY_VECTORS_DETAIL,
        NO_TRACK_VECTOR_DETAIL,
        ...FILTER_PHRASES,
        '"very similar"',
        '"similar"',
        '"roughly similar"',
        'same tempo (',
        'close tempo (',
        'same key (',
        'matching key (',
        'same genre (',
        'shared tags (',
        'No similar track found',
        ': no other track has sound data',
        'Not filtered by ',
        ': unknown for this track.',
        'tracks have sound data, so the comparison is rough.',
        'The seed track has none of the weighted properties.',
    ]) {
        assert.ok(similar.includes(phrase), `recommender_similar.py lost: ${phrase}`);
    }
    const builder = read('track_vector_builder.py') + read('track_vector_backfill.py');
    for (const phrase of [
        'the file is gone',
        'the file cannot be read (',
        'audio too short',
        's of audible sound',
        'no sound in the file',
        'this file makes the scan process crash',
        'The scan process keeps crashing.',
        'The scan broke off (',
        'The scan could not start (',
    ]) {
        assert.ok(builder.includes(phrase), `the scan lost: ${phrase}`);
    }
    assert.ok(read('main.py').includes(REKORDBOX_RUNS_DETAIL));
    assert.ok(read('similar_routes.py').includes(NO_LIBRARY_DETAIL));
    const streaming = read('database.py').match(/^_STREAMING_PREFIXES = \((.+)\)$/m)[1];
    for (const [, prefix] of streaming.matchAll(/"([^"]+)"/g)) {
        assert.ok(hasNoLocalFile({ path: `${prefix}1` }), `streaming prefix unknown: ${prefix}`);
    }
});
