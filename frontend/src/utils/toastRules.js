/**
 * Rules for the short messages (toasts), without React and without the store.
 *
 * Every list is newest first, the order react-hot-toast keeps. Extra fields the host
 * adds to a toast: `count` (repeats merged into it) and `boxKey` (React key that
 * survives a merge). Fields a call may add: `level`, `details`, `action`.
 */
import {
    TOAST_DURATION_MS,
    TOAST_MAX_STORED,
    TOAST_MAX_VISIBLE,
    TOAST_NO_DURATION_MS,
} from '../config/constants.js';

/**
 * 'success' | 'info' | 'warning' | 'error' | 'loading'. A `level` counts for plain toasts
 * only: updating a toast by id keeps its old extra fields, so a type of its own wins.
 */
export const levelOf = (toast) =>
    toast.type === 'success' || toast.type === 'error' || toast.type === 'loading'
        ? toast.type
        : (toast.level ?? 'info');

/**
 * Text of a message, or null for JSX and message functions. A FastAPI 422 `detail` is
 * a list of `{msg, ...}`; as a React child it would take the whole app down. Only `msg`
 * is read: the entries also echo the request input.
 */
export const plainText = (message) => {
    if (typeof message === 'string') return message;
    if (typeof message === 'number') return String(message);
    if (Array.isArray(message)) {
        const parts = message.map((part) => (typeof part === 'string' ? part : part?.msg));
        return parts.length && parts.every((part) => typeof part === 'string')
            ? parts.join('; ')
            : null;
    }
    return typeof message?.msg === 'string' ? message.msg : null;
};

const isOpen = (toast) => toast.visible !== false && !toast.dismissed;

const callDuration = (toast) =>
    toast.duration && toast.duration !== TOAST_NO_DURATION_MS ? toast.duration : null;

/** The call asked for "stays until closed". Never pushed out by other messages. */
export const isPinned = (toast) => levelOf(toast) !== 'loading' && callDuration(toast) === Infinity;

const isRichError = (toast) => levelOf(toast) === 'error' && Boolean(toast.details || toast.action);

/** Milliseconds a box stays; Infinity = until closed (or, for loading, resolved). */
export const durationFor = (toast) => {
    const level = levelOf(toast);
    if (level === 'loading') return Infinity;
    return callDuration(toast) ?? (isRichError(toast) ? Infinity : TOAST_DURATION_MS[level]);
};

// react-hot-toast numbers the toasts that came without an id ("1", "2", ...).
const hasOwnId = (toast) => !/^\d+$/.test(toast.id);

// Never merged: a box with its own id (the caller updates it), a loading box (its id is
// resolved later) and a box with a button (each button belongs to its own event).
const mergeKey = (toast) => {
    const text = plainText(toast.message);
    if (text === null || hasOwnId(toast) || toast.action) return null;
    const level = levelOf(toast);
    return level === 'loading' ? null : JSON.stringify([level, isPinned(toast), text]);
};

/**
 * Corrects two things react-hot-toast carries over; returns `toast` itself if there are none.
 * - An update by id keeps the old `duration`: it would end a loading box, and Infinity would
 *   pin the result that follows.
 * - The end of a pause adds the whole pause to every box, also to one that came during it.
 */
export const amend = (toast, pausedAt) => {
    const keptDuration = levelOf(toast) === 'loading' && toast.duration !== TOAST_NO_DURATION_MS;
    const cameInPause = toast.createdAt > pausedAt && !toast.pauseDuration;
    if (!keptDuration && !cameInPause) return toast;
    return {
        ...toast,
        ...(keptDuration && { duration: TOAST_NO_DURATION_MS }),
        ...(cameInPause && { pauseDuration: pausedAt - toast.createdAt }),
    };
};

/**
 * Merges open boxes with the same level and text into the newest one, so the time
 * starts again. Returns the open boxes, the changed ones and the ids that go.
 */
export const collapse = (toasts) => {
    const groups = new Map();
    for (const toast of toasts.filter(isOpen)) {
        const key = mergeKey(toast) ?? toast;
        if (groups.has(key)) groups.get(key).push(toast);
        else groups.set(key, [toast]);
    }
    const merged = [];
    const changed = [];
    const removed = [];
    for (const group of groups.values()) {
        const [newest, ...older] = group;
        if (!older.length) {
            merged.push(newest);
            continue;
        }
        const oldest = older[older.length - 1];
        const box = {
            ...newest,
            count: group.reduce((sum, toast) => sum + (toast.count ?? 1), 0),
            boxKey: oldest.boxKey ?? oldest.id,
        };
        merged.push(box);
        changed.push(box);
        removed.push(...older.map((toast) => toast.id));
    }
    return { toasts: merged, changed, removed };
};

const dropRank = (toast) => {
    if (levelOf(toast) !== 'error') return 0;
    return isRichError(toast) ? 2 : 1;
};

/** Ids to drop so that at most `max` boxes stay: plain news first, oldest first. */
export const capStore = (toasts, max = TOAST_MAX_STORED) => {
    const surplus = toasts.length - max;
    if (surplus <= 0) return [];
    return toasts
        .filter((toast) => !isPinned(toast) && levelOf(toast) !== 'loading')
        .reverse()
        .sort((a, b) => dropRank(a) - dropRank(b))
        .slice(0, surplus)
        .map((toast) => toast.id);
};

/**
 * Pinned boxes that were open at the last look and are gone without a dismiss: more than
 * 20 messages in one tick, and the library cut them before the host ran.
 */
export const lostPinned = (remembered, toasts) => {
    const present = new Set(toasts.map((toast) => toast.id));
    return remembered.filter((toast) => !present.has(toast.id));
};

const showRank = (toast) => {
    if (isPinned(toast)) return 0;
    const level = levelOf(toast);
    return level === 'error' || level === 'loading' ? 1 : 2;
};

/** Boxes to show (pinned, then errors and loading, then the rest) and those behind "N more". */
export const splitVisible = (toasts, max = TOAST_MAX_VISIBLE) => {
    const sorted = [...toasts].sort((a, b) => showRank(a) - showRank(b));
    return { visible: sorted.slice(0, max), hidden: sorted.slice(max) };
};
