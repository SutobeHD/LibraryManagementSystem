// Saves one part (cue lists, beatgrids) of the Track-Editor page (`/api/track-edits`), pure:
// client, storage and clock are handed in. One entry per library and track; one request at
// a time.
//
// An unsaved list lies in `storage` before its request goes out and leaves it only after
// the answer, so a crash, a reload or a backend that is gone loses nothing. Of several
// edits the newest list wins; an answer only ever touches the entry it was asked for.
// Nothing goes out before the backend has named the library it holds: the page learns late
// of a switch, and a list saved in the wrong library would look saved and be lost.
//
// `entry.status`: 'idle' nothing to save | 'waiting' | 'saving' | 'failed' tries again by
// itself | 'stuck' the server refuses it | 'conflict' only the user can decide.
// `entry.lost`: stuck because the library does not have the track any more (lostEdits.js).

import { sameCues, withReadonly } from './cueModel.js';

// Lists sent without an answer that are remembered, to know our own edit again.
const MAX_SENT = 5;
// The routes' own words (app/track_edits/routes.py `_known`); any other 404 is not about
// the track.
const TRACK_GONE = 'track not found';

const keyOf = (library, trackId) => `${library}|${trackId}`;

// No answer at all, or one that says nothing about the edit: a dead session or a backend
// that is starting up.
export const PASSING = new Set([401, 408, 429, 502, 503, 504]);

function readError(err) {
    const status = err?.response?.status ?? 0;
    const detail = err?.response?.data?.detail;
    let message = typeof detail === 'string' ? detail : detail?.message;
    if (!message && !status) message = 'The backend does not answer';
    if (!message && status === 401) message = 'The session has expired, restart the app';
    return { status, detail, message: message || err?.message || `Error ${status}` };
}

const asItIs = (items) => items;

/**
 * The defaults are those of the cue lists. Another part has its own `same` (two lists, in
 * order or not), `prefix` and `pack` / `unpack` in the storage, and its name in the log.
 * `merge(items, other)` keeps what only Rekordbox may change, as in `other`; null for a
 * part without such entries.
 */
