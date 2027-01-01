/**
 * node --test frontend/src/utils/playlistAnalysis.test.js
 *
 * "Analysieren..." on a playlist: one analyze-batch request with the ids of the playlist,
 * read line by line while it runs. Real axios, only its adapter (the network) is played.
 */
import assert from 'node:assert/strict';
import test from 'node:test';

import axios, { AxiosError, CanceledError } from 'axios';

import { createLineReader, createPlaylistAnalysis, trackIdsOf } from './playlistAnalysis.js';

const PEAK = { ID: '5', Name: 'Peak', Type: '1' };
const rowsOf = (...ids) => ids.map((id) => ({ id, Title: `T${id}` }));

/** One line of the answer, as `_public_analysis_result` builds it. */
const line = (index, total, fields = {}) =>
    JSON.stringify({
        track_id: String(100 + index),
        index,
        total,
        analyzed: index,
        skipped: 0,
        errors: 0,
        status: 'ok',
        bpm: 140,
        key: 'D#m',
        library_key: '2A',
        ...fields,
    }) + '\n';

/** Runs `start` against a played backend. `open[i]` is the i-th analyze-batch request. */
const setup = ({ rows = rowsOf('101', '102', '103'), depth = 'rekordbox' } = {}) => {
    const s = { gets: [], open: [], asked: [], told: [], announced: [] };
    s.depth = depth;

    const adapter = (config) =>
        new Promise((resolve, reject) => {
            const settle = (status, data) => {
                const response = { status, data, headers: {}, config, request: {} };
                if (status < 400) resolve(response);
                else reject(new AxiosError(`status ${status}`, 'ERR_BAD', config, null, response));
            };
            if (config.method === 'get') {
                s.gets.push(config.url);
                settle(200, JSON.stringify(rows));
                return;
            }
            const xhr = { responseText: '' };
            config.signal.addEventListener('abort', () => {
                xhr.responseText = '';
                reject(new CanceledError());
            });
            s.open.push({
                config,
                body: JSON.parse(config.data),
                /** Bytes arrive; `event: false` is one axios holds back (it throttles). */
                push: (text, { event = true } = {}) => {
                    xhr.responseText += text;
                    if (event) config.onDownloadProgress({ event: { target: xhr } });
                },
                finish: (status = 200) => settle(status, xhr.responseText),
                breakOff: () => reject(new AxiosError('Network Error', 'ERR_NETWORK', config)),
            });
            s.arrived?.();
        });

    const api = axios.create({ adapter });
    s.analysis = createPlaylistAnalysis({ announce: (changes) => s.announced.push(changes) });
    s.start = (node = PEAK) =>
        s.analysis.start(node, {
            api,
            ask: async (question) => {
                s.asked.push(question);
                return s.depth;
            },
            notify: (text, type) => s.told.push({ text, type }),
        });
    /** Starts a run and waits until its request is out. */
    s.startRun = async (node) => {
        const arrived = new Promise((resolve) => {
            s.arrived = resolve;
        });
        const over = s.start(node);
        await arrived;
        return { over, request: s.open.at(-1) };
    };
    return s;
};

const quiet = (t) => t.mock.method(console, 'error', () => {});

test('lines are read once, also cut in the middle and without a last line end', () => {
    const seen = [];
    const reader = createLineReader((value) => seen.push(value.n));
    const text = '{"n":1}\n{"n":2}\n\nno json\n{"n":3}';
    for (let i = 0; i <= text.length; i += 1) reader.feed(text.slice(0, i));
    assert.deepEqual(seen, [1, 2]);
    reader.feed(''); // an aborted request has no text any more
    reader.end(text);
    assert.deepEqual(seen, [1, 2, 3]);

    const cut = [];
    createLineReader((value) => cut.push(value)).end('{"n":1}\n{"n":');
    assert.deepEqual(cut, [{ n: 1 }]);
});

