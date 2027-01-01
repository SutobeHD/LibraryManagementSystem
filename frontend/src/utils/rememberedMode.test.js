/**
 * Boot auto-open of the remembered library mode. A mode the user picked while
 * the backend was starting must stand: opening the remembered one on top
 * reloaded the library and could leave the loading overlay up for good.
 * node --test frontend/src/utils/rememberedMode.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import { openRememberedMode, rememberedModeToOpen } from './rememberedMode.js';

const remembered = (mode) => ({ remember_lib_mode: true, last_lib_mode: mode });

// The App as the boot sees it: the mode set, whether the start screen is still
// up, the modes it was told to open, what it showed at each step, and a backend
// that answers (or not in time) once the test says so.
function fakeBoot(settings) {
    const app = { mode: 'choice', bootPending: true, opened: [], decided: 0, shown: [] };
    // Same rule as the render in main.jsx.
    const show = () =>
        app.shown.push(app.mode !== 'choice' ? app.mode : app.bootPending ? 'start' : 'select');
    let answer = null;
    show();
    const deps = {
        waitForBackend: () =>
            new Promise((resolve) => {
                answer = resolve;
            }),
        readSettings: async () => settings,
        currentMode: () => app.mode,
        open: (mode) => {
            app.opened.push(mode);
            app.mode = mode === 'xml' ? 'xml-submode' : mode;
            show();
        },
        onDecided: () => {
            app.decided += 1;
            app.bootPending = false;
            show();
        },
    };
    // The start screen's button.
    const escape = () => {
        app.bootPending = false;
        show();
    };
    return {
        app,
        deps,
        escape,
        backendUp: () => answer(true),
        backendTimedOut: () => answer(false),
    };
}

test('nobody picked: the remembered mode opens once the backend answers', async () => {
    const { app, deps, backendUp } = fakeBoot(remembered('live'));
    const boot = openRememberedMode(deps);
    await Promise.resolve();
    assert.deepEqual(app.opened, [], 'nothing opens before the backend answers');
    backendUp();
    assert.equal(await boot, 'live');
    assert.deepEqual(app.opened, ['live']);
    assert.equal(app.decided, 1);
    assert.deepEqual(app.shown, ['start', 'live', 'live'], 'the mode screen never shows');
});

test('no remembered mode: start screen, then the mode screen', async () => {
    for (const settings of [
        { remember_lib_mode: false, last_lib_mode: 'live' },
        remembered(''),
        undefined,
    ]) {
        const { app, deps, backendUp } = fakeBoot(settings);
        const boot = openRememberedMode(deps);
        await Promise.resolve();
        assert.equal(app.decided, 0, 'undecided before the backend answers');
        backendUp();
        assert.equal(await boot, null);
        assert.deepEqual(app.opened, []);
        assert.equal(app.decided, 1);
        assert.deepEqual(app.shown, ['start', 'select']);
    }
});

test('backend not up in time: the mode screen, without a settings read', async () => {
    const { app, deps, backendTimedOut } = fakeBoot(remembered('live'));
    let reads = 0;
    const boot = openRememberedMode({
        ...deps,
        readSettings: async () => {
            reads += 1;
            return remembered('live');
        },
    });
    backendTimedOut();
    assert.equal(await boot, null);
    assert.equal(reads, 0);
    assert.equal(app.decided, 1);
    assert.deepEqual(app.shown, ['start', 'select']);
});

test('settings read fails: the mode screen, and the caller gets the error', async () => {
    const { app, deps, backendUp } = fakeBoot();
    const boot = openRememberedMode({
        ...deps,
        readSettings: async () => {
            throw new Error('500');
        },
    });
    backendUp();
    await assert.rejects(boot, /500/);
    assert.deepEqual(app.opened, []);
    assert.equal(app.decided, 1);
    assert.deepEqual(app.shown, ['start', 'select']);
});

test('start screen left by its button before the backend answers', async () => {
    // A mode picked there stands.
    const picked = fakeBoot(remembered('live'));
    const boot = openRememberedMode(picked.deps);
    picked.escape();
    assert.deepEqual(picked.app.shown, ['start', 'select']);
    picked.app.mode = 'xml-submode';
    picked.backendUp();
    assert.equal(await boot, null);
    assert.deepEqual(picked.app.opened, []);
    assert.equal(picked.app.mode, 'xml-submode');

    // Nothing picked yet: the remembered mode still opens, exactly once.
    const waiting = fakeBoot(remembered('live'));
    const boot2 = openRememberedMode(waiting.deps);
    waiting.escape();
    waiting.backendUp();
    assert.equal(await boot2, 'live');
    assert.deepEqual(waiting.app.opened, ['live']);
});

test('a mode picked on the mode screen while the backend started stands', async () => {
    const cases = [
        ['live', 'live'],
        ['live', 'xml'],
        ['xml-submode', 'live'],
        ['xml', 'live'],
    ];
    for (const [picked, rememberedMode] of cases) {
        const { app, deps, backendUp } = fakeBoot(remembered(rememberedMode));
        const boot = openRememberedMode(deps);
        app.mode = picked;
        backendUp();
        assert.equal(await boot, null, `picked ${picked}, remembered ${rememberedMode}`);
        assert.deepEqual(app.opened, []);
        assert.equal(app.mode, picked);
    }
});

test('a pick while the settings are read stands too', async () => {
    const app = { mode: 'choice', opened: [] };
    const got = await openRememberedMode({
        waitForBackend: async () => true,
        readSettings: async () => {
            app.mode = 'live';
            return remembered('xml');
        },
        currentMode: () => app.mode,
        open: (mode) => app.opened.push(mode),
        onDecided: () => {},
    });
    assert.equal(got, null);
    assert.deepEqual(app.opened, []);
});

test('only a remembered mode opens', () => {
    assert.equal(rememberedModeToOpen('choice', remembered('xml')), 'xml');
    assert.equal(rememberedModeToOpen('choice', remembered('live')), 'live');
    assert.equal(
        rememberedModeToOpen('choice', { remember_lib_mode: false, last_lib_mode: 'live' }),
        null
    );
    assert.equal(rememberedModeToOpen('choice', remembered('')), null);
    assert.equal(rememberedModeToOpen('choice', undefined), null);
});
