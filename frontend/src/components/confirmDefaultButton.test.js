/**
 * Which button of the confirm dialog has the focus when it opens, so what a Space or Enter that
 * was meant for the view behind it does. The real component and the real question of Ranking;
 * only React's hooks and the DOM nodes are stand-ins.
 *
 *   node --test frontend/src/components/confirmDefaultButton.test.js
 */
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

import { createServer } from 'vite';

import { DISCARD_QUESTION } from '../utils/rankingSession.js';

// One render without a renderer: state setters go to `onSet`, effects wait in `effects`.
const React = createRequire(import.meta.url)('react');
const HOOKS = ['useState', 'useRef', 'useCallback', 'useEffect'];
const real = Object.fromEntries(HOOKS.map((name) => [name, React[name]]));
const realWindow = globalThis.window;
let effects = [];
let onSet = () => {};

let vite;
let confirmModal;
let ConfirmDialog;
const requests = [];

before(async () => {
    Object.assign(React, {
        useState: (initial) => [initial, (value) => onSet(value)],
        useRef: (current) => ({ current }),
        useCallback: (fn) => fn,
        useEffect: (fn) => effects.push(fn),
    });
    globalThis.window = { addEventListener() {}, removeEventListener() {} };
    vite = await createServer({
        root: fileURLToPath(new URL('../../', import.meta.url)),
        configFile: false,
        logLevel: 'error',
        appType: 'custom',
        server: { middlewareMode: true, hmr: false, ws: false, watch: null },
        optimizeDeps: { noDiscovery: true },
        esbuild: { jsx: 'automatic' },
        css: { postcss: {} },
    });
    const modal = await vite.ssrLoadModule('/src/components/ConfirmModal.jsx');
    ({ confirmModal, default: ConfirmDialog } = modal);
    onSet = (add) => requests.push(...add([]));
    modal.ConfirmModalRoot();
    effects.splice(0).forEach((run) => run());
});

after(async () => {
    Object.assign(React, real);
    globalThis.window = realWindow;
    await vite?.close();
});

const elements = (node) =>
    Array.isArray(node)
        ? node.flatMap(elements)
        : node?.props
          ? [node, ...elements(node.props.children)]
          : [];
const textOf = (el) => [el.props.children].flat().filter((c) => typeof c === 'string');

/** Opens the dialog and returns its focused button and the pending answer. */
const open = async (opts) => {
    const answer = confirmModal(opts);
    const tree = ConfirmDialog({ request: requests.pop(), onDone() {} });
    let focused = null;
    for (const el of elements(tree)) {
        if (el.type === 'button' && el.ref) el.ref.current = { focus: () => (focused = el) };
    }
    effects.splice(0).forEach((run) => run());
    await wait(5);
    return { focused, answer };
};

test('Ranking: Space in "Discard changes?" keeps the edits', async () => {
    const { focused, answer } = await open(DISCARD_QUESTION);
    assert.deepEqual(textOf(focused), ['Keep editing']);
    focused.props.onClick(); // what the browser does on Space
    assert.equal(await answer, false);
});

test('every other question still opens on its confirm button', async () => {
    const { focused, answer } = await open({ title: 'Delete file?', confirmLabel: 'Delete' });
    assert.ok(textOf(focused).includes('Delete'));
    focused.props.onClick();
    assert.equal(await answer, true);
});

test('an aborted question closes and counts as cancelled, the next one stays', async () => {
    let queue = [];
    const push = onSet;
    onSet = (change) => {
        queue = change(queue);
    };
    try {
        const question = new AbortController();
        const answer = confirmModal({ title: 'First', signal: question.signal });
        confirmModal({ title: 'Second' });
        assert.equal(queue.length, 2);
        question.abort();
        assert.equal(await answer, false);
        assert.deepEqual(
            queue.map(({ title }) => title),
            ['Second']
        );
    } finally {
        onSet = push;
    }
});
