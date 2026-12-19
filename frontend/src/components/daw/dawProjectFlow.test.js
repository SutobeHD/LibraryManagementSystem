/**
 * Load, rename and save in the DAW: the real useDawProject + useTrackLoader + dawReducer +
 * .rbep serialiser, wired as in DjEditDaw. Only React, audio, HTTP, prompt and toasts are
 * stand-ins (`dawProjectFlow.test.stubs.mjs`).
 *
 *   node --import ./frontend/src/components/daw/dawProjectFlow.test.resolver.mjs \
 *        --test frontend/src/components/daw/dawProjectFlow.test.js
 *
 * Two rules: a save never writes over a file that holds something else, and what is loaded
 * carries nothing of what was in the editor before it.
 */
import { beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';

import {
    renderHook,
    settle,
    useCallback,
    useRef,
    useState,
} from '../artistHub/useArtistCatalogue.test.fake-react.mjs';
import { createInitialState, dawReducer } from '../../audio/DawState.js';
import { parseRbep } from '../../audio/RbepSerializer.js';
import { FIXTURE } from '../../audio/RbepSerializer.test.fixture.mjs';
import { renamedProject } from './projectSave.js';
import useDawProject from './useDawProject.js';
import useTrackLoader from './useTrackLoader.js';
import {
    engine,
    files,
    hold,
    prompts,
    resetStubs,
    toasts,
    writes,
} from './dawProjectFlow.test.stubs.mjs';

const useDaw = () => {
    const [state, setState] = useState(() => createInitialState());
    const dispatch = useCallback((action) => setState((s) => dawReducer(s, action)), []);
    const [activeTrack, setActiveTrack] = useState(null);
    const { skipNextAutoLoad, loads, ...project } = useDawProject({
        state,
        dispatch,
        setActiveTrack,
    });
    const hasInitialized = useRef(false);
    useTrackLoader({ activeTrack, dispatch, skipNextAutoLoad, loads, hasInitialized });
    return { state, dispatch, setActiveTrack, ...project };
};

const audioOf = (title) => `C:/Music/${title}.flac`;
const putProject = (name, content = FIXTURE) =>
    files.set(name.toLowerCase(), { name, content: content.replace(/\n/g, '\r\n') });
const contentOf = (name) => files.get(name.toLowerCase()).content;
const titleIn = (name) => parseRbep(contentOf(name)).tracks[0].song.title;

/** The editor with what the user does in it; every step waits until the hooks are idle. */
const openEditor = async () => {
    const hook = renderHook(useDaw);
    const step = async (action) => {
        const result = await action(hook.current);
        await settle();
        return result;
    };
    await settle();
    return {
        get state() {
            return hook.current.state;
        },
        dispatch: (type, payload) => hook.current.dispatch({ type, payload }),
        loadTrack: (title) =>
            step((daw) => {
                const path = audioOf(title);
                daw.setActiveTrack({ id: title, Title: title, Artist: 'Artist', BPM: 120, path });
            }),
        openProject: (name) =>
            step((daw) => daw.handleOpenProject({ name, filename: `${name}.rbep` })),
        save: () => step((daw) => daw.handleSave()),
        // The toolbar's name field
        rename: (name) =>
            hook.current.dispatch({
                type: 'SET_PROJECT',
                payload: renamedProject(hook.current.state.project, name),
            }),
    };
};

/** State without what differs between two loads of the same thing: region ids. */
const comparable = ({ regions, ...state }) => ({
    ...state,
    regions: regions.map(({ id: _id, ...region }) => region),
});

beforeEach(resetStubs);

test('a renamed project is saved as a new file, the one under the old name stays', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    await daw.save();
    const first = contentOf('Aaa (Edit)');

    daw.dispatch('SPLIT_REGION_AT', { regionId: daw.state.regions[0].id, splitTime: 10 });
    daw.rename('Long version');
    await daw.save();

    assert.equal(contentOf('Aaa (Edit)'), first);
    assert.equal(parseRbep(contentOf('Long version')).tracks[0].regions.length, 2);
    assert.deepEqual(daw.state.project, {
        name: 'Long version',
        filepath: 'Long version.rbep',
        dirty: false,
    });
    await daw.save();
    assert.deepEqual(writes, [
        { name: 'Aaa (Edit)', overwrite: false },
        { name: 'Long version', overwrite: false },
        { name: 'Long version', overwrite: true },
    ]);
});

