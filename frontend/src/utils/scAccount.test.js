/**
 * node --test frontend/src/utils/scAccount.test.js
 *
 * The chip against the real api.js: frontend/src/api/scLoginOnClick.test.js
 */

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createScAccount } from './scAccount.js';

const fail = async () => {
    throw new Error('429');
};
const shown = ({ status, user }) => [status, user?.username ?? null];

function setup(signIn) {
    const deps = { me: async () => ({ username: 'lmstest' }), failures: [], signIns: 0 };
    const account = createScAccount({
        fetchUser: () => deps.me(),
        signIn: () => {
            deps.signIns++;
            return signIn();
        },
        onSignedIn: () => (deps.reloaded = account.changed()),
        onSignInFailed: (err) => deps.failures.push(err),
    });
    return { account, deps };
}

test('a second click while the login runs does nothing; then the account is read', async () => {
    let finish;
    const { account, deps } = setup(() => new Promise((resolve) => (finish = resolve)));
    account.expired();
    const first = account.logIn();
    await account.logIn();
    assert.equal(deps.signIns, 1);
    assert.equal(account.getState().loggingIn, true);
    finish();
    await first;
    await deps.reloaded;
    assert.equal(account.getState().loggingIn, false);
    assert.deepEqual(shown(account.getState()), ['signed-in', 'lmstest']);
});

test('a failed login reports why, keeps the state and can be tried again', async () => {
    const { account, deps } = setup(() => Promise.reject('closed'));
    account.expired();
    await account.logIn();
    await account.logIn();
    assert.deepEqual(deps.failures, ['closed', 'closed']);
    assert.equal(deps.reloaded, undefined);
    assert.deepEqual(account.getState(), { status: 'signed-out', user: null, loggingIn: false });
});

test('a busy SoundCloud does not bring an expired login back, a new login ends it', async () => {
    const { account, deps } = setup();
    await account.load();
    account.expired();
    deps.me = fail;
    await account.load();
    assert.deepEqual(shown(account.getState()), ['login-expired', null]);
    await account.changed();
    assert.deepEqual(shown(account.getState()), ['unavailable', null]);
});

test('a login counts as known also when the account could not be read', async () => {
    const { account, deps } = setup();
    account.expired();
    assert.equal(account.getState().status, 'signed-out');
    deps.me = fail;
    await account.changed();
    assert.deepEqual(shown(account.getState()), ['unavailable', null]);
    account.expired();
    assert.deepEqual(shown(account.getState()), ['login-expired', null]);
});

test('only the newest load counts, and listeners hear each change', async () => {
    const { account, deps } = setup();
    let heard = 0;
    const unsubscribe = account.subscribe(() => heard++);
    let answerOld;
    deps.me = () => new Promise((resolve) => (answerOld = resolve));
    const old = account.load();
    deps.me = async () => ({ username: 'new' });
    await account.load();
    answerOld({ username: 'old' });
    await old;
    assert.deepEqual(shown(account.getState()), ['signed-in', 'new']);
    assert.equal(heard, 1);
    unsubscribe();
    account.expired();
    assert.equal(heard, 1);
});