test('ids: each track once, as text, rows without an id left out', () => {
    assert.deepEqual(trackIdsOf([{ id: 7 }, { ID: '8' }, { id: '7' }, { id: '' }, {}]), ['7', '8']);
});

test('a whole run: question, request, progress, message, changed rows', async () => {
    const s = setup();
    const shown = [];
    s.analysis.subscribe(() => shown.push(s.analysis.current()));
    const { over, request } = await s.startRun();

    assert.match(s.gets[0], /^\/api\/playlist\/5\/tracks/);
    assert.deepEqual(s.asked, [{ count: 3, subject: 'Peak (3 tracks)' }]);
    assert.equal(request.config.url, '/api/library/analyze-batch');
    assert.equal(request.config.timeout, 0);
    assert.deepEqual(request.body, {
        track_ids: ['101', '102', '103'],
        force: false,
        depth: 'rekordbox',
    });

    const first = line(1, 3);
    request.push(first.slice(0, 20));
    assert.equal(s.analysis.current().done, 0);
    request.push(first.slice(20));
    assert.deepEqual(s.analysis.current(), { name: 'Peak', done: 1, total: 3 });
    request.push(line(2, 3, { analyzed: 1, skipped: 1, status: 'skipped', bpm: 128 }));
    const error = 'The track is missing';
    request.push(
        line(3, 3, { analyzed: 1, skipped: 1, errors: 1, status: 'error', error }).trimEnd()
    );
    request.finish();
    await over;

    assert.equal(s.analysis.current(), null);
    assert.deepEqual(
        shown.map((run) => run?.done ?? null),
        [0, 1, 2, null]
    );
    assert.deepEqual(s.told, [
        {
            type: 'error',
            text: `"Peak": 1 analysed, 1 skipped (already analysed), 1 failed (${error}).`,
        },
    ]);
    // Only the analysed track, with the key name of the library.
    assert.deepEqual(s.announced, [[{ id: '101', BPM: 140, Key: '2A' }]]);
});

test('the answer in one piece, without any progress event', async () => {
    const s = setup({ rows: rowsOf('101') });
    const { over, request } = await s.startRun();
    assert.equal(s.asked[0].subject, 'Peak (1 track)');
    request.push(line(1, 1).trimEnd(), { event: false });
    request.finish();
    await over;
    assert.deepEqual(s.told, [{ type: 'success', text: '"Peak": 1 analysed.' }]);
});

test('only skipped tracks: no list is read again', async () => {
    const s = setup({ rows: rowsOf('101') });
    const { over, request } = await s.startRun();
    request.push(line(1, 1, { analyzed: 0, skipped: 1, status: 'skipped' }));
    request.finish();
    await over;
    assert.deepEqual(s.told, [
        { type: 'info', text: '"Peak": 0 analysed, 1 skipped (already analysed).' },
    ]);
    assert.deepEqual(s.announced, []);
});

test('an answer that ends early is never told as done', async (t) => {
    quiet(t);
    const ended = setup();
    let { over, request } = await ended.startRun();
    request.push(line(1, 3));
    request.finish();
    await over;
    assert.deepEqual(ended.told, [
        { type: 'error', text: '"Peak" ended early after 1 of 3 tracks: 1 analysed.' },
    ]);

    const broken = setup();
    ({ over, request } = await broken.startRun());
    request.push(line(1, 3) + line(2, 3).slice(0, 30));
    request.breakOff();
    await over;
    assert.deepEqual(broken.told, [
        {
            type: 'error',
            text: '"Peak" ended early after 1 of 3 tracks: 1 analysed. Network Error',
        },
    ]);
    assert.equal(broken.announced[0].length, 1);

    const silent = setup();
    ({ over, request } = await silent.startRun());
    request.finish();
    await over;
    assert.deepEqual(silent.told, [
        { type: 'error', text: '"Peak" not analysed: the backend sent no result.' },
    ]);
});

