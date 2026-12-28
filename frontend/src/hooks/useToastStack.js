/**
 * The open toasts after the rules of `utils/toastRules`, for `ToastHost` only.
 *
 * Works on the store of react-hot-toast, so every `toast.*` call in the app follows the
 * rules without being changed. The library runs the time of a call with its own
 * `duration`; this hook runs the time of all others (the store does not tell them apart,
 * hence the TOAST_NO_DURATION_MS mark).
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import toast, { useToaster, useToasterStore } from 'react-hot-toast';
import { TOAST_NO_DURATION_MS } from '../config/constants.js';
import {
    amend,
    capStore,
    collapse,
    durationFor,
    isPinned,
    lostPinned,
} from '../utils/toastRules.js';

const TOASTER_OPTIONS = { duration: TOAST_NO_DURATION_MS };

// Writes a toast back under its id. The mark must not become the call's own duration.
const putBack = (box) =>
    toast(box.message, {
        ...box,
        duration: box.duration === TOAST_NO_DURATION_MS ? undefined : box.duration,
    });

/** @returns {{ toasts: object[], hold: (held: boolean) => void }} `hold(true)` stops the time. */
export const useToastStack = () => {
    const { toasts, handlers } = useToaster(TOASTER_OPTIONS);
    const { pausedAt } = useToasterStore();
    const [held, hold] = useState(false);
    const pinned = useRef([]);
    const latestHandlers = useRef(handlers);

    const { toasts: collapsed, changed, removed } = collapse(toasts);
    const merged = collapsed.map((box) => amend(box, pausedAt));
    const updated = merged.filter(
        (box, i) => box !== collapsed[i] || changed.includes(collapsed[i])
    );
    const dropped = new Set(capStore(merged));

    // Layout effect: the store follows before the next message can arrive.
    useLayoutEffect(() => {
        latestHandlers.current = handlers;
        const lost = lostPinned(pinned.current, toasts);
        const boxes = [...lost, ...merged];
        const surplus = capStore(boxes);
        pinned.current = boxes.filter(isPinned);
        [...removed, ...surplus].forEach((id) => toast.remove(id));
        [...lost, ...updated.filter((box) => !surplus.includes(box.id))].forEach(putBack);
    });

    useEffect(() => {
        if (!held) return undefined;
        latestHandlers.current.startPause();
        return () => latestHandlers.current.endPause();
    }, [held]);

    useEffect(() => {
        if (pausedAt) return undefined;
        const now = Date.now();
        const timers = toasts
            .filter((box) => box.visible && box.duration === TOAST_NO_DURATION_MS)
            .map((box) => [box.id, durationFor(box) + box.pauseDuration - (now - box.createdAt)])
            .filter(([, left]) => left !== Infinity)
            .map(([id, left]) => setTimeout(() => toast.dismiss(id), Math.max(0, left)));
        return () => timers.forEach(clearTimeout);
    }, [toasts, pausedAt]);

    return { toasts: merged.filter((box) => !dropped.has(box.id)), hold };
};
