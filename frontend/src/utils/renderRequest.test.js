import test from 'node:test';
import assert from 'node:assert/strict';
import { setTimeout as sleep } from 'node:timers/promises';
import { requestRender } from './renderRequest.js';

// Behaves like the axios client: 30 ms default timeout, 0 = none.
const slowClient = (answerMs, calls = []) => ({
    calls,
    post: async (url, payload, config = {}) => {
        calls.push({ url, payload });
        const limit = config.timeout ?? 30;
        if (limit && answerMs > limit) {
            await sleep(limit);
            throw new Error(`timeout of ${limit}ms exceeded`);
        }
        await sleep(answerMs);
        return { data: { track_id: '42' } };
    },
});

test('a render longer than any client timeout is a success, not an error', async () => {
    const client = slowClient(90);
    const res = await requestRender(client, { output_name: 'Edit.mp3' });
    assert.equal(res.data.track_id, '42');
    assert.deepEqual(client.calls, [
        { url: '/api/audio/render', payload: { output_name: 'Edit.mp3' } },
    ]);
});

test('a slow render is announced once, a quick one never', async () => {
    let slow = 0;
    const onSlow = () => (slow += 1);
    await requestRender(slowClient(120), {}, { onSlow, slowMs: 10 });
    assert.equal(slow, 1);
    await requestRender(slowClient(1), {}, { onSlow, slowMs: 60 });
    await sleep(90);
    assert.equal(slow, 1);
});

test('a refused render still fails and stops the notice', async () => {
    let slow = 0;
    const client = { post: () => Promise.reject(new Error('409')) };
    const opts = { onSlow: () => (slow += 1), slowMs: 10 };
    await assert.rejects(requestRender(client, {}, opts), /409/);
    await sleep(40);
    assert.equal(slow, 0);
});
