/**
 * Runs a hook in the real React (react-dom) without a browser, for tests about batching and
 * effect order, which the fake runtime of the artist catalogue test leaves out. The component
 * renders nothing, so react-dom only needs an empty container and somewhere to look for focus.
 */
import { createElement } from 'react';

const listens = { addEventListener() {}, removeEventListener() {} };
const document = { ...listens, nodeType: 9, activeElement: null };
globalThis.document ??= document;
globalThis.window ??= Object.assign(new EventTarget(), {
    document,
    HTMLIFrameElement: class {},
});

const { createRoot } = await import('react-dom/client');
const { flushSync } = await import('react-dom');

/**
 * Mounts `useHook(props)`. `render(props)` and the hook's setters follow React's own timing:
 * batched until `settle()`, or at once inside `flushSync`, as in a click.
 */
export const mountHook = (useHook, props) => {
    const seen = {};
    const Probe = (given) => {
        seen.current = useHook(given);
        return null;
    };
    const container = { ...listens, nodeType: 1, nodeName: 'DIV', tagName: 'DIV' };
    const root = createRoot({ ...container, ownerDocument: document });
    const render = (next) => root.render(createElement(Probe, next));
    flushSync(() => render(props));
    return {
        get current() {
            return seen.current;
        },
        render,
        unmount: () => flushSync(() => root.unmount()),
    };
};

/** Waits until React has worked off its queue: its scheduler runs before the later timer. */
export const settle = async () => {
    for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setTimeout(resolve, 2));
};

export { flushSync };
