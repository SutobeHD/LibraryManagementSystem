/**
 * A library file is only created when the backend says it is missing, and only
 * replaced after the user agreed.
 * node --test frontend/src/utils/xmlLibrary.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    createEmptyLibrary,
    libraryErrorText,
    libraryNoticeText,
    openStandaloneLibrary,
    switchToXmlMode,
} from './xmlLibrary.js';

const FILE = 'C:/data/standalone.xml';
const answer = (data) => ({ data });
const exists = () =>
    Object.assign(new Error('Request failed with status code 409'), {
        response: { status: 409, data: { reason: 'file_exists', message: 'exists', file: FILE } },
    });

function backend({ load, create }) {
    const created = [];
    return {
        created,
        load: async () => load(),
        create: async (body) => {
            created.push(body);
            return create ? create(body) : answer({ status: 'success' });
        },
    };
}

test('a good file is opened, nothing is created', async () => {
    const b = backend({ load: () => answer({ status: 'success' }) });
    assert.deepEqual(await openStandaloneLibrary({ ...b, path: 's.xml' }), { created: false });
    assert.deepEqual(b.created, []);
});

test('a missing file is created, without asking to replace anything', async () => {
    const b = backend({ load: () => answer({ status: 'error', reason: 'missing' }) });
    assert.deepEqual(await openStandaloneLibrary({ ...b, path: 's.xml' }), { created: true });
    assert.deepEqual(b.created, [{ path: 's.xml' }]);
});

test('an unreadable file, an unknown answer, a timeout: nothing is created', async () => {
    const unreadable = { status: 'error', reason: 'unreadable', message: 'line 4', file: FILE };
    const loads = [
        () => answer(unreadable),
        () => answer({ status: 'error' }),
        () => answer(undefined),
        () => {
            throw new Error('timeout of 10000ms exceeded');
        },
    ];
    for (const load of loads) {
        const b = backend({ load });
        await assert.rejects(openStandaloneLibrary({ ...b, path: 's.xml' }));
        assert.deepEqual(b.created, []);
    }
    await assert.rejects(
        openStandaloneLibrary({ ...backend({ load: loads[0] }), path: 's.xml' }),
        (err) => err.message.includes('line 4') && err.message.includes(FILE)
    );
});

test('a create that fails behind HTTP 200 is an error', async () => {
    const failed = () => answer({ status: 'error', message: 'disk full' });
    const b = backend({
        load: () => answer({ status: 'error', reason: 'missing' }),
        create: failed,
    });
    await assert.rejects(openStandaloneLibrary({ ...b, path: 's.xml' }), /disk full/);
    await assert.rejects(createEmptyLibrary({ create: b.create, confirm: null }), /disk full/);
});

test('an existing library is replaced only after a yes', async () => {
    const create = (body) => {
        if (!body.replace) throw exists();
        return answer({ status: 'success', backup: 'C:/data/copy.xml' });
    };
    const no = backend({ create });
    assert.deepEqual(await createEmptyLibrary({ create: no.create, confirm: async () => false }), {
        created: false,
        backup: null,
    });
    assert.deepEqual(no.created, [{}]);

    const yes = backend({ create });
    let asked = null;
    const confirm = async (opts) => {
        asked = opts;
        return true;
    };
    assert.deepEqual(await createEmptyLibrary({ create: yes.create, confirm }), {
        created: true,
        backup: 'C:/data/copy.xml',
    });
    assert.ok(asked.message.includes(FILE));
    assert.deepEqual(yes.created, [{}, { replace: true }]);
});

test('other create errors are not taken for an existing file', async () => {
    const b = backend({
        create: () => {
            throw new Error('Network Error');
        },
    });
    await assert.rejects(
        createEmptyLibrary({ create: b.create, confirm: async () => assert.fail('asked') }),
        /Network Error/
    );
});

test('texts name file and copy once', () => {
    assert.equal(
        libraryErrorText(answer({ message: 'broken', file: FILE }), 'x'),
        `broken (${FILE})`
    );
    assert.equal(
        libraryErrorText(answer({ message: `${FILE}: broken`, file: FILE }), 'x'),
        `${FILE}: broken`
    );
    assert.equal(libraryErrorText(undefined, 'fallback'), 'fallback');
    assert.equal(libraryNoticeText({ message: 'Changed.', copy: 'c.xml' }), 'Changed. Copy: c.xml');
    assert.equal(libraryNoticeText({ message: 'Not saved.', copy: null }), 'Not saved.');
});

test('XML mode is chosen without loading a file, and a refusal is an error', async () => {
    const sent = [];
    await switchToXmlMode(async (body) => {
        sent.push(body);
        return answer({ status: 'success', mode: 'xml' });
    });
    assert.deepEqual(sent, [{ mode: 'xml', load: false }]);
    await assert.rejects(
        switchToXmlMode(async () => answer({ status: 'error', mode: 'live' })),
        /did not switch to XML mode/
    );
});

test('the detail of a refused request is shown', () => {
    const err = Object.assign(new Error('Request failed with status code 409'), {
        response: { status: 409, data: { detail: 'mine.xml is not open' } },
    });
    assert.equal(libraryErrorText(err, 'x'), 'mine.xml is not open');
});
