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
    useEffect,
    useRef,
    useState,
} from '../artistHub/useArtistCatalogue.test.fake-react.mjs';
import { createInitialState, dawReducer } from '../../audio/DawState.js';
import { parseRbep } from '../../audio/RbepSerializer.js';
import { FIXTURE } from '../../audio/RbepSerializer.test.fixture.mjs';
import { announceLibraryTracksChanged } from '../../utils/libraryEvents.js';
import useLibraryTrack from '../../utils/useLibraryTrack.js';
import { renamedProject } from './projectSave.js';
import useBrowserTracks from './useBrowserTracks.js';
import useDawProject from './useDawProject.js';
import useOpenTrackRefresh from './useOpenTrackRefresh.js';
import useTrackLoader from './useTrackLoader.js';
import { useTimelineEvents } from './timeline/useTimelineEvents.js';
import {
    arrived,
    cues as cueRoute,
    engine,
    files,
    hold,
    library,
    prompts,
    questions,
    resetStubs,
    toasts,
    waveformLevel,
    writes,
} from './dawProjectFlow.test.stubs.mjs';

const LIBRARY = { loaded: true, mode: 'live', path: '/db/master.db', replaced: 0 };

// `view`: whether the Studio is visible, and the row picked in another view (main.jsx).
const useDaw = () => {
    const [state, setState] = useState(() => createInitialState());
    const dispatch = useCallback((action) => setState((s) => dawReducer(s, action)), []);
    const [activeTrack, setActiveTrack] = useState(null);
    const [active, setActive] = useState(true);
    const [row, setRow, dropRow, droppedPicks] = useLibraryTrack(LIBRARY);
    const { skipNextAutoLoad, loads, mayReplace, keepOpenTrack, ...project } = useDawProject({
        state,
        dispatch,
        setActiveTrack,
        active,
        droppedPicks,
    });
    useEffect(() => {
        if (row) {
            project.pickTrack(row).then(() => setRow((picked) => (picked === row ? null : picked)));
        }
    }, [row]);
    useOpenTrackRefresh({ trackMeta: state.trackMeta, dispatch, activeTrack, setActiveTrack });
    const hasInitialized = useRef(false);
    useTrackLoader({
        activeTrack,
        dispatch,
        skipNextAutoLoad,
        loads,
        mayReplace,
        keepOpenTrack,
        hasInitialized,
    });
    return { state, activeTrack, dispatch, setActive, setRow, dropRow, ...project };
};

const audioOf = (title) => `C:/Music/${title}.flac`;
const putProject = (name, content = FIXTURE) =>
    files.set(name.toLowerCase(), { name, content: content.replace(/\n/g, '\r\n') });
const contentOf = (name) => files.get(name.toLowerCase()).content;
const titleIn = (name) => parseRbep(contentOf(name)).tracks[0].song.title;

const trackRow = (title, path = audioOf(title)) => ({
    id: path,
    Title: title,
    Artist: 'Artist',
    BPM: 120,
    path,
});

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
        // DawLayout shows the timeline with one, "No Project Loaded" without
        get activeTrack() {
            return hook.current.activeTrack;
        },
        dispatch: (type, payload) => hook.current.dispatch({ type, payload }),
        // Double click in the DAW browser
        loadTrack: (title, path = audioOf(title)) =>
            step((daw) => daw.pickTrack(trackRow(title, path), { reload: true })),
        // Row click in the library view; the list hands out the same object every time
        clickRow: (row) => step((daw) => daw.setRow(row)),
        // "Unload library" went through, or another library is open
        unload: () => step((daw) => daw.dropRow()),
        show: (active) => step((daw) => daw.setActive(active)),
        get asking() {
            return hook.current.asking;
        },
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

