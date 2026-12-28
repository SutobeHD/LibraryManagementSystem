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
    until,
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
import { useTimelineEvents } from './timeline/useTimelineEvents.js';
import {
    arrived,
    cues,
    engine,
    files,
    hold,
    prompts,
    resetStubs,
    toasts,
    waveformLevel,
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
        loadTrack: (title, path = audioOf(title)) =>
            step((daw) =>
                daw.setActiveTrack({ id: path, Title: title, Artist: 'Artist', BPM: 120, path })
            ),
        openProject: (name) =>
            step((daw) => daw.handleOpenProject({ name, filename: `${name}.rbep` })),
        pickFile: (name, content) =>
            step((daw) => daw.handleFileSelect({ target: { files: [{ name, content }] } })),
        save: () => step((daw) => daw.handleSave()),
        // The toolbar's name field
        rename: (name) =>
            hook.current.dispatch({
                type: 'SET_PROJECT',
                payload: renamedProject(hook.current.state.project, name),
            }),
    };
};

/**
 * The name prompt of a save that is on its way. The save gets to it through a
 * dynamic import, which `settle()` does not wait for.
 */
const namePrompt = () => until(() => prompts[0], 'the name prompt');

/** Resolves once the load of `title` waits at its held decode: all it does before that is done. */
const decoding = (title) =>
    until(() => arrived(`audio ${audioOf(title)}`), `the decode of ${title}`);

/** State without what differs between two loads of the same thing: region ids. */
const comparable = ({ regions, ...state }) => ({
    ...state,
    regions: regions.map(({ id: _id, ...region }) => region),
});

// Node has no FileReader; the picked "file" carries its text.
globalThis.FileReader = class {
    readAsText(file) {
        this.onload({ target: { result: file.content } });
    }
};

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
    const prompt = await namePrompt();
    assert.equal(prompt.defaultValue, 'Theirs (2)');
    prompt.answer(null);
    await saving;

    assert.deepEqual(writes, []);
    assert.equal(contentOf('Theirs'), theirs);
});

test('a picked .rbep is saved as a copy in the project folder', async () => {
    putProject('From Rekordbox');
    const taken = contentOf('From Rekordbox');
    const daw = await openEditor();
    await daw.pickFile('From Rekordbox.rbep', FIXTURE.replace('Test Artist', 'Somebody'));
    assert.equal(daw.state.trackMeta.artist, 'Somebody');

    const saving = daw.save();
    const prompt = await namePrompt();
    prompt.answer(prompt.defaultValue);
    await saving;
    assert.deepEqual(writes, [{ name: 'From Rekordbox (2)', overwrite: false }]);
    assert.equal(contentOf('From Rekordbox'), taken);
});

