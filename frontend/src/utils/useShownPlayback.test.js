// node --test frontend/src/utils/useShownPlayback.test.js
import assert from 'node:assert/strict';
import test from 'node:test';

import { flushSync, mountHook, settle } from './reactHook.test.helper.mjs';
import useShownPlayback from './useShownPlayback.js';

const usePlaybackUnderTest = ({ active }) => useShownPlayback(active);
const plays = (hook) => hook.current[0];
const SHOWN = { active: true };
const HIDDEN = { active: false };

const mount = async (t, props = SHOWN) => {
    const hook = mountHook(usePlaybackUnderTest, props);
    t.after(hook.unmount);
    await settle();
    return hook;
};

test('leaving the tab pauses, and coming back does not start again', async (t) => {
    const hook = await mount(t);
    assert.equal(plays(hook), true);
    hook.render(HIDDEN);
    await settle();
    assert.equal(plays(hook), false);
    hook.render(SHOWN);
    await settle();
    assert.equal(plays(hook), false);
    hook.current[1](true);
    await settle();
    assert.equal(plays(hook), true);
    hook.current[1](false);
    await settle();
    assert.equal(plays(hook), false);
});

test('a view that is mounted hidden is paused when it is shown', async (t) => {
    const hook = await mount(t, HIDDEN);
    assert.equal(plays(hook), false);
    hook.render(SHOWN);
    await settle();
    assert.equal(plays(hook), false);
});

// `play` is the setter call of a "Save & Next" that ends around the tab change.
const ORDERS = {
    'play after the tab was left': async ({ play, hide }) => {
        hide();
        await settle();
        play();
    },
    'play, then hide in one update': ({ play, hide }) => {
        play();
        hide();
    },
    'hide, then play in one update': ({ play, hide }) => {
        hide();
        play();
    },
    // A click renders at once; the save's answer comes before React's next pass.
    'play right after the click that hides': ({ play, hide }) => {
        flushSync(hide);
        play();
    },
    'play right before the click that hides': ({ play, hide }) => {
        play();
        flushSync(hide);
    },
    'play in the update that shows the view again': async ({ play, hide, show }) => {
        hide();
        await settle();
        play();
        show();
    },
    'play, hide and show before the next pass': ({ play, hide, show }) => {
        play();
        flushSync(hide);
        flushSync(show);
    },
};

for (const [name, order] of Object.entries(ORDERS)) {
    for (const before of [true, false]) {
        test(`${name} (${before ? 'playing' : 'paused'} before): paused on return`, async (t) => {
            const hook = await mount(t);
            hook.current[1](before);
            await settle();
            await order({
                play: () => hook.current[1](true),
                hide: () => hook.render(HIDDEN),
                show: () => hook.render(SHOWN),
            });
            await settle();
            assert.equal(plays(hook), false);
            hook.render(SHOWN);
            await settle();
            assert.equal(plays(hook), false);
        });
    }
}
