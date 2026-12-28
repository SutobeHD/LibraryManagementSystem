/**
 * `expectedStatuses` in api/api.js: a 422 that the caller shows as a state (the similar-tracks
 * panel without sound data) is not logged as a validation error, every other 422 still is.
 * node --test frontend/src/api/expectedStatuses.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { register } from 'node:module';

// api.js uses Vite's extensionless imports, hence the resolver and the dynamic import.
register('../audio/dawState/dawReducer.test.resolver-impl.mjs', import.meta.url);
// react-hot-toast puts its styles into this element; without it, it asks for a document.
globalThis.window = { _goober: { parentNode: {}, firstChild: { data: '' } } };
globalThis.fetch = async () => new Response('test-token');
const { default: api } = await import('./api.js');

const refuse = async (config) => {
    const error = new Error('422');
    error.config = config;
    error.response = { status: 422, data: { detail: 'No sound data.' }, config };
    throw error;
};

const loggedBy = async (t, options) => {
    const log = t.mock.method(console, 'error', () => {});
    await assert.rejects(api.get('/api/similar/local', { adapter: refuse, ...options }), (e) => {
        assert.equal(e.response.data.detail, 'No sound data.'); // the caller still gets it
        return true;
    });
    return log.mock.calls.map((call) => call.arguments[0]);
};

test('an expected 422 is passed on without a validation error in the console', async (t) => {
    assert.deepEqual(await loggedBy(t, { expectedStatuses: [422] }), []);
});

test('a 422 nobody expects is still logged', async (t) => {
    const expected = ['[API] Validation error on /api/similar/local:'];
    assert.deepEqual(await loggedBy(t, {}), expected);
    assert.deepEqual(await loggedBy(t, { expectedStatuses: [404] }), expected);
});
