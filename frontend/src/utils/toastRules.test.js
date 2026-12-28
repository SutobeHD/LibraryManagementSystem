/**
 * node:test for the toast rules: pure, and through the mounted hook on the real
 * react-hot-toast store. Fake clock, no DOM library.
 *
 *   node --test frontend/src/utils/toastRules.test.js
 */
import { after, afterEach, before, beforeEach, mock, test } from 'node:test';
import assert from 'node:assert/strict';
import { act, createElement, StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import toast from 'react-hot-toast';
import { useToastStack } from '../hooks/useToastStack.js';
import {
    capStore,
    collapse,
    durationFor,
    isPinned,
    levelOf,
    lostPinned,
    plainText,
    splitVisible,
} from './toastRules.js';

let seq = 0;
const box = (type, message, extra = {}) => ({
    id: String(++seq),
    type,
    message,
    visible: true,
    dismissed: false,
    ...extra,
});
/** `n` boxes with different texts, newest first. */
const many = (n, type, extra) =>
    Array.from({ length: n }, (_, i) => box(type, `${type} ${n - i}`, extra));

test('25 equal texts are one box with count 25, on the newest id', () => {
    const toasts = Array.from({ length: 25 }, () => box('success', 'Profile saved'));
    const result = collapse(toasts);
    assert.equal(result.toasts.length, 1);
    assert.equal(result.toasts[0].count, 25);
    assert.equal(result.toasts[0].id, toasts[0].id);
    assert.equal(result.toasts[0].boxKey, toasts[24].id);
    assert.equal(result.removed.length, 24);
});

test('a merged box keeps counting and keeps its React key', () => {
    const first = collapse([box('error', 'x'), box('error', 'x')]).toasts[0];
    const second = collapse([box('error', 'x'), first]).toasts[0];
    assert.equal(second.count, 3);
    assert.equal(second.boxKey, first.boxKey);
});

test('not merged: other level, own id, loading, button, JSX, closed box, pinned with plain', () => {
    const pairs = [
        [box('success', 'x'), box('error', 'x')],
        [box('blank', 'x', { level: 'warning' }), box('blank', 'x')],
        [box('success', 'x', { id: 'save' }), box('success', 'x')],
        [box('loading', 'x'), box('loading', 'x')],
        [box('success', 'x', { action: {} }), box('success', 'x', { action: {} })],
        [box('error', { props: {} }), box('error', { props: {} })],
        [box('error', 'x', { duration: Infinity }), box('error', 'x')],
    ];
    for (const pair of pairs) assert.equal(collapse(pair).toasts.length, 2);
    const closed = collapse([box('error', 'x'), box('error', 'x', { dismissed: true })]);
    assert.equal(closed.toasts[0].count, undefined);
    assert.deepEqual(closed.removed, []);
});

test('level: the type wins over a level left from an earlier update', () => {
    assert.equal(levelOf(box('blank', 'x')), 'info');
    assert.equal(levelOf(box('blank', 'x', { level: 'warning' })), 'warning');
    assert.equal(levelOf(box('success', 'x', { level: 'warning' })), 'success');
});

test('text: FastAPI validation errors become text without the request input', () => {
    assert.equal(
        plainText([
            { msg: 'Field required', input: 'secret' },
            { msg: 'Too long', input: 'secret' },
        ]),
        'Field required; Too long'
    );
    assert.equal(plainText({ props: {} }), null);
    assert.equal(
        plainText(() => 'x'),
        null
    );
    assert.equal(plainText([]), null);
});

test('time: per level, an explicit duration wins, details or button have no end', () => {
    assert.equal(durationFor(box('success', 'x')), 3000);
    assert.equal(durationFor(box('blank', 'x')), 5000);
    assert.equal(durationFor(box('blank', 'x', { level: 'warning' })), 8000);
    assert.equal(durationFor(box('error', 'x')), 8000);
    assert.equal(durationFor(box('error', 'x', { duration: 1500 })), 1500);
    assert.equal(durationFor(box('error', 'x', { details: 'd' })), Infinity);
    assert.equal(durationFor(box('error', 'x', { action: {} })), Infinity);
    assert.equal(durationFor(box('loading', 'x')), Infinity);
});

test('pinned = the call set duration Infinity and it is not a loading box', () => {
    assert.equal(isPinned(box('error', 'x', { duration: Infinity })), true);
    assert.equal(isPinned(box('error', 'x', { details: 'd' })), false);
    assert.equal(isPinned(box('loading', 'x', { duration: Infinity })), false);
});

test('cap: 8 stay; news go before errors before errors with details, oldest first', () => {
    const keep = [box('loading', 'busy'), box('error', 'stopped', { duration: Infinity })];
    for (const [type, extra] of [['success'], ['error'], ['error', { details: 'd' }]]) {
        const toasts = [...many(40, type, extra), ...keep];
        const drop = new Set(capStore(toasts));
        const left = toasts.filter((t) => !drop.has(t.id));
        assert.deepEqual(left, [...toasts.slice(0, 6), ...keep]);
    }
    const rich = many(3, 'error', { details: 'd' });
    const plain = many(3, 'error');
    const news = many(3, 'success');
    assert.deepEqual(capStore([...news, ...plain, ...rich], 5), [
        news[2].id,
        news[1].id,
        news[0].id,
        plain[2].id,
    ]);
    assert.deepEqual(capStore(news), []);
});

test('lost: gone without a dismiss', () => {
    const [a, b] = many(2, 'error', { duration: Infinity });
    assert.deepEqual(lostPinned([a, b], [{ ...a, dismissed: true }]), [b]);
});

test('three are visible, pinned first, then errors and loading, then the rest', () => {
    const [info, error, success, loading, pinned] = [
        box('blank', 'i'),
        box('error', 'e'),
        box('success', 's'),
        box('loading', 'l'),
        box('error', 'p', { duration: Infinity }),
    ];
    const { visible, hidden } = splitVisible([info, error, success, loading, pinned]);
    assert.deepEqual(visible, [pinned, error, loading]);
    assert.deepEqual(hidden, [info, success]);
});

// ── through the mounted hook ────────────────────────────────────────────────

const target = { addEventListener() {} };
let root;
let stack;
const Probe = () => {
    stack = useToastStack();
    return null;
};
const texts = () => stack.toasts.map((t) => t.message);
const run = (fn) => act(async () => fn());
const pass = (ms) => act(async () => mock.timers.tick(ms));

before(() => {
    globalThis.window = { HTMLIFrameElement: class {} }; // all react-dom asks of it here
    globalThis.IS_REACT_ACT_ENVIRONMENT = true;
});
after(() => {
    delete globalThis.window;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
});
beforeEach(async () => {
    mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 1_000_000 });
    root = createRoot({
        ...target,
        nodeType: 1,
        tagName: 'DIV',
        nodeName: 'DIV',
        textContent: '',
        ownerDocument: target,
    });
    await run(() => root.render(createElement(StrictMode, null, createElement(Probe))));
});
afterEach(async () => {
    await run(() => root.unmount());
    toast.remove();
    mock.timers.reset();
});