test('a project renamed to the name of another one does not replace it', async () => {
    putProject('Mine');
    putProject('Theirs', FIXTURE.replace('Test Artist', 'Somebody'));
    const theirs = contentOf('Theirs');
    const daw = await openEditor();
    await daw.openProject('Mine');

    daw.rename('Theirs');
    const saving = daw.save();
    await settle();
    assert.equal(prompts[0].defaultValue, 'Theirs (2)');
    prompts[0].answer(null);
    await saving;

    assert.deepEqual(writes, []);
    assert.equal(contentOf('Theirs'), theirs);
});

test('a project that opens while Save asks for a name keeps its own file', async () => {
    putProject('Glitch (Edit)');
    putProject('Other', FIXTURE.replace('Test &amp; Wavegro&#223;', 'Other'));
    const daw = await openEditor();
    await daw.loadTrack('Glitch');

    const decoded = hold('audio C:/Music/test.flac');
    const opening = daw.openProject('Other');
    const saving = daw.save();
    await settle();
    assert.equal(prompts[0].defaultValue, 'Glitch (Edit 2)');
    decoded();
    await opening;
    prompts[0].answer('Glitch (Edit 2)');
    await saving;

    assert.equal(daw.state.project.name, 'Other');
    assert.equal(daw.state.project.filepath, 'Other.rbep');
    await daw.save();
    assert.deepEqual(writes, [
        { name: 'Glitch (Edit 2)', overwrite: false },
        { name: 'Other', overwrite: true },
    ]);
    assert.equal(titleIn('Glitch (Edit 2)'), 'Glitch');
});

test('a track loaded while a save is on its way does not get the saved file', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const written = hold('save');
    const saving = daw.save();
    await daw.loadTrack('Bbb');
    written();
    await saving;

    assert.deepEqual(daw.state.project, { name: 'Bbb (Edit)', filepath: '', dirty: false });
    await daw.save();
    assert.deepEqual(writes, [
        { name: 'Aaa (Edit)', overwrite: false },
        { name: 'Bbb (Edit)', overwrite: false },
    ]);
    assert.equal(titleIn('Aaa (Edit)'), 'Aaa');
});

test('a rename made while a save is on its way is kept', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const written = hold('save');
    const saving = daw.save();
    daw.rename('Long version');
    written();
    await saving;

    assert.deepEqual(daw.state.project, { name: 'Long version', filepath: '', dirty: true });
});

test('an edit made while a save is on its way stays marked as unsaved', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const written = hold('save');
    const saving = daw.save();
    daw.dispatch('ADD_MEMORY_CUE', { name: 'Drop', time: 8 });
    written();
    await saving;

    assert.deepEqual(daw.state.project, {
        name: 'Aaa (Edit)',
        filepath: 'Aaa (Edit).rbep',
        dirty: true,
    });
    await daw.save();
    assert.equal(daw.state.project.dirty, false);
});

test('a library track carries nothing of the project that was open before it', async () => {
    putProject('Before'); // volume 0.75 over the whole edit
    const daw = await openEditor();
    await daw.openProject('Before');
    assert.equal(daw.state.volumeData.length, 1);
    daw.dispatch('PUSH_UNDO', 'Edit');
    daw.dispatch('SET_HOT_CUE', { index: 0, cue: { name: 'A', time: 4 } });
    daw.dispatch('ADD_MEMORY_CUE', { name: 'Drop', time: 8 });
    daw.dispatch('ADD_LOOP', { name: 'Loop 1', startTime: 4, endTime: 6, active: true });
    daw.dispatch('SET_ACTIVE_LOOP', 0);
    daw.dispatch('SET_LOOP_RANGE', { start: 4, end: 6 });
    daw.dispatch('SHIFT_GRID', 0.03);
    daw.dispatch('SELECT_REGION', daw.state.regions[1].id);
    daw.dispatch('COPY_SELECTION');
    daw.dispatch('SET_PLAYHEAD', 25);
    daw.dispatch('SET_PLAYING', true);
    daw.dispatch('SET_ZOOM', 250);
    daw.dispatch('SET_SNAP_DIVISION', '1/16');
    const stops = engine.stops;

    await daw.loadTrack('Bbb');
    const stopped = engine.stops - stops;
    const untouched = await openEditor();
    await untouched.loadTrack('Bbb');
    assert.deepEqual(comparable(daw.state), {
        ...comparable(untouched.state),
        zoom: 250, // how the user looks at it, not part of the project
        snapDivision: '1/16',
    });
    assert.equal(stopped, 1, 'the audio of the old project would play on');

    await daw.save();
    const [saved] = parseRbep(contentOf('Bbb (Edit)')).tracks;
    assert.deepEqual(
        saved.volume.map((v) => v.vol),
        [1]
    );
    assert.deepEqual(saved.cuePoints, []);
    assert.notEqual(saved.song.uuid, parseRbep(FIXTURE).tracks[0].song.uuid);
});