// The library events travel over `window`.
globalThis.window = new EventTarget();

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

    const loading = daw.loadTrack('Bbb');
    await answer('discard');
    await loading;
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
    cueRoute.set(audioOf('Aaa'), [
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
    cueRoute.set(audioOf('Aaa'), new Error('Request failed with status code 500'));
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
    cueRoute.set(audioOf('Aaa'), [rbCue(0, 1000)]);
    cueRoute.set(audioOf('Bbb'), [rbCue(0, 2000)]);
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
    for (const id of [own.uuid, own.path, audioOf(own.title)]) cueRoute.set(id, [rbCue(7, 9000)]);
    const daw = await openEditor();
    await daw.openProject('Mine');
    assert.equal(daw.state.hotCues[7], null);
});

test('on a cue flag: right-click deletes a memory cue, a click moves nothing, a drag does', async () => {
    cueRoute.set(audioOf('Aaa'), [rbCue(-1, 4100), rbCue(0, 8100)]);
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

// ── Unsaved edits ──────────────────────────────────────────────────────────

const other = FIXTURE.replace('C:/Music/test.flac', audioOf('Bbb'));
/** Every way another track or project gets into the editor; none is awaited, a dialog may open. */
const waysIn = {
    'library row': (daw) => daw.clickRow(trackRow('Bbb')),
    'DAW browser track': (daw) => daw.loadTrack('Bbb'),
    'project from the list': (daw) => daw.openProject('Other'),
    'project file': (daw) => daw.pickFile('Other.rbep', other),
};

/** 'Aaa' with a hot cue that is in no file. */
const openEdited = async () => {
    putProject('Other', other);
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    addCue(daw);
    return daw;
};
const addCue = (daw, index = 0) =>
    daw.dispatch('SET_HOT_CUE', { index, cue: { name: 'A', time: 4 + index } });
const openFile = (daw) => daw.state.trackMeta.filepath;
const cues = (daw) => daw.state.hotCues.filter(Boolean).length;
const question = (n = 1) => until(() => questions[n - 1], `question ${n}`);
const answer = async (value, n = 1) => {
    (await question(n)).answer(value);
    await settle();
};
const isOpen = (daw, title) => until(() => openFile(daw) === audioOf(title), `${title} open`);
const noLoadingToast = () =>
    assert.deepEqual(
        [...toasts.values()].filter(({ type }) => type === 'loading'),
        []
    );

for (const [way, load] of Object.entries(waysIn)) {
    test(`${way}, nothing unsaved: loads without a question`, async () => {
        putProject('Other', other);
        const daw = await openEditor();
        await daw.loadTrack('Aaa');
        await load(daw);
        await isOpen(daw, 'Bbb');
        assert.equal(questions.length, 0);
    });

    test(`${way}, unsaved edit, Discard: loads, nothing is written`, async () => {
        const daw = await openEdited();
        load(daw);
        const asked = await question();
        assert.deepEqual(
            [asked.confirmLabel, asked.discardLabel, asked.cancelLabel],
            ['Save', 'Discard', 'Cancel']
        );
        assert.match(asked.message, /Aaa \(Edit\)/);
        assert.equal(daw.asking, true);
        assert.equal(openFile(daw), audioOf('Aaa'));
        await answer('discard');
        await isOpen(daw, 'Bbb');
        assert.equal(daw.asking, false);
        assert.deepEqual(writes, []);
        assert.equal(questions.length, 1);
    });

    test(`${way}, unsaved edit, Save: writes the edit, then loads`, async () => {
        const daw = await openEdited();
        load(daw);
        await answer(true);
        await isOpen(daw, 'Bbb');
        assert.deepEqual(writes, [{ name: 'Aaa (Edit)', overwrite: false }]);
        assert.equal(parseRbep(contentOf('Aaa (Edit)')).tracks[0].cuePoints.length, 1);
        assert.equal(questions.length, 1);
    });

    test(`${way}, unsaved edit, Cancel: all stays, the same pick asks again`, async () => {
        const daw = await openEdited();
        const before = daw.state;
        const again = way === 'library row' ? trackRow('Bbb') : null;
        const pick = () => (again ? daw.clickRow(again) : load(daw));
        pick();
        await answer(false);
        assert.equal(daw.state, before);
        assert.deepEqual(writes, []);
        noLoadingToast();
        pick();
        await answer('discard', 2);
        await isOpen(daw, 'Bbb');
    });

    test(`${way}: a failed save or a cancelled name loads nothing`, async () => {
        const daw = await openEdited();
        const before = daw.state;
        putProject('Aaa (Edit)', other); // the name is taken: Save asks for one
        load(daw);
        await answer(true);
        (await namePrompt()).answer(null);
        await settle();
        assert.equal(daw.state, before);

        const written = hold('save');
        load(daw);
        await answer(true, 2);
        (await until(() => prompts[1], 'the second name prompt')).answer('Free');
        await until(() => arrived('save'), 'the write');
        written(Promise.reject(new Error('disk full')));
        await settle();
        assert.equal(daw.state, before);
        assert.deepEqual(writes, []);
        assert.equal(questions.length, 2);
        assert.ok(toasts.has('Save failed: disk full'));
    });

    test(`${way}: edited while the new audio decodes, asks before it replaces that`, async () => {
        putProject('Other', other);
        const daw = await openEditor();
        await daw.loadTrack('Aaa');
        const decoded = hold(`audio ${audioOf('Bbb')}`);
        load(daw);
        await decoding('Bbb');
        addCue(daw);
        const before = daw.state;
        decoded();
        await answer(false);
        assert.equal(daw.state, before);
        noLoadingToast();
        load(daw);
        await answer('discard', 2);
        await isOpen(daw, 'Bbb');
    });
}

test('an edit made after Discard, while the audio decodes, is asked about again', async () => {
    const daw = await openEdited();
    const decoded = hold(`audio ${audioOf('Bbb')}`);
    daw.loadTrack('Bbb');
    await answer('discard');
    await decoding('Bbb');
    addCue(daw, 1);
    decoded();
    await answer(false, 2);
    assert.equal(openFile(daw), audioOf('Aaa'));
    assert.equal(cues(daw), 2);
});

test('Discard, then the load fails: the edits are still there and still asked about', async () => {
    const daw = await openEdited();
    engine.missing.add(audioOf('Bbb'));
    daw.loadTrack('Bbb');
    await answer('discard');
    assert.equal(cues(daw), 1);
    daw.loadTrack('Ccc');
    await question(2);
    assert.equal(openFile(daw), audioOf('Aaa'));
});

test('a track whose load failed can be picked again', async () => {
    const daw = await openEdited();
    const row = trackRow('Bbb');
    engine.missing.add(audioOf('Bbb'));
    daw.clickRow(row);
    await answer('discard');
    assert.equal(openFile(daw), audioOf('Aaa'));
    engine.missing.clear();
    daw.clickRow(row);
    await answer('discard', 2);
    await isOpen(daw, 'Bbb');
});

test('an edit made while Save writes is not lost: nothing is loaded', async () => {
    const daw = await openEdited();
    const written = hold('save');
    daw.loadTrack('Bbb');
    await answer(true);
    await until(() => arrived('save'), 'the write');
    addCue(daw, 1);
    written();
    await settle();
    assert.equal(openFile(daw), audioOf('Aaa'));
    assert.equal(cues(daw), 2);
    assert.equal(daw.state.project.dirty, true);
});

test('a pick while the Studio is hidden waits for it, the latest one wins', async () => {
    const daw = await openEdited();
    await daw.show(false);
    await daw.clickRow(trackRow('Bbb'));
    await daw.clickRow(trackRow('Ccc'));
    assert.equal(questions.length, 0);
    assert.equal(openFile(daw), audioOf('Aaa'));

    await daw.show(true);
    await answer('discard');
    assert.equal(openFile(daw), audioOf('Ccc'));
    assert.equal(questions.length, 1);
});

test('a hidden pick that is renamed before the answer loads from its new path', async () => {
    const daw = await openEdited();
    await daw.show(false);
    await daw.clickRow(trackRow('Bbb'));
    engine.missing.add(audioOf('Bbb'));
    announceLibraryTracksChanged([{ id: audioOf('Bbb'), path: audioOf('Renamed') }]);
    await daw.show(true);
    await answer('discard');
    assert.equal(openFile(daw), audioOf('Renamed'));
    assert.equal(questions.length, 1);
});

test('a name fix or rename of the open track shows at once, the unsaved edit stays', async () => {
    const daw = await openEdited();
    const { trackMeta, regions, project, memoryCues } = daw.state;
    assert.equal(project.dirty, true);
    announceLibraryTracksChanged([
        { id: 'other', Title: 'Not this', Artist: 'Nor this' },
        { id: trackMeta.id, Title: 'Fixed', Artist: null, path: audioOf('Fixed') },
    ]);
    await settle();
    assert.deepEqual(daw.state.trackMeta, {
        ...trackMeta,
        title: 'Fixed',
        artist: '',
        filepath: audioOf('Fixed'),
    });
    assert.equal(daw.state.regions, regions);
    assert.equal(daw.state.memoryCues, memoryCues);
    assert.equal(daw.state.project, project);

    // Values it has already, and a change without names.
    const shown = daw.state;
    announceLibraryTracksChanged([{ id: trackMeta.id, Title: 'Fixed', Bitrate: 320 }]);
    await settle();
    assert.equal(daw.state, shown);
});

test('a track whose names are fixed while it decodes opens with the new ones', async () => {
    const daw = await openEditor();
    const decoded = hold(`audio ${audioOf('Aaa')}`);
    await daw.loadTrack('Aaa');
    await decoding('Aaa');
    announceLibraryTracksChanged([{ id: audioOf('Aaa'), Title: 'Fixed', Artist: 'New' }]);
    decoded();
    await settle();
    assert.equal(daw.state.trackMeta.title, 'Fixed');
    assert.equal(daw.state.trackMeta.artist, 'New');
    assert.equal(openFile(daw), audioOf('Aaa'));
});

test('a hidden pick is dropped when the open track is picked after it', async () => {
    const daw = await openEdited();
    await daw.show(false);
    await daw.clickRow(trackRow('Bbb'));
    await daw.clickRow(trackRow('Aaa'));
    await daw.show(true);
    assert.equal(questions.length, 0);
    assert.equal(cues(daw), 1);
});

test('unload, unsaved edits: the pick that waits for the hidden Studio is gone', async () => {
    const daw = await openEdited();
    await daw.show(false);
    await daw.clickRow(trackRow('Bbb'));
    const before = daw.state;
    await daw.unload();
    await daw.show(true);
    assert.equal(questions.length, 0);
    assert.equal(daw.state, before);
    assert.equal(daw.state.project.dirty, true);

    await daw.clickRow(trackRow('Ccc')); // the first pick after it asks and loads as ever
    await answer('discard');
    assert.equal(openFile(daw), audioOf('Ccc'));
    assert.equal(questions.length, 1);
});

test('unload while the question is open: it closes, the edits stay', async () => {
    const daw = await openEdited();
    await daw.clickRow(trackRow('Bbb'));
    await question();
    const before = daw.state;
    await daw.unload();
    assert.equal(questions[0].signal.aborted, true);
    assert.equal(daw.asking, false);
    assert.equal(daw.state, before);

    await daw.clickRow(trackRow('Bbb'));
    await answer('discard', 2);
    assert.equal(openFile(daw), audioOf('Bbb'));
});

test('unload while the picked track decodes: it does not open', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const before = daw.state;
    const row = trackRow('Bbb');
    const decoded = hold(`audio ${audioOf('Bbb')}`);
    daw.clickRow(row);
    await decoding('Bbb');
    await daw.unload();
    decoded();
    await settle();
    assert.equal(daw.state, before);
    noLoadingToast();

    await daw.clickRow(row);
    assert.equal(openFile(daw), audioOf('Bbb'));
    assert.equal(questions.length, 0);
});

test('unload while a track decodes: the same row picked again before the end opens', async () => {
    for (const isFirst of [false, true]) {
        const daw = await openEditor();
        if (!isFirst) await daw.loadTrack('Aaa');
        const row = trackRow('Bbb');
        const decoded = hold(`audio ${audioOf('Bbb')}`);
        daw.clickRow(row);
        await decoding('Bbb');
        await daw.unload();
        await daw.clickRow(row);
        decoded();
        await settle();
        assert.equal(openFile(daw), audioOf('Bbb'));
        assert.equal(questions.length, 0);
        noLoadingToast();
    }
});

test('unload while the open track is analysed: it stays and gets its waveform', async () => {
    const daw = await openEditor();
    const measured = hold(`peaks ${audioOf('Bbb')}`);
    daw.clickRow(trackRow('Bbb'));
    await until(() => arrived(`peaks ${audioOf('Bbb')}`), 'the analysis');
    await daw.unload();
    measured();
    await settle();
    assert.equal(openFile(daw), audioOf('Bbb'));
    assert.ok(daw.state.bandPeaks);
    noLoadingToast();
});

test('the browser lists the open library only, also when the old answer comes late', async () => {
    const titles = () => browser.current.tracks.map(({ Title }) => Title);
    Object.assign(library, { name: 'old', rows: [trackRow('Old')] });
    const browser = renderHook(({ key }) => useBrowserTracks(key), { key: 'old' });
    const show = async (key) => {
        browser.rerender({ key });
        await settle();
    };
    await settle();
    assert.deepEqual(titles(), ['Old']);
    await show('');
    assert.deepEqual(titles(), []);

    const late = hold('library old');
    await show('old');
    assert.equal(browser.current.isLoading, true);
    Object.assign(library, { name: 'new', rows: [trackRow('New')] });
    await show('new');
    late();
    await settle();
    assert.deepEqual(titles(), ['New']);
    assert.equal(browser.current.isLoading, false);
    browser.unmount();
});

test('the browser lists an exported track at once, a late older answer changes nothing', async () => {
    const titles = () => browser.current.tracks.map(({ Title }) => Title);
    Object.assign(library, { name: 'before', rows: [trackRow('Old')] });
    const first = hold('library before');
    const browser = renderHook(({ key }) => useBrowserTracks(key), { key: 'mine' });
    await settle();
    Object.assign(library, { name: 'after', rows: [trackRow('Old'), trackRow('Old (Edit)')] });
    announceLibraryTracksChanged();
    await settle();
    assert.deepEqual(titles(), ['Old', 'Old (Edit)']);
    first();
    await settle();
    assert.deepEqual(titles(), ['Old', 'Old (Edit)']);

    // The rows stay while they are read again; named changes need no reading.
    const slow = hold('library after');
    announceLibraryTracksChanged();
    await settle();
    assert.deepEqual(titles(), ['Old', 'Old (Edit)']);
    assert.equal(browser.current.isLoading, false);
    slow();
    await settle();
    announceLibraryTracksChanged([{ id: audioOf('Old'), path: audioOf('New') }]);
    await settle();
    assert.equal(browser.current.tracks[0].path, audioOf('New'));
    browser.unmount();
});

test('unload before the first track has opened leaves the Studio empty and usable', async () => {
    const daw = await openEditor();
    const decoded = hold(`audio ${audioOf('Bbb')}`);
    daw.clickRow(trackRow('Bbb'));
    await decoding('Bbb');
    await daw.unload();
    decoded();
    await settle();
    assert.equal(daw.state.sourceBuffer, null);
    assert.equal(daw.activeTrack, null);
    noLoadingToast();
    await daw.clickRow(trackRow('Ccc'));
    assert.equal(openFile(daw), audioOf('Ccc'));
});

test('unload with nothing open in the Studio: the empty state stays, the next pick opens', async () => {
    const daw = await openEditor();
    assert.equal(daw.activeTrack, null);
    await daw.unload();
    assert.equal(daw.activeTrack, null);
    await daw.clickRow(trackRow('Bbb'));
    assert.equal(openFile(daw), audioOf('Bbb'));
    await daw.unload(); // an open track stays the active one
    assert.equal(daw.activeTrack, daw.state.trackMeta);
});

test('a first load that fails leaves the empty state, the same row can be picked again', async () => {
    const daw = await openEditor();
    const row = trackRow('Bbb');
    engine.missing.add(audioOf('Bbb'));
    await daw.clickRow(row);
    assert.equal(daw.activeTrack, null);
    engine.missing.clear();
    await daw.clickRow(row);
    assert.equal(openFile(daw), audioOf('Bbb'));
});

test('unload while Save, the answer for a pick, writes: saved, nothing is loaded', async () => {
    const daw = await openEdited();
    const written = hold('save');
    daw.clickRow(trackRow('Bbb'));
    await answer(true);
    await until(() => arrived('save'), 'the write');
    await daw.unload();
    written();
    await until(() => !daw.asking, 'the end of the save');
    await settle();
    assert.equal(openFile(daw), audioOf('Aaa'));
    assert.equal(cues(daw), 1);
    assert.equal(writes.length, 1);
});

test('unload keeps a project that waits for an answer: it is not from the library', async () => {
    putProject('Mine');
    const daw = await openEdited();
    daw.openProject('Mine');
    await question();
    await daw.unload();
    assert.equal(daw.asking, true);
    await answer('discard');
    assert.equal(daw.state.project.name, 'Mine');
});

test('picking the track that is open changes nothing and asks nothing', async () => {
    const daw = await openEdited();
    const before = daw.state;
    await daw.clickRow(trackRow('Aaa'));
    await daw.loadTrack('Aaa');
    assert.equal(daw.state, before);
    assert.equal(questions.length, 0);
});

test('a second pick while the question is open: one question, the latest pick is loaded', async () => {
    const daw = await openEdited();
    daw.loadTrack('Bbb');
    await question();
    daw.loadTrack('Ccc');
    await settle();
    await answer('discard');
    assert.equal(openFile(daw), audioOf('Ccc'));
    assert.equal(questions.length, 1);
});

test('Cancel also holds against a load that is still decoding, and it can be picked again', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const row = trackRow('Bbb');
    const decoded = hold(`audio ${audioOf('Bbb')}`);
    daw.clickRow(row);
    await decoding('Bbb');
    addCue(daw);
    daw.loadTrack('Ccc');
    await answer(false);
    daw.clickRow(row); // before the first decode is through
    await answer('discard', 2);
    decoded();
    await isOpen(daw, 'Bbb');
    assert.equal(questions.length, 2);
});