test('host: 25 clicks one by one are one box with count 25; the last one restarts the time', async () => {
    for (let i = 0; i < 25; i++) {
        await run(() => toast.success('Profile saved'));
        await pass(100);
    }
    assert.equal(stack.toasts.length, 1);
    assert.equal(stack.toasts[0].count, 25);
    await pass(2800);
    assert.equal(stack.toasts.length, 1);
    await pass(200);
    assert.equal(stack.toasts.length, 0);
});

test('host: the levels leave after 3, 5, 8 and 8 s; an own duration wins', async () => {
    await run(() => {
        toast.success('success');
        toast('info');
        toast('warning', { level: 'warning' });
        toast.error('error');
        toast.error('short', { duration: 1500 });
        toast.error('details', { details: 'd' });
        toast.loading('loading');
    });
    const gone = async (ms, text) => {
        await pass(ms - 1);
        assert.ok(texts().includes(text), `${text} left too early`);
        await pass(2);
        assert.ok(!texts().includes(text), `${text} stayed`);
    };
    await gone(1500, 'short');
    await gone(1499, 'success');
    await gone(1999, 'info');
    await pass(2997);
    assert.deepEqual(texts().sort(), ['details', 'error', 'loading', 'warning']);
    await pass(10);
    assert.deepEqual(texts().sort(), ['details', 'loading']);
    await pass(3_600_000);
    assert.deepEqual(texts().sort(), ['details', 'loading']);
});