export function createSaveQueue({
    client,
    storage,
    clock,
    retryMs,
    log = () => {},
    onReplaced = () => {},
    onTrouble = () => {},
    same = sameCues,
    merge = withReadonly,
    prefix = 'lms.trackEdits.pending|',
    what = 'cue edit',
    pack = asItIs,
    unpack = asItIs,
}) {
    const entries = new Map();
    const listeners = new Set();
    let library = '';
    let busy = false;
    let timer = null;
    let order = 0;
    let idleWaiters = [];
    let marksCache = { signature: '', library: '', marks: new Map() };

    const emit = () => listeners.forEach((fn) => fn());
    const get = (lib, trackId) => entries.get(keyOf(lib, trackId)) || null;
    const patch = (entry, changes) => {
        // Whatever happens to an entry, `lost` has to be found out again.
        const next = { ...entry, lost: false, ...changes };
        entries.set(keyOf(entry.library, entry.trackId), next);
        return next;
    };

    // ---------------------------------------------------------------- storage

    const mapSent = (sent, fn) => sent.map((s) => (s === 'discard' ? s : fn(s)));
    const storageKey = (e) => prefix + keyOf(e.library, e.trackId);

    function persist(e) {
        try {
            if (!e.dirty) {
                storage.removeItem(storageKey(e));
                return;
            }
            const { library: lib, trackId, op, rev, base_token } = e;
            const title = e.title || undefined;
            const items = pack(e.items);
            const sent = mapSent(e.sent, pack);
            storage.setItem(
                storageKey(e),
                JSON.stringify({ library: lib, trackId, title, op, items, rev, base_token, sent })
            );
        } catch (err) {
            // Full or blocked: the edit is still saved below, it only has no safety net.
            log(`unsaved ${what} not kept in localStorage`, err);
        }
    }

    function restore(lib) {
        let keys = [];
        try {
            keys = Array.from({ length: storage.length }, (_, i) => storage.key(i));
        } catch (err) {
            log(`unsaved ${what}s not readable`, err);
        }
        for (const key of keys) {
            if (!key?.startsWith(`${prefix}${lib}|`)) continue;
            try {
                const kept = JSON.parse(storage.getItem(key));
                if (kept.library !== lib || get(lib, kept.trackId)?.dirty) continue;
                if (!Array.isArray(kept.items)) throw new Error('no list');
                entries.set(keyOf(lib, kept.trackId), {
                    ...blank(lib, String(kept.trackId)),
                    title: typeof kept.title === 'string' ? kept.title : '',
                    op: kept.op === 'discard' ? 'discard' : 'put',
                    items: unpack(kept.items),
                    rev: kept.rev,
                    base_token: kept.base_token,
                    sent: Array.isArray(kept.sent) ? mapSent(kept.sent, unpack) : [],
                    dirty: true,
                    status: 'waiting',
                    order: ++order,
                });
            } catch (err) {
                log(`unsaved ${what} ${key} is not readable`, err);
            }
        }
    }

    // ---------------------------------------------------------------- entries

    const blank = (lib, trackId) => ({
        library: lib,
        trackId,
        title: '', // '' while it is not known
        part: null, // the last answer of the server
        items: [], // what the page shows
        rev: 0,
        base_token: null,
        version: 0,
        op: 'put',
        dirty: false,
        rebase: false,
        sent: [],
        status: 'idle',
        lost: false,
        message: '',
        conflict: null,
        attempts: 0,
        retryAt: 0,
        order: 0,
    });

    /** The server's state becomes the entry's; the same list keeps its array. */
    function settle(e, part) {
        return patch(e, {
            part,
            items: same(e.items, part.items) ? e.items : part.items,
            rev: part.rev,
            base_token: part.base_token,
            op: 'put',
            dirty: false,
            rebase: false,
            sent: [],
            status: 'idle',
            message: '',
            conflict: null,
            attempts: 0,
            retryAt: 0,
        });
    }

    /** Takes a state the user did not make here; Undo must not bring the old one back. */
    function replace(e, part) {
        const next = settle(e, part);
        persist(next);
        if (next.items !== e.items) onReplaced(e.library, e.trackId);
        return next;
    }

    const wait = (e, changes = {}) =>
        patch(e, { status: 'waiting', message: '', attempts: 0, retryAt: 0, ...changes });

    // ---------------------------------------------------------------- sending

    const isSendable = (e) =>
        e.dirty && e.library === library && (e.status === 'waiting' || e.status === 'failed');

    function nextDue() {
        return [...entries.values()]
            .filter((e) => isSendable(e) && e.retryAt <= clock.now())
            .sort((a, b) => a.order - b.order)[0];
    }

    function pump() {
        clearTimer();
        if (busy) return;
        const e = library ? nextDue() : null;
        if (e) {
            send(e);
            return;
        }
        const waiters = idleWaiters;
        idleWaiters = [];
        waiters.forEach((resolve) => resolve());
        const later = [...entries.values()].filter(isSendable).map((p) => p.retryAt);
        if (later.length)
            timer = clock.setTimeout(pump, Math.max(0, Math.min(...later) - clock.now()));
    }

    function clearTimer() {
        if (timer !== null) clock.clearTimeout(timer);
        timer = null;
    }

    /** Why nothing may go out for `e` right now, '' when its library is the open one. */
    async function whyNotNow(e) {
        try {
            const open = await client.library();
            return open === e.library ? '' : 'The library of this edit is not open';
        } catch (err) {
            return readError(err).message;
        }
    }

    async function send(e) {
        busy = true;
        const { version, op } = e;
        const own = op === 'discard' ? 'discard' : e.items;
        persist(
            patch(e, {
                // A retry by itself keeps the text of the last failure on screen.
                status: e.status === 'failed' ? 'failed' : 'saving',
                sent: [...e.sent.filter((s) => s !== own), own].slice(-MAX_SENT),
            })
        );
        emit();
        try {
            const reason = await whyNotNow(e);
            if (reason) {
                pause(get(e.library, e.trackId), reason);
                return;
            }
            const part =
                op === 'discard'
                    ? await client.discard(e.trackId, e.rev)
                    : await client.put(e.trackId, {
                          rev: e.rev,
                          base_token: e.base_token,
                          items: e.items,
                      });
            answered(get(e.library, e.trackId), version, part);
        } catch (err) {
            await refused(get(e.library, e.trackId), version, readError(err));
        } finally {
            busy = false;
            emit();
            pump();
        }
    }

    function answered(e, version, part) {
        if (e.version === version) {
            persist(settle(e, part));
            return;
        }
        // Edited meanwhile: the newer list goes next, on the state just saved.
        const moved = {
            part,
            rev: part.rev,
            base_token: part.base_token,
            rebase: false,
            sent: [],
        };
        persist(e.status === 'conflict' ? patch(e, moved) : wait(e, moved));
    }

    /** Tries again later by itself. */
    function pause(e, message) {
        const step = Math.min(e.attempts, retryMs.length - 1);
        patch(e, {
            status: 'failed',
            message,
            attempts: e.attempts + 1,
            retryAt: clock.now() + retryMs[step],
        });
    }

    async function refused(e, version, { status, detail, message }) {
        // The library was switched while the request ran: the answer may be about the new
        // one. It is sent again once this one is back.
        if (e.library !== library) {
            wait(e, { attempts: 1 });
            return;
        }
        if (!status || PASSING.has(status)) {
            pause(e, message);
            return;
        }
        if (status === 409 && detail?.current) {
            conflicting(e, detail, message);
            return;
        }
        if (status === 422 && e.rebase) {
            await takeReadonlyCues(e);
            return;
        }
        if (e.version !== version) {
            // Not about the list as it is now.
            wait(e);
            return;
        }
        if (status === 404 && e.op === 'discard') {
            // The track has left the library, and its edit with it: nothing left to undo.
            forget(e);
            return;
        }
        if (status === 404 && detail === TRACK_GONE) {
            // The backend may have opened another library since the request went out.
            const reason = await whyNotNow(e);
            const now = get(e.library, e.trackId);
            if (now !== e || e.library !== library) {
                if (now.status === 'saving' || now.status === 'failed') wait(now);
                return;
            }
            if (reason) {
                pause(e, reason);
                return;
            }
            log(`${what} of track ${e.trackId} not saved: the track has left the library`);
            onTrouble(patch(e, { status: 'stuck', message, lost: true }));
            return;
        }
        log(`${what} of track ${e.trackId} refused (${status}): ${message}`);
        onTrouble(patch(e, { status: 'stuck', message }));
    }

    /** Nothing is left of the entry, here and in the storage. */
    function forget(e) {
        persist({ ...e, dirty: false });
        entries.delete(keyOf(e.library, e.trackId));
        onReplaced(e.library, e.trackId);
    }

    function conflicting(e, { reason, current }, message) {
        const isOurs = (sent) =>
            sent === 'discard' ? current.source === 'rekordbox' : same(sent, current.items);
        if (reason === 'rev' && current.state !== 'error' && e.sent.some(isOurs)) {
            // Our own edit arrived, only its answer did not.
            persist(
                wait(e, {
                    part: current,
                    rev: current.rev,
                    base_token: current.base_token,
                    sent: [],
                })
            );
            return;
        }
        if (reason !== 'rev' && reason !== 'base_moved') {
            onTrouble(patch(e, { status: 'stuck', message }));
            return;
        }
        if (e.op === 'discard') {
            // Nothing of the user's is at stake here: show what is there instead.
            const next = replace(e, current);
            onTrouble({ ...next, status: 'refused', message });
            return;
        }
        onTrouble(patch(e, { status: 'conflict', message, conflict: { reason, current } }));
    }

    /**
     * An edit kept on a changed Rekordbox state has to carry the read-only cues of that
     * state, and while an edit is stored the server shows only the edit's. Discarding it
     * shows them; the edit itself lies in `storage` meanwhile.
     */
    async function takeReadonlyCues(e) {
        persist(patch(e, { rebase: false, sent: [...e.sent, 'discard'] }));
        const later = (reason) => pause(patch(get(e.library, e.trackId), { rebase: true }), reason);
        const reason = await whyNotNow(e);
        if (reason) {
            later(reason);
            return;
        }
        try {
            const part = await client.discard(e.trackId, e.rev);
            const now = get(e.library, e.trackId);
            persist(
                wait(now, {
                    part,
                    items: merge(now.items, part.items),
                    rev: part.rev,
                    base_token: part.base_token,
                    sent: [],
                })
            );
        } catch (err) {
            later(readError(err).message);
        }
    }

    // ---------------------------------------------------------------- outside

    function change(e, changes) {
        const next = patch(e, { ...changes, version: e.version + 1, dirty: true, order: ++order });
        persist(next);
        emit();
        pump();
    }

    const queue = {
        get,
        subscribe(fn) {
            listeners.add(fn);
            return () => listeners.delete(fn);
        },

        /** Key of the open library, '' while none is loaded. Only its edits are sent. */
        setLibrary(next) {
            if (next === library) return;
            library = next;
            if (next) {
                restore(next);
                for (const e of [...entries.values()])
                    if (e.library === next && e.dirty && e.status !== 'conflict' && !e.lost)
                        wait(e, { attempts: 1 });
            }
            emit();
            pump();
        },

        /** This part of a GET. An unsaved edit stays, and so does a newer answer. */
        adopt(lib, trackId, part) {
            const e = get(lib, trackId);
            if (e?.dirty) {
                if (part.rev < (e.part?.rev ?? 0)) return;
                patch(e, { part });
            } else if (!e) {
                settle(blank(lib, trackId), part);
            } else {
                if (part.rev < e.rev) return;
                replace(e, part);
            }
            emit();
        },

        /** A new list for a track that was read before. `title` names it after a restart. */
        edit(lib, trackId, items, title = '') {
            const e = get(lib, trackId);
            if (!e) return;
            const undecided = e.status === 'conflict';
            change(e, {
                items,
                title: title || e.title,
                op: 'put',
                ...(undecided ? {} : { status: 'waiting', message: '', attempts: 0, retryAt: 0 }),
            });
        },

        /** Back to the Rekordbox state. `rev` for an edit that cannot be read (GET 500). */
        discard(lib, trackId, rev = null) {
            const e = get(lib, trackId) || blank(lib, trackId);
            change(e, {
                op: 'discard',
                rev: rev ?? e.conflict?.current.rev ?? e.rev,
                conflict: null,
                rebase: false,
                status: 'waiting',
                message: '',
                attempts: 0,
                retryAt: 0,
            });
        },

        /** The user's Retry. An undecided conflict stays one: that is for `resolve`. */
        retry(lib, trackId) {
            const e = get(lib, trackId);
            if (!e?.dirty || e.status === 'conflict' || e.status === 'saving') return;
            wait(e, { attempts: Math.min(1, e.attempts) });
            emit();
            pump();
        },

        /**
         * Rekordbox changed the track after the edit was saved (`base_changed`): offers the
         * same choice as a conflict.
         */
        offerNewBase(lib, trackId) {
            const e = get(lib, trackId);
            if (!e?.part || e.dirty) return;
            patch(e, { conflict: { reason: 'base_moved', current: e.part } });
            emit();
        },

        /** The user's answer to `entry.conflict`; `keep` false takes the other state. */
        resolve(lib, trackId, keep, title = '') {
            const e = get(lib, trackId);
            if (!e?.conflict) return;
            const { reason, current } = e.conflict;
            const moved = reason === 'base_moved';
            const rebase = !!merge && moved && current.source === 'app';
            if (keep) {
                change(e, {
                    title: title || e.title,
                    op: 'put',
                    rev: current.rev,
                    base_token: moved ? current.current_token : current.base_token,
                    items: !merge || rebase ? e.items : merge(e.items, current.items),
                    rebase,
                    conflict: null,
                    status: 'waiting',
                    message: '',
                    attempts: 0,
                    retryAt: 0,
                });
            } else if (moved && !e.dirty) {
                // The other state of a saved edit is Rekordbox's own.
                onReplaced(lib, trackId);
                queue.discard(lib, trackId);
            } else {
                replace(e, current);
                emit();
            }
        },

        /** The user left the choice open: a saved edit stays saved, an unsaved one unsaved. */
        postpone(lib, trackId) {
            const e = get(lib, trackId);
            if (!e?.conflict || e.dirty) return;
            patch(e, { conflict: null });
            emit();
        },

        /** Unsaved edits whose track has left `lib`; none while another library is open. */
        lost(lib) {
            if (lib !== library) return [];
            return [...entries.values()].filter((e) => e.library === lib && e.lost);
        },

        /** Throws an entry of `lost` away, unless anything happened to it since. */
        drop(e) {
            if (!queue.lost(e.library).includes(e)) return;
            forget(e);
            emit();
        },

        /** The backend is back: no pause any more. */
        kick() {
            for (const e of [...entries.values()])
                if (e.status === 'failed' && e.retryAt) patch(e, { retryAt: 0 });
            pump();
        },

        /** Sends what can be sent now; resolves when that was tried. */
        flush() {
            return new Promise((resolve) => {
                idleWaiters.push(resolve);
                queue.kick();
            });
        },

        /**
         * What is known here about the tracks of `lib`: Map of track id to 'edited',
         * 'unsaved' or 'none'. The same Map as long as nothing changed.
         */
        marks(lib) {
            const marks = new Map();
            for (const e of entries.values()) {
                if (e.library !== lib) continue;
                if (e.dirty) marks.set(e.trackId, 'unsaved');
                else if (e.part) marks.set(e.trackId, e.part.source === 'app' ? 'edited' : 'none');
            }
            const signature = JSON.stringify([...marks]);
            if (marksCache.library !== lib || marksCache.signature !== signature)
                marksCache = { library: lib, signature, marks };
            return marksCache.marks;
        },
    };
    return queue;
}
