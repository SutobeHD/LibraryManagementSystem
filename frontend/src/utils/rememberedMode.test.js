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

// The App as the boot sees it: the mode on screen, the modes it was told to
// open, and a backend that answers once the test says so.
function fakeBoot(settings) {
    const app = { mode: 'choice', opened: [] };
    let backendUp = null;
    const deps = {
        waitForBackend: () =>
            new Promise((resolve) => {
                backendUp = () => resolve(true);
            }),
        readSettings: async () => settings,
        currentMode: () => app.mode,
        open: (mode) => {
            app.opened.push(mode);
            app.mode = mode === 'xml' ? 'xml-submode' : mode;
        },
    };
    return { app, deps, backendUp: () => backendUp() };
}

test('nobody picked: the remembered mode opens once the backend answers', async () => {
    const { app, deps, backendUp } = fakeBoot(remembered('live'));
    const boot = openRememberedMode(deps);
    await Promise.resolve();
    assert.deepEqual(app.opened, [], 'nothing opens before the backend answers');
    backendUp();
    assert.equal(await boot, 'live');
    assert.deepEqual(app.opened, ['live']);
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