test('the open track picked again while another one decodes: it stays open', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const before = daw.state;
    const decoded = hold(`audio ${audioOf('Bbb')}`);
    daw.clickRow(trackRow('Bbb'));
    await decoding('Bbb');
    await daw.clickRow(trackRow('Aaa'));
    decoded();
    await settle();
    assert.equal(daw.state, before);
    assert.equal(questions.length, 0);
    noLoadingToast();
});

test('after Cancel a load that was still decoding neither replaces nor asks again', async () => {
    const daw = await openEditor();
    await daw.loadTrack('Aaa');
    const decoded = hold(`audio ${audioOf('Bbb')}`);
    daw.clickRow(trackRow('Bbb'));
    await decoding('Bbb');
    addCue(daw);
    daw.loadTrack('Ccc');
    await answer(false);
    decoded();
    await settle();
    assert.equal(openFile(daw), audioOf('Aaa'));
    assert.equal(cues(daw), 1);
    assert.equal(questions.length, 1);
    noLoadingToast();
});

test('a second save while the first one runs is the same save', async () => {
    const daw = await openEdited();
    const written = hold('save');
    const first = daw.save();
    await until(() => arrived('save'), 'the write');
    const second = daw.save();
    await settle();
    written();
    assert.deepEqual([await first, await second], [true, true]);
    assert.deepEqual(writes, [{ name: 'Aaa (Edit)', overwrite: false }]);
    assert.equal(prompts.length, 0);
});

test('a project picked first does not replace a later one because its file was read slower', async () => {
    putProject('Slow', FIXTURE.replace('C:/Music/test.flac', audioOf('Aaa')));
    putProject('Other', other);
    const daw = await openEditor();
    const read = hold('project Slow');
    const slow = daw.openProject('Slow');
    await until(() => arrived('project Slow'), 'the read of Slow');
    await daw.openProject('Other');
    read();
    await slow;
    assert.equal(openFile(daw), audioOf('Bbb'));
});
