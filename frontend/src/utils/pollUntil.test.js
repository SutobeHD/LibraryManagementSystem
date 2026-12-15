/**
 * pollUntil: the boot read of the remembered library mode waits with it until the
 * backend answers (the desktop sidecar prints its token seconds before it listens).
 * node --test frontend/src/utils/pollUntil.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { pollUntil } from './pollUntil.js';

function fakeClock() {
    let t = 0;
    return {
        now: () => t,
        sleep: async (ms) => {
            t += ms;
        },
    };
}

test('a check that holds at once returns without waiting', async () => {
    const clock = fakeClock();
    const got = await pollUntil(() => 'up', { intervalMs: 500, timeoutMs: 90_000, ...clock });
    assert.equal(got, 'up');
    assert.equal(clock.now(), 0);
});

test('asks again until the check holds, errors count as not yet', async () => {
    const clock = fakeClock();
    let calls = 0;
    const got = await pollUntil(
        async () => {
            calls += 1;
            if (calls === 1) throw new Error('ERR_CONNECTION_REFUSED');
            return calls === 4 ? { ok: true } : false;
        },
        { intervalMs: 500, timeoutMs: 90_000, ...clock }
    );
    assert.deepEqual(got, { ok: true });
    assert.equal(calls, 4);
    assert.equal(clock.now(), 1500);
});

test('gives up with null once the time is over', async () => {
    const clock = fakeClock();
    let calls = 0;
    const got = await pollUntil(
        () => {
            calls += 1;
            return false;
        },
        { intervalMs: 500, timeoutMs: 2000, ...clock }
    );
    assert.equal(got, null);
    assert.equal(calls, 5); // t = 0, 500, 1000, 1500, 2000
});