test('host: hold stops the time, also of a call with its own duration', async () => {
    await run(() => {
        toast.success('plain');
        toast.success('own', { duration: 3000 });
    });
    await pass(2000);
    await run(() => stack.hold(true));
    await pass(60_000);
    assert.equal(stack.toasts.length, 2);
    await run(() => stack.hold(false));
    await pass(900);
    assert.equal(stack.toasts.length, 2);
    await pass(200);
    assert.equal(stack.toasts.length, 0);
});

test('host: a loading box becomes the result under its id and then ends', async () => {
    let id;
    await run(() => {
        id = toast.loading('Working');
    });
    await pass(60_000);
    assert.deepEqual(texts(), ['Working']);
    await run(() => toast.success('Done', { id }));
    assert.deepEqual(texts(), ['Done']);
    await pass(3100);
    assert.deepEqual(texts(), []);
});

test('host: a duration left from before neither ends a loading box nor pins its result', async () => {
    for (const duration of [8000, Infinity]) {
        await run(() => toast.error('Failed', { id: 'restart', duration }));
        await pass(1000);
        await run(() => toast.loading('Restarting', { id: 'restart' }));
        await pass(90_000);
        assert.deepEqual(texts(), ['Restarting']);
        await run(() => toast.success('Restarted', { id: 'restart' }));
        await pass(2900);
        assert.deepEqual(texts(), ['Restarted']);
        await pass(200);
        assert.deepEqual(texts(), []);
    }
});

test('host: a message that comes during a hold gets only its share of the pause', async () => {
    await run(() => {
        toast.error('before');
        toast.success('again');
    });
    await pass(1000);
    await run(() => stack.hold(true));
    await pass(59_000);
    await run(() => {
        toast.success('late');
        toast.success('late, own time', { duration: 3000 });
        toast.success('again');
    });
    await pass(1000);
    await run(() => stack.hold(false));
    await pass(2900);
    assert.deepEqual(texts().sort(), ['again', 'before', 'late', 'late, own time']);
    await pass(200);
    assert.deepEqual(texts(), ['before']);
    await pass(3800);
    assert.deepEqual(texts(), ['before']);
    await pass(200);
    assert.deepEqual(texts(), []);
});

test('host: toast.promise ends in one box, an equal second one does not steal it', async () => {
    let first;
    await run(() => {
        toast.promise(new Promise((resolve) => (first = resolve)), {
            loading: 'Working',
            success: 'First done',
        });
        toast.loading('Working');
    });
    await run(() => first());
    assert.deepEqual(texts().sort(), ['First done', 'Working']);
});

for (const [name, send] of [
    ['success', (i) => toast.success(`message ${i}`)],
    ['errors', (i) => toast.error(`message ${i}`)],
    ['errors with details', (i) => toast.error(`message ${i}`, { details: 'd' })],
]) {
    test(`host: 40 different messages (${name}) leave 8 boxes, the pinned one stays`, async () => {
        await run(() => toast.error('Backend stopped', { id: 'stopped', duration: Infinity }));
        await run(() => toast.loading('busy'));
        for (let i = 0; i < 40; i++) await run(() => send(i));
        assert.equal(stack.toasts.length, 8);
        assert.ok(texts().includes('Backend stopped'));
        assert.ok(texts().includes('busy'));
        // One tick: the library cuts at 20 before the hook runs.
        await run(() => {
            for (let i = 100; i < 140; i++) send(i);
        });
        assert.equal(stack.toasts.length, 8);
        assert.ok(texts().includes('Backend stopped'));
        await pass(3_600_000);
        assert.ok(texts().includes('Backend stopped'));
    });
}

test('host: a closed pinned box stays away', async () => {
    await run(() => toast.error('Backend stopped', { id: 'stopped', duration: Infinity }));
    await run(() => toast.dismiss('stopped'));
    await run(() => toast.success('next'));
    await pass(2000);
    await run(() => toast.success('after'));
    assert.deepEqual(texts().sort(), ['after', 'next']);
});
