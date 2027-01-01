/**
 * Keyboard and focus of the three dialogs: Tab stays inside, Enter and Escape work from every
 * element, and after closing the focus is back on the element that had it before. The real
 * components; React's hooks and renderer and the DOM are small stand-ins.
 *
 *   node --test frontend/src/components/dialogFocusReturn.test.js
 */
import { after, afterEach, before, beforeEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

import { createServer } from 'vite';

const require = createRequire(import.meta.url);
const React = require('react');
const ReactDOM = require('react-dom');
const HOOKS = ['useState', 'useRef', 'useCallback', 'useEffect'];
const real = Object.fromEntries(HOOKS.map((name) => [name, React[name]]));
const realPortal = ReactDOM.createPortal;
const realWindow = globalThis.window;
const realDocument = globalThis.document;

// --- DOM: a tree of nodes, one focused element, key events -------------------------------

class Node {
    constructor(tag, parent, props = {}) {
        Object.assign(this, { tag, parent, props, children: [] });
        parent?.children.push(this);
    }
    get isConnected() {
        return this === body || !!this.parent?.isConnected;
    }
    get label() {
        const own = [this.props.children].flat().filter((c) => typeof c === 'string');
        return (this.props['aria-label'] || own.join('')).trim() || this.tag;
    }
    descendants() {
        return this.children.flatMap((c) => [c, ...c.descendants()]);
    }
    contains(node) {
        return node === this || (!!node && this.contains(node.parent));
    }
    querySelectorAll() {
        return this.descendants().filter((n) => ['button', 'input'].includes(n.tag));
    }
    closest(selector) {
        const hit = selector === 'button' ? this.tag === 'button' : this.props.role === 'dialog';
        return hit ? this : (this.parent?.closest(selector) ?? null);
    }
    focus() {
        if (this.isConnected && !this.props.disabled) document.activeElement = this;
    }
    select() {}
    remove() {
        this.parent.children = this.parent.children.filter((c) => c !== this);
        this.parent = null;
        if (!document.activeElement.isConnected) document.activeElement = body;
    }
}

const body = new Node('body');
let listeners = [];

const dispatch = (type, key, extra = {}) => {
    const target = document.activeElement;
    const event = {
        type,
        key,
        target,
        repeat: false,
        shiftKey: false,
        defaultPrevented: false,
        preventDefault() {
            this.defaultPrevented = true;
        },
        stopPropagation() {
            this.stopped = true;
        },
        ...extra,
    };
    const onWindow = (capture) =>
        listeners
            .filter((l) => l.type === type && l.capture === capture)
            .forEach((l) => l.fn(event));
    onWindow(true);
    for (let n = target; n && type === 'keydown' && !event.stopped; n = n.parent) {
        n.props.onKeyDown?.(event);
    }
    if (!event.stopped) onWindow(false);
    return event;
};

/** A keydown with what the browser does on it unless that is prevented. */
const press = async (key, extra) => {
    const event = dispatch('keydown', key, extra);
    await wait(0); // the browser sends the character as an event of its own
    const active = document.activeElement;
    if (!event.defaultPrevented && key === 'Enter' && active.tag === 'button') {
        active.props.onClick?.();
    }
    if (!event.defaultPrevented && key === 'Tab') {
        const all = body.querySelectorAll();
        const step = event.shiftKey ? -1 : 1;
        all[(all.indexOf(active) + step + all.length) % all.length].focus();
    }
    await settle();
};
const release = (key) => dispatch('keyup', key);

// --- React: components keep their cells by key, effects run after the nodes are there ------

const roots = [];
let current = null;
let dirty = false;

const changed = (a, b) => !a || !b || a.some((v, i) => !Object.is(v, b[i]));
const cell = (make) => {
    const { cells } = current;
    const i = current.next++;
    return (cells[i] ??= make());
};
const schedule = () => {
    if (dirty) return;
    dirty = true;
    queueMicrotask(() => {
        dirty = false;
        roots.forEach(render);
    });
};
const hooks = {
    useState: (initial) => {
        const c = cell(() => ({ value: typeof initial === 'function' ? initial() : initial }));
        const set = (v) => {
            const value = typeof v === 'function' ? v(c.value) : v;
            if (Object.is(value, c.value)) return;
            c.value = value;
            schedule();
        };
        return [c.value, set];
    },
    useRef: (initial) => cell(() => ({ current: initial })),
    useCallback: (fn, deps) => {
        const c = cell(() => ({}));
        if (changed(c.deps, deps)) Object.assign(c, { fn, deps });
        return c.fn;
    },
    useEffect: (fn, deps) => {
        const c = cell(() => ({ effect: true }));
        if (changed(c.deps, deps)) Object.assign(c, { fn, deps, due: true });
    },
};

const render = (root) => {
    const seen = new Map();
    const newNodes = [];
    const visit = (el, parent, path) => {
        if (Array.isArray(el)) return el.forEach((c, i) => visit(c, parent, `${path}.${i}`));
        if (!el || typeof el !== 'object') return undefined;
        if (el.portal) return visit(el.portal, body, `${path}>`);
        const id = `${path}/${el.key ?? ''}`;
        if (typeof el.type === 'function') {
            const inst = root.seen.get(id) ?? { cells: [] };
            inst.next = 0;
            seen.set(id, inst);
            current = inst;
            return visit(el.type(el.props), parent, id);
        }
        if (typeof el.type !== 'string') return undefined; // icons
        const node = root.seen.get(id) ?? new Node(el.type, parent);
        if (!root.seen.has(id)) newNodes.push(node);
        node.props = el.props;
        seen.set(id, node);
        if (el.ref) el.ref.current = node;
        return visit(el.props.children, node, id);
    };
    visit(root.element, body, '');
    const gone = [...root.seen].filter(([id]) => !seen.has(id)).map(([, item]) => item);
    root.seen = seen;
    gone.filter((n) => n instanceof Node && n.parent).forEach((n) => n.remove());
    newNodes.filter((n) => n.props.autoFocus).forEach((n) => n.focus());
    gone.flatMap((i) => i.cells ?? []).forEach((c) => c.cleanup?.());
    const due = [...seen.values()].flatMap((i) => i.cells ?? []).filter((c) => c.due);
    due.forEach((c) => c.cleanup?.());
    due.forEach((c) => Object.assign(c, { due: false, cleanup: c.fn() }));
};

const mount = (element) => {
    const root = { element, seen: new Map() };
    roots.push(root);
    render(root);
    return {
        update(next) {
            root.element = next;
            render(root);
        },
    };
};

// In rounds, not for a fixed time: a render slower than that time queues its focus timer
// behind the end of the wait. Timers of the same length fire in the order they were set.
const settle = async () => {
    for (let round = 0; round < 5; round++) await wait(0);
};

// --- The page: three buttons, then whatever dialog is open --------------------------------

let vite;
let confirmModal;
let promptModal;
let RenameModal;
let opener;
let clicks;

before(async () => {
    Object.assign(React, hooks);
    ReactDOM.createPortal = (portal) => ({ portal });
    globalThis.document = { body, activeElement: body };
    globalThis.window = {
        addEventListener: (type, fn, capture = false) => listeners.push({ type, fn, capture }),
        removeEventListener: (type, fn, capture = false) => {
            listeners = listeners.filter(
                (l) => l.type !== type || l.fn !== fn || l.capture !== capture
            );
        },
    };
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
    const confirm = await vite.ssrLoadModule('/src/components/ConfirmModal.jsx');
    const prompt = await vite.ssrLoadModule('/src/components/PromptModal.jsx');
    ({ default: RenameModal } = await vite.ssrLoadModule('/src/components/RenameModal.jsx'));
    ({ confirmModal } = confirm);
    ({ promptModal } = prompt);
    mount({ type: confirm.ConfirmModalRoot, props: {} });
    mount({ type: prompt.PromptModalRoot, props: {} });
});

after(async () => {
    Object.assign(React, real);
    ReactDOM.createPortal = realPortal;
    globalThis.window = realWindow;
    globalThis.document = realDocument;
    await vite?.close();
});

let page;
beforeEach(() => {
    clicks = 0;
    page = new Node('div', body);
    body.children = [page, ...body.children.filter((n) => n !== page)];
    new Node('button', page, { children: 'before' });
    opener = new Node('button', page, { children: 'opener', onClick: () => clicks++ });
    new Node('button', page, { children: 'after' });
    opener.focus();
});
afterEach(async () => {
    for (let i = 0; dialogs().length && i < 5; i++) {
        dialogs().at(-1).querySelectorAll()[0].props.onClick();
        await settle();
    }
    page.remove();
    release('Enter');
});

const dialogs = () => body.children.filter((n) => n !== page);
const active = () => document.activeElement.label;
const focusOn = (label) => {
    const node = dialogs()
        .at(-1)
        .querySelectorAll()
        .find((n) => n.label === label);
    assert.ok(node, `no "${label}" in the dialog`);
    node.focus();
};

/** Opens one of the three dialogs; `answer()` is what it answered so far. */
const OPEN = {
    confirm: async () => {
        let answer;
        confirmModal({ title: 'Sure?', confirmLabel: 'Yes' }).then((a) => (answer = a));
        await settle();
        return { answer: () => answer, yes: true, no: false, save: 'Yes' };
    },
    prompt: async () => {
        let answer;
        promptModal({ title: 'Name', defaultValue: 'Mix' }).then((a) => (answer = a));
        await settle();
        return { answer: () => answer, yes: 'Mix', no: null, save: 'OK' };
    },
    rename: async () => {
        let answer;
        let root;
        const show = (isOpen) => ({
            type: RenameModal,
            props: {
                isOpen,
                initialValue: 'Mix',
                onClose: () => done(null),
                onConfirm: (value) => done(value),
            },
        });
        const done = (value) => {
            answer = value;
            root.update(show(false));
        };
        root = mount(show(false));
        root.update(show(true));
        await settle();
        return { answer: () => answer, yes: 'Mix', no: null, save: 'Save' };
    },
};

for (const [name, open] of Object.entries(OPEN)) {
    test(`${name}: Escape gives the focus back to the opener`, async () => {
        const dialog = await open();
        assert.notEqual(active(), 'opener');
        await press('Escape');
        assert.equal(dialogs().length, 0);
        assert.equal(dialog.answer(), dialog.no);
        assert.equal(active(), 'opener');
    });

    test(`${name}: Enter on "Cancel" cancels, Escape works there too`, async () => {
        let dialog = await open();
        focusOn('Cancel');
        await press('Enter');
        assert.equal(dialog.answer(), dialog.no);
        assert.equal(active(), 'opener');

        dialog = await open();
        focusOn('Cancel');
        await press('Escape');
        assert.equal(dialogs().length, 0);
        assert.equal(dialog.answer(), dialog.no);
    });

    test(`${name}: Enter confirms with the focus nowhere, and does not click the opener`, async () => {
        const dialog = await open();
        document.activeElement = body; // a click on the text of the dialog
        await press('Enter');
        assert.equal(dialogs().length, 0);
        assert.equal(dialog.answer(), dialog.yes);
        assert.equal(active(), 'opener');
        assert.equal(clicks, 0);
    });

    test(`${name}: an Enter still held after closing does not reach the opener`, async () => {
        const keys = [];
        opener.props.onKeyDown = (e) => keys.push(e.key);
        const dialog = await open();
        focusOn(dialog.save);
        await press('Enter');
        assert.equal(dialog.answer(), dialog.yes);
        assert.equal(active(), 'opener');
        await press('Enter', { repeat: true });
        await press('Enter', { repeat: true });
        assert.equal(clicks, 0);
        assert.deepEqual(keys, []);
        release('Enter');
        await press('Enter');
        assert.equal(clicks, 1);
        assert.deepEqual(keys, ['Enter']);
    });

    test(`${name}: Tab and Shift+Tab stay in the dialog at both ends`, async () => {
        await open();
        const [dialog] = dialogs();
        const items = dialog.querySelectorAll();
        items.at(-1).focus();
        await press('Tab');
        assert.equal(document.activeElement, items[0]);
        await press('Tab', { shiftKey: true });
        assert.equal(document.activeElement, items.at(-1));
        for (let i = 0; i < 2 * items.length; i++) {
            await press('Tab');
            assert.ok(dialog.contains(document.activeElement));
        }
    });

    test(`${name}: an opener that is gone is left alone`, async () => {
        await open();
        opener.remove();
        await press('Escape');
        assert.equal(dialogs().length, 0);
        assert.equal(document.activeElement, body);
    });
}

test('prompt and rename are named modal dialogs', async () => {
    for (const [open, name] of [
        [OPEN.prompt, 'Name'],
        [OPEN.rename, 'Rename'],
    ]) {
        await open();
        const { props } = document.activeElement.closest('[role=dialog]');
        assert.equal(props['aria-modal'], 'true');
        assert.equal(props['aria-label'], name);
        await press('Escape');
    }
});

for (const [name, ask] of [
    ['confirm', (title) => confirmModal({ title })],
    ['prompt', (title) => promptModal({ title, defaultValue: title })],
]) {
    test(`${name}: with two in a row the focus returns only after the last one`, async () => {
        ask('First');
        const second = ask('Second');
        await settle();
        const focusedInBetween = [];
        const { focus } = opener;
        opener.focus = function (...args) {
            focusedInBetween.push(dialogs().length);
            focus.apply(this, args);
        };
        await press('Escape');
        assert.equal(dialogs().length, 1);
        assert.ok(dialogs()[0].contains(document.activeElement));
        assert.deepEqual(focusedInBetween, []);
        await press('Enter');
        assert.equal(dialogs().length, 0);
        assert.equal(await second, name === 'confirm' ? true : 'Second');
        assert.equal(active(), 'opener');
    });
}

test('a question above a prompt: Escape closes only the question', async () => {
    const prompt = await OPEN.prompt();
    const question = await OPEN.confirm();
    await press('Escape');
    assert.equal(question.answer(), false);
    assert.equal(prompt.answer(), undefined);
    assert.equal(active(), 'input');
    await press('Escape');
    assert.equal(prompt.answer(), null);
    assert.equal(active(), 'opener');
});

test('a question that is withdrawn below a prompt leaves the way back to the opener', async () => {
    const question = new AbortController();
    confirmModal({ title: 'Sure?', signal: question.signal });
    await settle();
    const prompt = await OPEN.prompt();
    question.abort();
    await settle();
    assert.equal(active(), 'input');
    await press('Escape');
    assert.equal(prompt.answer(), null);
    assert.equal(active(), 'opener');
});

test('a focus that the answer has put elsewhere stays there', async () => {
    const other = new Node('input', page);
    confirmModal({ title: 'Sure?' }).then(() => other.focus());
    await settle();
    await press('Escape');
    assert.equal(document.activeElement, other);
});
