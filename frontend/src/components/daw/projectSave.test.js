/**
 * DAW Save never replaces another project on a first save. Review of PR #133: every
 * library-track edit is named "<Title> (Edit)", so a second edit of the same track was
 * written over the first one without a word.
 * node --test frontend/src/components/daw/projectSave.test.js
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
    freeProjectName,
    ownFileName,
    projectFileName,
    renamedProject,
    saveProject,
} from './projectSave.js';

// The project folder as the DAW sees it: names the list reports, a backend that answers
// 409 for a taken name without overwrite, and prompts answered from a script.
function fakeFolder(names = [], answers = []) {
    const folder = { files: new Map(names.map((n) => [n.toLowerCase(), n])), prompts: [] };
    const deps = {
        listNames: async () => [...folder.files.values()],
        askName: async (req) => {
            folder.prompts.push(req);
            const answer = answers.shift();
            return answer === undefined ? req.defaultValue : answer;
        },
        write: async ({ fileName, overwrite }) => {
            if (!overwrite && folder.files.has(fileName.toLowerCase())) {
                throw Object.assign(new Error('409'), { response: { status: 409 } });
            }
            folder.files.set(fileName.toLowerCase(), fileName);
            (folder.writes ??= []).push({ fileName, overwrite });
        },
    };
    return { folder, deps };
}

test('a second edit of the same track is saved beside the first, never over it', async () => {
    const { folder, deps } = fakeFolder();
    const first = await saveProject({ own: '', name: 'Glitch Vortex (Edit)', ...deps });
    const second = await saveProject({ own: '', name: 'Glitch Vortex (Edit)', ...deps });

    assert.deepEqual(first, { name: 'Glitch Vortex (Edit)', fileName: 'Glitch Vortex (Edit)' });
    assert.equal(folder.prompts.length, 1);
    assert.equal(folder.prompts[0].defaultValue, 'Glitch Vortex (Edit 2)');
    assert.match(folder.prompts[0].message, /already exists/);
    assert.deepEqual(second, {
        name: 'Glitch Vortex (Edit 2)',
        fileName: 'Glitch Vortex (Edit 2)',
    });
    assert.deepEqual(folder.writes, [
        { fileName: 'Glitch Vortex (Edit)', overwrite: false },
        { fileName: 'Glitch Vortex (Edit 2)', overwrite: false },
    ]);
});

test('a taken name is taken in any letter case (the Windows file system ignores it)', async () => {
    const { folder, deps } = fakeFolder(['glitch vortex (edit)', 'Glitch Vortex (Edit 2)']);
    const saved = await saveProject({ own: '', name: 'Glitch Vortex (Edit)', ...deps });

    assert.equal(folder.prompts[0].defaultValue, 'Glitch Vortex (Edit 3)');
    assert.equal(saved.fileName, 'Glitch Vortex (Edit 3)');
});

test('cancelling the name prompt saves nothing', async () => {
    const { folder, deps } = fakeFolder(['Untitled (Edit)'], [null]);
    const saved = await saveProject({ own: '', name: 'Untitled (Edit)', ...deps });

    assert.equal(saved, null);
    assert.equal(folder.writes, undefined);
});

test('a typed name that is taken too is asked for again', async () => {
    const { folder, deps } = fakeFolder(['A (Edit)', 'Mine'], ['Mine', 'Mine 2']);
    const saved = await saveProject({ own: '', name: 'A (Edit)', ...deps });

    assert.equal(folder.prompts.length, 2);
    assert.equal(folder.prompts[1].defaultValue, 'Mine (2)');
    assert.equal(saved.fileName, 'Mine 2');
});

test('a project saves over its own file without asking', async () => {
    const { folder, deps } = fakeFolder(['Glitch Vortex (Edit)']);
    const saved = await saveProject({
        own: 'Glitch Vortex (Edit)',
        name: 'Glitch Vortex (Edit)',
        ...deps,
    });

    assert.equal(folder.prompts.length, 0);
    assert.deepEqual(folder.writes, [{ fileName: 'Glitch Vortex (Edit)', overwrite: true }]);
    assert.equal(saved.fileName, 'Glitch Vortex (Edit)');
});

test('a name saved meanwhile from elsewhere (409) is asked for again', async () => {
    const { folder, deps } = fakeFolder();
    const listNames = async () => []; // read before the other save landed
    folder.files.set('x (edit)', 'X (Edit)');
    const saved = await saveProject({ own: '', name: 'X (Edit)', ...deps, listNames });

    assert.equal(folder.prompts[0].defaultValue, 'X (Edit 2)');
    assert.equal(saved.fileName, 'X (Edit 2)');
    assert.equal(folder.files.get('x (edit)'), 'X (Edit)');
});

test('an untitled project asks for a name first', async () => {
    const { folder, deps } = fakeFolder([], ['My Set']);
    const saved = await saveProject({ own: '', name: '', ...deps });

    assert.equal(folder.prompts[0].message, 'Enter project name:');
    assert.equal(saved.fileName, 'My Set');
});

test('the file name keeps only what a Windows file name may hold', () => {
    assert.equal(projectFileName('AC/DC: Live? (Edit)'), 'AC_DC_ Live_ (Edit)');
    assert.equal(projectFileName('  Intro.  '), 'Intro');
    assert.equal(projectFileName('CON'), '_CON');
    assert.equal(projectFileName(''), 'Untitled Project');
    assert.equal(projectFileName('x'.repeat(200)).length, 150);
});

test('a free name for a long title still differs from the taken one', () => {
    const long = 'x'.repeat(160);
    const free = freeProjectName(long, [projectFileName(long)]);

    assert.notEqual(projectFileName(free), projectFileName(long));
    assert.ok(free.endsWith(' (2)'));
});

test('the own file comes from the saved file name or a listed one', () => {
    assert.equal(ownFileName('Glitch Vortex (Edit).rbep'), 'Glitch Vortex (Edit)');
    assert.equal(ownFileName(''), '');
    assert.equal(ownFileName(null), '');
});

test('a renamed project gives up its file, so its next save is a first save', () => {
    const project = { name: 'Aaa (Edit)', filepath: 'Aaa (Edit).rbep', dirty: false };

    assert.deepEqual(renamedProject(project, ' Long version '), {
        name: 'Long version',
        filepath: '',
        dirty: true,
    });
    assert.equal(renamedProject(project, '').name, 'Untitled Project');
});

test('leaving the name field without a new name keeps the file', () => {
    // A name can hold outer blanks: it comes from a picked file or the list.
    const saved = { name: ' Aaa (Edit)', filepath: 'Aaa (Edit).rbep' };
    assert.equal(renamedProject(saved, ' Aaa (Edit)'), null);
    assert.equal(renamedProject({ name: '', filepath: '' }, 'Untitled Project'), null);
});
