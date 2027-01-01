import React, { useLayoutEffect, useRef } from 'react';
import { MAX_NAME } from './cueModel';

const openMenu = () => document.querySelector('[data-context-menu="true"]');

/**
 * The name of a cue as a text field, in place of the name. Enter or a click elsewhere
 * saves (`onSave(name)`), Escape and an unchanged name do not (`onCancel()`).
 */
const CueNameField = ({ name, onSave, onCancel }) => {
    const ref = useRef(null);
    // What the field made of `name`: it drops line breaks.
    const shown = useRef('');
    const done = useRef(false);
    const waiting = useRef(null);

    useLayoutEffect(() => {
        const el = ref.current;
        done.current = false;
        shown.current = el.value;
        el.focus();
        el.select();
        return () => {
            // Taking a focused field away blurs it: that must not save.
            done.current = true;
            waiting.current?.disconnect();
        };
    }, []);

    const finish = (save) => {
        if (done.current) return;
        done.current = true;
        const { value } = ref.current;
        if (save && value !== shown.current) onSave(value);
        else onCancel();
    };

    // A click in the app's menu for text fields takes the focus, and it is lost when the
    // menu closes. A click beside the menu has closed it before the field loses the focus.
    const waitFor = (menu) => {
        waiting.current?.disconnect();
        waiting.current = new MutationObserver((_, observer) => {
            if (menu.isConnected) return;
            observer.disconnect();
            if (!done.current) ref.current?.focus();
        });
        waiting.current.observe(document.body, { childList: true });
    };

    return (
        <input
            ref={ref}
            type="text"
            defaultValue={name}
            maxLength={MAX_NAME}
            aria-label="Cue name"
            onKeyDown={(e) => {
                if (e.nativeEvent.isComposing) return;
                if (e.key === 'Enter') finish(true);
                // An open menu closes first.
                else if (e.key === 'Escape' && !openMenu()) finish(false);
            }}
            onBlur={() => {
                const menu = openMenu();
                if (menu) waitFor(menu);
                else finish(true);
            }}
            className="w-full min-w-0 h-[18px] px-1 bg-mx-input border border-amber2 rounded-mx-xs text-[11px] text-ink-primary focus:outline-none"
        />
    );
};

export default CueNameField;
