/**
 * node --test frontend/src/components/phraseBatchPoll.test.js
 *
 * Which failed status request ends the poll of a phrase batch.
 */

import assert from 'node:assert/strict';
import test from 'node:test';

import { isPhraseJobLost, PHRASE_JOB_LOST_TEXT } from './phraseBatchPoll.js';

test('404 = the backend has lost the job: stop', () => {
    assert.equal(isPhraseJobLost({ response: { status: 404 } }), true);
    assert.match(PHRASE_JOB_LOST_TEXT, /no longer knows this batch/);
});

test('server errors and network errors go on', () => {
    for (const status of [401, 429, 500, 502, 503]) {
        assert.equal(isPhraseJobLost({ response: { status } }), false, String(status));
    }
    assert.equal(isPhraseJobLost(new Error('Network Error')), false);
    assert.equal(isPhraseJobLost({ code: 'ECONNABORTED' }), false);
    assert.equal(isPhraseJobLost(undefined), false);
});