test('a last line that is no track names the reason and counts nothing', async () => {
    const s = setup();
    const { over, request } = await s.startRun();
    const reason = { status: 'error', reason: 'rekordbox_running', error: 'Rekordbox runs.' };
    request.push(line(1, 3) + JSON.stringify(reason) + '\n');
    request.finish();
    await over;
    assert.equal(
        s.told[0].text,
        '"Peak" ended early after 1 of 3 tracks: 1 analysed. Rekordbox runs.'
    );
});

test('409: the text of the backend, nothing announced, the next run is free', async (t) => {
    quiet(t);
    const s = setup();
    const { over, request } = await s.startRun();
    const detail = 'Rekordbox is running. Close it before writing analysis data.';
    request.push(JSON.stringify({ detail }));
    request.finish(409);
    await over;
    assert.deepEqual(s.told, [{ type: 'error', text: `"Peak" not analysed: ${detail}` }]);
    assert.deepEqual(s.announced, []);
    assert.equal(s.analysis.current(), null);

    const next = await s.startRun();
    next.request.push(line(1, 1));
    next.request.finish();
    await next.over;
    assert.equal(s.open.length, 2);
});

test('plain JSON instead of lines: its message', async () => {
    const s = setup();
    const { over, request } = await s.startRun();
    request.push(
        JSON.stringify({ status: 'ok', data: { message: 'No tracks to analyze', total: 0 } })
    );
    request.finish();
    await over;
    assert.deepEqual(s.told, [{ type: 'info', text: '"Peak": No tracks to analyze' }]);
});

test('Stop aborts the request and keeps what arrived', async () => {
    const s = setup();
    const { over, request } = await s.startRun();
    request.push(line(1, 3));
    request.push(line(2, 3), { event: false });
    s.analysis.stop();
    await over;
    assert.equal(request.config.signal.aborted, true);
    assert.equal(s.analysis.current(), null);
    assert.equal(s.told.length, 1);
    assert.equal(s.told[0].type, 'info');
    assert.match(s.told[0].text, /^"Peak" stopped after 2 of 3 tracks: 2 analysed\./);
    assert.deepEqual(
        s.announced[0].map((change) => change.id),
        ['101', '102']
    );
    s.analysis.stop(); // no run: nothing to do
});

test('one run at a time', async () => {
    const s = setup();
    const { over, request } = await s.startRun();
    await s.start({ ID: '6', Name: 'Other', Type: '4' });
    assert.equal(s.open.length, 1);
    assert.equal(s.asked.length, 1);
    assert.match(s.told[0].text, /^"Peak" is still being analysed/);
    assert.equal(s.analysis.current().name, 'Peak');
    request.push(line(3, 3));
    request.finish();
    await over;
});

test('a run that began while the question was open', async () => {
    const s = setup();
    let answer;
    s.depth = new Promise((resolve) => {
        answer = resolve;
    });
    const waiting = s.start({ ID: '6', Name: 'Other', Type: '4' });
    while (s.asked.length === 0) await new Promise((resolve) => setImmediate(resolve));
    s.depth = 'high';
    const { over, request } = await s.startRun();
    answer('rekordbox');
    await waiting;
    assert.equal(s.open.length, 1);
    assert.equal(request.body.depth, 'high');
    request.finish();
    await over;
});

test('nothing is sent for an empty playlist, unreadable tracks or "Cancel"', async (t) => {
    quiet(t);
    const empty = setup({ rows: [] });
    await empty.start();
    assert.deepEqual(empty.told, [{ type: 'info', text: '"Peak" has no tracks to analyse.' }]);

    const noIds = setup({ rows: [{ Title: 'x' }] });
    await noIds.start();
    assert.equal(noIds.told.length, 1);

    const odd = setup({ rows: { error: 'x' } });
    await odd.start();
    assert.equal(odd.told[0].type, 'error');

    const cancelled = setup({ depth: null });
    await cancelled.start();
    assert.deepEqual(cancelled.told, []);

    for (const s of [empty, noIds, odd, cancelled]) {
        assert.equal(s.open.length, 0);
        assert.equal(s.analysis.current(), null);
    }
});
