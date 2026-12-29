// Animation-frame loop that runs only while the player plays. At rest it asks for no frames at
// all; one single frame per change (seek, zoom, scroll) is enough to follow a paused player.

// `step` draws one frame. At most one frame is outstanding at any time.
export function createFrameLoop({ step, request, cancel }) {
    let frameId = null;
    let running = false;

    const tick = () => {
        frameId = running ? request(tick) : null;
        step();
    };

    return {
        start() {
            if (running) return;
            running = true;
            // A single frame that is already due becomes the first one of the loop.
            if (frameId === null) frameId = request(tick);
        },
        stop() {
            running = false;
            if (frameId !== null) cancel(frameId);
            frameId = null;
        },
        // One frame. Several calls before it is drawn share it; a running loop draws anyway.
        once() {
            if (frameId === null) frameId = request(tick);
        },
    };
}

const PLAY_STATE_EVENTS = ['play', 'pause', 'finish'];
const POSITION_EVENTS = ['seeking', 'timeupdate', 'scroll', 'zoom', 'redraw'];

// Ties `loop` to a WaveSurfer: runs while it plays, one frame per position change while it rests,
// nothing at all while `isActive()` is false (view hidden).
//  - update(): call when isActive() changed
//  - dispose(): removes every listener and stops the loop
export function followPlayer(ws, loop, isActive) {
    const single = () => {
        if (isActive()) loop.once();
    };
    // Asks the player instead of trusting the event: another listener of the same event may have
    // started or stopped it again already.
    const update = () => {
        if (isActive() && ws.isPlaying()) {
            loop.start();
        } else {
            loop.stop();
            single();
        }
    };
    const unsubscribers = [
        ...PLAY_STATE_EVENTS.map((event) => ws.on(event, update)),
        ...POSITION_EVENTS.map((event) => ws.on(event, single)),
    ];
    update();
    return {
        update,
        dispose() {
            unsubscribers.forEach((unsubscribe) => unsubscribe());
            loop.stop();
        },
    };
}