test('while the next track loads, Save still saves the project on screen', async () => {
    putProject('Other');
    const before = contentOf('Other');
    const daw = await openEditor();
    await daw.openProject('Other');

    const decoded = hold(`audio ${audioOf('Bbb')}`);
    await daw.loadTrack('Bbb');
    await daw.save();
    assert.deepEqual(writes, [{ name: 'Other', overwrite: true }]);
    assert.equal(contentOf('Other'), before);

    decoded();
    await settle();
    assert.equal(daw.state.trackMeta.title, 'Bbb');
});

test('Save writes nothing before the first track is there', async () => {
    const daw = await openEditor();
    const decoded = hold(`audio ${audioOf('Aaa')}`);
    await daw.loadTrack('Aaa');
    const saving = daw.save();
    await settle();
    assert.equal(prompts.length, 0, 'it would save an empty project under the typed name');
    await saving;
    decoded();
    await settle();

    assert.deepEqual(writes, []);
    assert.equal(daw.state.project.name, 'Aaa (Edit)');
});

test('a track that cannot be loaded leaves the editor as it was', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const before = daw.state;
    engine.missing.add(audioOf('Bbb'));
    await daw.loadTrack('Bbb');

    assert.equal(daw.state, before);
    assert.deepEqual([...toasts.values()].at(-1), {
        type: 'error',
        message: 'Failed to load: Failed to fetch audio: 404 Not Found',
    });
});

// The editor is busy for seconds while audio decodes, and the list stays clickable.
const start = {
    track: (daw, title) => daw.loadTrack(title),
    project: (daw, title) => daw.openProject(title),
};
for (const [older, newer] of [
    ['track', 'track'],
    ['track', 'project'],
    ['project', 'track'],
    ['project', 'project'],
]) {
    for (const [order, first, last] of [
        ['older', 'Aaa', 'Bbb'],
        ['newer', 'Bbb', 'Aaa'],
    ]) {
        test(`${older}, then ${newer} (${order} one decodes first): the newer one is open, whole`, async () => {
            for (const title of ['Aaa', 'Bbb']) {
                putProject(title, FIXTURE.replace('C:/Music/test.flac', audioOf(title)));
            }
            const expected = await openEditor();
            await start[newer](expected, 'Bbb');

            const daw = await openEditor();
            const decoded = {
                Aaa: hold(`audio ${audioOf('Aaa')}`),
                Bbb: hold(`audio ${audioOf('Bbb')}`),
            };
            start[older](daw, 'Aaa');
            await settle();
            start[newer](daw, 'Bbb');
            await settle();
            decoded[first]();
            await settle();
            decoded[last]();
            await settle();

            assert.deepEqual(comparable(daw.state), comparable(expected.state));
            assert.deepEqual(
                [...toasts.values()].filter(({ type }) => type === 'loading'),
                [],
                'a loading toast never goes away on its own'
            );
        });
    }
}

test('late waveform peaks of the track before are dropped', async () => {
    const daw = await openEditor();
    const analysed = hold(`peaks ${audioOf('Aaa')}`);
    await daw.loadTrack('Aaa');
    await daw.loadTrack('Bbb');
    analysed();
    await settle();

    assert.equal(daw.state.bandPeaks.path, audioOf('Bbb'));
    assert.deepEqual(daw.state.fallbackPeaks, [{ path: audioOf('Bbb') }]);
});
