import { useEffect, useRef } from 'react';
import { editorKeyAction, focusIsElsewhere } from './editorKeys.js';

/**
 * Keyboard of the Track-Editor page. `enabled` only while the page is visible;
 * `rootRef` is its element; `onAction` gets the actions of editorKeyAction.
 */
export function useTrackEditorKeys({ enabled, rootRef, onAction }) {
    const actionRef = useRef(onAction);
    useEffect(() => {
        actionRef.current = onAction;
    });

    useEffect(() => {
        if (!enabled) return undefined;
        const onKeyDown = (e) => {
            if (e.defaultPrevented) return;
            if (focusIsElsewhere(document.activeElement, rootRef.current, document.body)) return;
            if (document.querySelector('[role="menu"]')) return;
            const action = editorKeyAction(e);
            if (!action) return;
            // Also keeps Space from pressing the button that has the focus.
            e.preventDefault();
            if (action.type !== 'none') actionRef.current(action);
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [enabled, rootRef]);
}
