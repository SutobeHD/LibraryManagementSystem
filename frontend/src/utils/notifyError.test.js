/**
 * node:test for the error boxes: plain words, and nothing private in the details.
 *
 *   node --test frontend/src/utils/notifyError.test.js
 */
import { afterEach, beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { renderToString } from 'react-dom/server';
import { createElement } from 'react';
import { AxiosError, CanceledError } from 'axios';
import toast, { useToasterStore } from 'react-hot-toast';
import { errorCause, errorDetails, notifyError, redact } from './notifyError.js';
import { collapse, durationFor } from './toastRules.js';
import { TOAST_NO_DURATION_MS } from '../config/constants.js';

const NOW = new Date(2026, 11, 28, 14, 32, 7);
const TOKEN = 'tok-1234567890abcdef';

const config = (extra = {}) => ({
    method: 'post',
    url: '/api/library/unload?path=C%3A%5CUsers%5Cme%5Ca.mp3',
    baseURL: 'http://127.0.0.1:8000',
    headers: { Authorization: `Bearer ${TOKEN}` },
    params: { q: 'my query' },
    data: JSON.stringify({ path: 'C:\\Users\\me\\a.mp3' }),
    ...extra,
});

const failed = (status, data, extra) => {
    const cfg = config(extra);
    const response = { status, data, config: cfg, headers: { 'x-secret': TOKEN } };
    return new AxiosError(
        `Request failed with status code ${status}`,
        status >= 500 ? 'ERR_BAD_RESPONSE' : 'ERR_BAD_REQUEST',
        cfg,
        {},
        response
    );
};
const noAnswer = (code = 'ERR_NETWORK', message = 'Network Error') =>
    new AxiosError(message, code, config(), {});

const stored = () => {
    let toasts;
    const Probe = () => {
        ({ toasts } = useToasterStore({ duration: TOAST_NO_DURATION_MS }));
        return null;
    };
    renderToString(createElement(Probe));
    return toasts;
};

const realError = console.error;
let logged = [];
beforeEach(() => {
    logged = [];
    console.error = (...args) => logged.push(args);
});
afterEach(() => {
    console.error = realError;
    toast.remove();
});

test('each status without a text of its own gets a plain sentence', () => {
    const generic = { 404: 'Not Found', 500: 'Internal server error occurred.' };
    const seen = new Set();
    for (const status of [401, 404, 409, 422, 500]) {
        const cause = errorCause(failed(status, { detail: generic[status] }));
        assert.match(cause, /^[A-Z].*\.$/);
        assert.doesNotMatch(cause, /status|\d{3}|axios|Request failed/i);
        seen.add(cause);
    }
    assert.equal(seen.size, 5);
    assert.equal(errorCause(failed(418, {})), 'The backend answered with status 418.');
});

test('the text of the backend wins over the general sentence', () => {
    assert.equal(errorCause(failed(409, { detail: 'Rekordbox is open.' })), 'Rekordbox is open.');
    assert.equal(
        errorCause(failed(409, { detail: { message: 'Two tracks changed.', conflicts: [1] } })),
        'Two tracks changed.'
    );
    assert.equal(errorCause(failed(400, { message: 'No such list.' })), 'No such list.');
});

test('no answer, a dead backend behind the dev server and a timeout', () => {
    assert.equal(errorCause(noAnswer()), 'The backend does not answer.');
    assert.equal(errorCause(failed(500, '')), 'The backend does not answer.');
    assert.equal(errorCause(failed(500, new Blob([]))), 'The backend does not answer.');
    assert.equal(errorCause(failed(502, 'Bad Gateway')), 'The backend does not answer.');
    const slow = noAnswer('ECONNABORTED', 'timeout of 10000ms exceeded');
    assert.match(errorCause(slow), /did not answer in time/);
    assert.equal(errorDetails(slow, NOW), '14:32:07  POST /api/library/unload\nNo answer in time');
    assert.equal(errorDetails(noAnswer(), NOW), '14:32:07  POST /api/library/unload\nNo answer');
});

test('details are time, method, path, status and the text of the backend', () => {
    assert.equal(
        errorDetails(failed(500, { detail: 'The database is locked by another task.' }), NOW),
        '14:32:07  POST /api/library/unload\nStatus 500\nThe database is locked by another task.'
    );
    const unexpected = { detail: 'Internal server error occurred.', error_type: 'KeyError' };
    assert.match(errorDetails(failed(500, unexpected), NOW), /\nType KeyError$/);
});

test('no header, token, query, body or folder reaches the box or the console', () => {
    const detail = `Bearer ${TOKEN} failed for C:\\Users\\me\\Music\\my song.mp3?token=${TOKEN}`;
    const err = failed(400, { detail }, { url: `http://127.0.0.1:8000/api/x?token=${TOKEN}` });
    notifyError('Could not do it', err);
    const [box] = stored();
    const shown = JSON.stringify([box.message, box.details, logged]);
    for (const secret of [TOKEN, 'Users', 'Authorization', 'my query', '127.0.0.1', 'token=t']) {
        assert.ok(!shown.includes(secret), `"${secret}" is shown: ${shown}`);
    }
    assert.match(box.details, /POST \/api\/x\n/);
    assert.match(box.message, /my song\.mp3/);
});

test('a file path packed into the url is not shown', () => {
    const err = failed(404, {}, { url: '/api/audio/C%3A%5CUsers%5Cme%5Ca.mp3/peaks' });
    assert.match(errorDetails(err, NOW), /POST \/api\/audio\/…\/peaks\n/);
});

test('redact keeps the file name and the rest of the sentence', () => {
    const cases = {
        'C:\\Users\\me\\My Music\\a b.mp3 is locked': 'a b.mp3 is locked',
        "[WinError 5] 'D:\\\\Sets\\\\2026\\\\x.wav'": "[WinError 5] 'x.wav'",
        'C:/Users/me/x.wav not in and/or': 'x.wav not in and/or',
        '\\\\nas\\share\\sets\\x.wav is gone': 'x.wav is gone',
        'cannot open /home/me/My Music/x.wav': 'cannot open x.wav',
        'see https://api.example.com/a/b?sig=abc now': 'see https://api.example.com/a/b now',
        '{"access_token": "abc"}': '{"access_token": "[hidden]"}',
        'BPM: 128/64, key 8A': 'BPM: 128/64, key 8A',
        'Is Rekordbox open? Close it.': 'Is Rekordbox open? Close it.',
        'Unexpected token: comma': 'Unexpected token: comma',
        '/home/me/a and /home/you/y.wav differ': 'a and y.wav differ',
        "'/data/me/a' and '/data/you/y.wav'": "'a' and 'y.wav'",
        '/run/media/me/STICK/x.wav': 'x.wav',
        '\\\\\\\\nas\\\\share\\\\sets\\\\x.wav': 'x.wav',
        'Copy C:\\Users\\me\\Set D:\\Sets\\Old': 'Copy Set Old',
        'C:\\Users\\me\\Private Sets': 'Private Sets',
        'C:\\Users\\a.wav': 'a.wav',
    };
    for (const [from, to] of Object.entries(cases)) assert.equal(redact(from), to);
});

test('redact hides the name of a user, also at the end of a path', () => {
    const cases = {
        'Folder not found: C:\\Users\\tobias': 'Folder not found: [hidden]',
        'C:\\Users\\Max Muster': '[hidden]',
        'C:\\Users\\max.must': '[hidden]',
        "'C:\\\\Users\\\\tobias' is missing": "'[hidden]' is missing",
        'C:/Users/tobias is missing': '[hidden] is missing',
        'cannot read /home/tobias': 'cannot read [hidden]',
        '/run/media/tobias is empty': '[hidden] is empty',
    };
    for (const [from, to] of Object.entries(cases)) assert.equal(redact(from), to);
});

test('422: the refused fields are listed, the sent values are not', () => {
    const own = failed(422, {
        detail: 'Request validation failed',
        errors: [{ field: ['body', 'mode'], message: 'Field required', type: 'missing' }],
    });
    assert.equal(errorCause(own), 'The backend did not accept the values.');
    assert.match(errorDetails(own, NOW), /\nmode: Field required$/);
    const fastapi = failed(422, {
        detail: [{ loc: ['body', 'pid'], msg: 'Input should be a string', input: 'private' }],
    });
    assert.equal(errorCause(fastapi), 'The backend did not accept the values.');
    assert.match(errorDetails(fastapi, NOW), /\npid: Input should be a string$/);
    assert.doesNotMatch(errorDetails(fastapi, NOW), /private/);
});

test('HTML stays text: not in the sentence, as a string in the details', () => {
    const html = '<html><img src=x onerror=alert(1)></html>';
    const err = failed(500, html);
    assert.equal(errorCause(err), 'Something went wrong in the backend.');
    notifyError('Could not do it', err);
    const [{ details }] = stored();
    assert.equal(typeof details, 'string');
    const markup = renderToString(createElement('pre', null, details));
    assert.ok(markup.includes('&lt;img') && !markup.includes('<img'));
});

test('long texts are cut', () => {
    const err = failed(400, { detail: 'x'.repeat(5000) });
    assert.equal(errorCause(err).length, 240);
    assert.ok(errorDetails(err, NOW).length < 2100);
});

test('an error of the app keeps its text and has no details', () => {
    assert.equal(errorCause(new Error('No disk space left.')), 'No disk space left.');
    assert.equal(errorCause('Plain text'), 'Plain text');
    assert.equal(errorCause(undefined, 'Nothing known.'), 'Nothing known.');
    assert.equal(errorDetails(new Error('x')), undefined);
});

test('one box per call: title and cause, stays until closed, one console line', () => {
    notifyError('Could not unload the library', noAnswer());
    const boxes = stored();
    assert.equal(boxes.length, 1);
    assert.equal(boxes[0].type, 'error');
    assert.equal(boxes[0].message, 'Could not unload the library: The backend does not answer.');
    assert.equal(durationFor(boxes[0]), Infinity);
    assert.deepEqual(logged, [['[error] Could not unload the library', 'ERR_NETWORK']]);
});

test('the same failure again is counted in one box', () => {
    notifyError('Could not unload the library', noAnswer());
    notifyError('Could not unload the library', noAnswer());
    const { toasts } = collapse(stored());
    assert.equal(toasts.length, 1);
    assert.equal(toasts[0].count, 2);
});

test('an id ends the loading box; old details do not stay on it', () => {
    const id = toast.loading('Working');
    notifyError('Analysis failed', failed(500, {}), { id });
    let [box, ...rest] = stored();
    assert.equal(rest.length, 0);
    assert.equal(box.type, 'error');
    assert.match(box.details, /Status 500/);
    notifyError('Analysis failed', new Error('No beat found.'), { id });
    [box] = stored();
    assert.equal(box.details, undefined);
});

test('a request the app cancelled itself shows nothing', () => {
    assert.equal(notifyError('Could not load', new CanceledError()), null);
    assert.equal(stored().length, 0);
    assert.equal(logged.length, 0);
});

test('no toast and no view shows the raw text of a failed request', () => {
    const root = fileURLToPath(new URL('..', import.meta.url));
    const raw =
        /(?:(?:toast\.error|setError)\((?:(?!\);)[\s\S])*?|\berror: [^\n]*|\breturn [^\n]*\|\| )\b(?:e|err|exc)\??\.message/;
    const found = readdirSync(root, { recursive: true })
        .map((name) => String(name).replaceAll('\\', '/'))
        .filter((name) => /\.jsx?$/.test(name) && !name.endsWith('.test.js'))
        // The editors keep their own messages, with the file they could not save.
        .filter((name) => !/(^|\/)(daw|editor|waveform)\/|WaveformEditor|^audio\//.test(name))
        .filter((name) => raw.test(readFileSync(join(root, name), 'utf8')));
    assert.deepEqual(found, []);
});
