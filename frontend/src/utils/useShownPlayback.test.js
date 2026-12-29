// node --test frontend/src/utils/useShownPlayback.test.js
import assert from 'node:assert/strict';
import { register } from 'node:module';
import test from 'node:test';

// `react` becomes the small hooks runtime of the artist catalogue test.
register(
    new URL('../components/artistHub/useArtistCatalogue.test.resolver-impl.mjs', import.meta.url)
);
const { default: useShownPlayback } = await import('./useShownPlayback.js');
const { renderHook } =
    await import('../components/artistHub/useArtistCatalogue.test.fake-react.mjs');

const usePlaybackUnderTest = ({ active }) => useShownPlayback(active);
const mount = (active) => renderHook(usePlaybackUnderTest, { active });
const plays = (hook) => hook.current[0];

test('leaving the tab pauses, and coming back does not start again', () => {
    const hook = mount(true);
    assert.equal(plays(hook), true);
    hook.rerender({ active: false });
    assert.equal(plays(hook), false);
    hook.rerender({ active: true });
    assert.equal(plays(hook), false);
    hook.current[1](true);
    assert.equal(plays(hook), true);
});

test('a track that is loaded while the view is hidden does not start', () => {
    const hook = mount(true);
    hook.rerender({ active: false });
    hook.current[1](true); // "Save & Next" ended after the tab was left
    assert.equal(plays(hook), false);
    hook.rerender({ active: true });
    assert.equal(plays(hook), false);
});