test('a project that opens while Save asks for a name keeps its own file', async () => {
    putProject('Glitch (Edit)');
    putProject('Other', FIXTURE.replace('Test &amp; Wavegro&#223;', 'Other'));
    const daw = await openEditor();
    await daw.loadTrack('Glitch');

    const decoded = hold('audio C:/Music/test.flac');
    const opening = daw.openProject('Other');
    const saving = daw.save();
    const prompt = await namePrompt();
    assert.equal(prompt.defaultValue, 'Glitch (Edit 2)');
    decoded();
    await opening;
    prompt.answer('Glitch (Edit 2)');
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
    await daw.loadTrack('Intro');
    const written = hold('save');
    const saving = daw.save();
    await daw.loadTrack('Intro', 'C:/Music/other/Intro.flac'); // another track, same title
    written();
    await saving;
    assert.deepEqual(daw.state.project, { name: 'Intro (Edit)', filepath: '', dirty: false });

    const first = contentOf('Intro (Edit)');
    const savingSecond = daw.save();
    const prompt = await namePrompt();
    prompt.answer(prompt.defaultValue);
    await savingSecond;
    assert.deepEqual(writes, [
        { name: 'Intro (Edit)', overwrite: false },
        { name: 'Intro (Edit 2)', overwrite: false },
    ]);
    assert.equal(contentOf('Intro (Edit)'), first);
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
    assert.equal(engine.stops, 1, 'opening a project stops what plays too');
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

/** A cue as GET /api/track/{id}/cues sends it. */
const rbCue = (Num, InMsec, extra) => ({
    Num,
    InMsec,
    OutMsec: -1,
    Type: 0,
    Comment: '',
    ...extra,
});

test('a library track opens with its Rekordbox cues, as one unchanged project', async () => {
    cues.set(audioOf('Aaa'), [
        rbCue(-1, 12000),
        rbCue(1, 8000, { Type: 4, OutMsec: 10000, Comment: 'Loop' }),
        rbCue(0, 500),
        rbCue(-1, 4000, { Comment: 'Drop' }),
    ]);
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const { hotCues, memoryCues, loops, isDirty, project, undoStack } = daw.state;
    assert.deepEqual(
        hotCues.slice(0, 3).map((cue) => cue && [cue.name, cue.time]),
        [['A', 0.5], ['Loop', 8], null]
    );
    assert.deepEqual(
        memoryCues.map((cue) => [cue.name, cue.time]),
        [
            ['Drop', 4],
            ['Memory', 12],
        ]
    );
    assert.deepEqual(loops, []);
    assert.equal(isDirty ?? project.dirty, false);
    assert.equal(undoStack.length, 0);
    assert.equal([...toasts.values()].filter(({ type }) => type === 'error').length, 0);
});

test('a track whose cues cannot be read opens without them, with one message', async () => {
    cues.set(audioOf('Aaa'), new Error('Request failed with status code 500'));
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    assert.equal(daw.state.sourceBuffer.path, audioOf('Aaa'));
    assert.deepEqual(daw.state.memoryCues, []);
    assert.deepEqual(
        [...toasts.values()].filter(({ type }) => type === 'error').map(({ message }) => message),
        ['Could not load the cues of this track']
    );
});

test('late cues of the track before are dropped', async () => {
    cues.set(audioOf('Aaa'), [rbCue(0, 1000)]);
    cues.set(audioOf('Bbb'), [rbCue(0, 2000)]);
    const daw = await openEditor();
    const release = hold(`cues ${audioOf('Aaa')}`);
    await daw.loadTrack('Aaa');
    await until(() => arrived(`cues ${audioOf('Aaa')}`), 'the cue request of Aaa');
    await daw.loadTrack('Bbb');
    release();
    await settle();
    assert.equal(daw.state.sourceBuffer.path, audioOf('Bbb'));
    assert.equal(daw.state.hotCues[0].time, 2);
});

test('a project keeps the cues of its file, not those of the library', async () => {
    putProject('Mine');
    const own = parseRbep(FIXTURE).tracks[0].song;
    for (const id of [own.uuid, own.path, audioOf(own.title)]) cues.set(id, [rbCue(7, 9000)]);
    const daw = await openEditor();
    await daw.openProject('Mine');
    assert.equal(daw.state.hotCues[7], null);
});

test('on a cue flag: right-click deletes a memory cue, a click moves nothing, a drag does', async () => {
    cues.set(audioOf('Aaa'), [rbCue(-1, 4100), rbCue(0, 8100)]);
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const canvas = { getBoundingClientRect: () => ({ left: 0, top: 0 }), style: {} };
    const ds = { current: {} };
    const { current: on } = renderHook(() =>
        useTimelineEvents({
            dispatch: ({ type, payload }) => daw.dispatch(type, payload),
            canvasRef: { current: canvas },
            ds,
        })
    );
    const [HOT_FLAG, MEMORY_FLAG] = [5, 27]; // y: in the ruler, just below it
    const mouse = async (sec, clientY, button, moveSec = sec) => {
        const { hotCues, memoryCues } = daw.state;
        Object.assign(ds.current, { hotCues, memoryCues, regions: [], zoom: 100, scrollX: 0 });
        Object.assign(ds.current, {
            snapEnabled: true,
            snapDivision: '1/4',
            bpm: 120,
            firstBeatSec: 0,
            totalDuration: 30,
        });
        const at = (time) => ({ clientX: time * 100, clientY, button, preventDefault() {} });
        on.onMouseDown(at(sec));
        if (moveSec !== sec) on.onMouseMove(at(moveSec));
        on.onMouseUp(at(moveSec));
        await settle();
    };
    await mouse(8.1, HOT_FLAG, 0);
    assert.equal(daw.state.hotCues[0].time, 8.1, 'a click would snap the cue to the grid');
    assert.equal(daw.state.undoStack.length, 0);

    await mouse(8.1, HOT_FLAG, 0, 10.05);
    assert.equal(daw.state.hotCues[0].time, 10);
    daw.dispatch('UNDO');
    assert.equal(daw.state.hotCues[0].time, 8.1);

    await mouse(8.1, HOT_FLAG, 2);
    assert.equal(daw.state.hotCues[0].time, 8.1, 'a hot cue is deleted on its pad');
    await mouse(4.1, MEMORY_FLAG, 2);
    assert.deepEqual(daw.state.memoryCues, []);
    daw.dispatch('UNDO');
    assert.equal(daw.state.memoryCues[0].time, 4.1);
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

test('a load that fails after a newer one is open says nothing', async () => {
    const daw = await openEditor();
    const missing = hold(`audio ${audioOf('Aaa')}`);
    engine.missing.add(audioOf('Aaa'));
    await daw.loadTrack('Aaa');
    await daw.loadTrack('Bbb');
    missing();
    await settle();

    assert.deepEqual([...toasts.values()], [{ type: 'success', message: 'Track loaded' }]);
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
            await decoding('Aaa');
            start[newer](daw, 'Bbb');
            await decoding('Bbb');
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

    const level = waveformLevel(audioOf('Bbb'));
    assert.deepEqual(daw.state.bandPeaks.low, [{ min: -level, max: level }]);
    assert.deepEqual(daw.state.fallbackPeaks, [{ path: audioOf('Bbb') }]);
});
