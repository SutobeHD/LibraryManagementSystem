/**
 * node --test frontend/src/api/announcedWrites.test.js
 *
 * After a Name Fixer job, its revert and a converter rollback the open views hear about the
 * changed rows exactly once, also when the page that started the job was left.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import {
    createJobRunner,
    createRollbackAnnouncer,
    createRowAnnouncer,
    rowChanges,
} from './announcedWrites.js';

const ROWS = [
    { ID: '1', Title: 'New', Artist: 'A', path: 'C:/a.mp3', Bitrate: 320, SampleRate: 44100 },
    { id: 2, Title: 'Other', Artist: 'B', path: 'C:/b.mp3', Bitrate: 128, SampleRate: 48000 },
];
const answered = (status) => Object.assign(new Error(`HTTP ${status}`), { response: { status } });

/** `jobs` are the answers of the job route in order; an Error is thrown. */
const fixer = (jobs, { start = { job_id: 'j1' }, tracks = ROWS } = {}) => {
    const state = { announced: [], progress: [], reads: 0, polls: 0 };
    const announceRows = createRowAnnouncer({
        fetchTracks: async () => {
            state.reads += 1;
            if (tracks instanceof Error) throw tracks;
            return { data: tracks };
        },
        announce: (changes) => state.announced.push(changes),
    });
    const run = createJobRunner({
        readJob: async (jobId) => {
            assert.equal(jobId, 'j1');
            assert.deepEqual(state.announced, [], 'announced before the job ended');
            const answer = jobs[state.polls++];
            if (answer instanceof Error) throw answer;
            return answer;
        },
        sleep: async () => {},
        maxFailures: 3,
    });
    state.run = (ids, isCancelled) =>
        run(
            async () => {
                if (start instanceof Error) throw start;
                return start;
            },
            {
                changed: () => announceRows(['Title', 'Artist'], ids),
                onProgress: (job) => state.progress.push(job.done),
                isCancelled,
            }
        );
    return state;
};
const running = (done) => ({ status: 'running', done });
const DONE = { status: 'done', done: 2, result: { applied: 2 } };

const muted = async (action) => {
    const { error } = console;
    console.error = () => {};
    try {
        return await action();
    } finally {
        console.error = error;
    }
};

test('a finished apply announces its own rows once', async () => {
    const s = fixer([running(1), DONE]);
    assert.deepEqual(await s.run(['1']), { start: { job_id: 'j1' }, result: { applied: 2 } });
    assert.deepEqual(s.announced, [[{ id: '1', Title: 'New', Artist: 'A' }]]);
    assert.deepEqual(s.progress, [1, 2]);
    assert.equal(s.reads, 1);
});

test('a finished revert announces every row once', async () => {
    const s = fixer([DONE]);
    await s.run();
    assert.deepEqual(s.announced, [
        [
            { id: '1', Title: 'New', Artist: 'A' },
            { id: '2', Title: 'Other', Artist: 'B' },
        ],
    ]);
});

test('a failed job announces once and still fails', async () => {
    const s = fixer([running(1), { status: 'error', error: 'disk full' }]);
    await assert.rejects(s.run(['1']), /disk full/);
    assert.equal(s.announced.length, 1);
});

test('a job the backend lost, or that stays unreachable, announces once', async () => {
    const lost = fixer([running(1), answered(404)]);
    await assert.rejects(lost.run(['1']), /lost this job/);
    assert.equal(lost.announced.length, 1);

    const down = fixer([answered(500), running(1), answered(500), answered(500), answered(500)]);
    await assert.rejects(down.run(['1']), /HTTP 500/);
    assert.equal(down.polls, 5);
    assert.equal(down.announced.length, 1);
});

test('a page left meanwhile: watched to the end, announced once, no progress, null', async () => {
    let left = false;
    const s = fixer([running(1), running(2), DONE]);
    const push = s.progress.push.bind(s.progress);
    s.progress.push = (n) => {
        left = true; // the user leaves after the first progress
        return push(n);
    };
    const { result } = await s.run(['1'], () => left);
    assert.equal(result, null);
    assert.equal(s.polls, 3);
    assert.deepEqual([...s.progress], [1]);
    assert.equal(s.announced.length, 1);
});

test('a job that fails after the page was left announces once and returns null', async () => {
    const s = fixer([{ status: 'error', error: 'disk full' }]);
    const { result } = await muted(() => s.run(['1'], () => true));
    assert.equal(result, null);
    assert.equal(s.announced.length, 1);
});

test('a refused start announces nothing', async () => {
    const s = fixer([], { start: answered(409) });
    await assert.rejects(s.run(['1']), /HTTP 409/);
    assert.deepEqual([s.announced, s.reads, s.polls], [[], 0, 0]);
});

test('a start without an answer may have begun the job: announced once, still fails', async () => {
    for (const start of [new Error('timeout of 10000ms exceeded'), answered(500)]) {
        const s = fixer([], { start });
        await assert.rejects(s.run(['1']), start);
        assert.deepEqual([s.announced.length, s.polls], [1, 0]);
    }
});

test('rows that cannot be read: announced without them, the job result stays', async () => {
    for (const tracks of [answered(500), { detail: 'no list' }]) {
        const s = fixer([DONE], { tracks });
        const { result } = await muted(() => s.run(['1']));
        assert.deepEqual(result, { applied: 2 });
        assert.deepEqual(s.announced, [undefined]);
    }
});

test('ids match as text, XML rows carry `id`', () => {
    assert.deepEqual(rowChanges(ROWS, ['Title'], [1, '2']), [
        { id: '1', Title: 'New' },
        { id: '2', Title: 'Other' },
    ]);
});

test('a rollback announces path and audio values of every row, a refused one nothing', async () => {
    const announced = [];
    const announceRollback = createRollbackAnnouncer(
        createRowAnnouncer({
            fetchTracks: async () => ({ data: ROWS }),
            announce: (changes) => announced.push(changes),
        })
    );
    await announceRollback(answered(409));
    await announceRollback(answered(404));
    assert.deepEqual(announced, []);

    await announceRollback();
    assert.deepEqual(announced, [
        [
            { id: '1', path: 'C:/a.mp3', Bitrate: 320, SampleRate: 44100 },
            { id: '2', path: 'C:/b.mp3', Bitrate: 128, SampleRate: 48000 },
        ],
    ]);

    // A part may be rolled back.
    await announceRollback(answered(500));
    await announceRollback(new Error('timeout of 10000ms exceeded'));
    assert.equal(announced.length, 3);
});

test('the converter announces after the rollback request and after its error', () => {
    const view = readFileSync(
        new URL('../components/FormatConverterView.jsx', import.meta.url),
        'utf8'
    );
    const rollback = view.slice(view.indexOf('const runRollback'), view.indexOf('const isExport'));
    const [request, failure] = rollback.split('} catch (err) {');
    assert.match(request, /format-swap\/rollback'[\s\S]*announceRollback\(\);/);
    // The announcement follows the real end, not the 10 s default of the axios client.
    assert.match(request, /timeout: FORMAT_SWAP_ROLLBACK_TIMEOUT_MS/);
    assert.match(failure, /announceRollback\(err\);/);
});
