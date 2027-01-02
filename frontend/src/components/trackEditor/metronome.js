/**
 * Metronome of the Track-Editor: a click on every beat of the shown grid, on the clock that
 * plays the track. A timer only looks a little ahead; when a click sounds is decided by the
 * AudioContext, so a busy page does not make it stumble.
 */
const TICK_MS = 25;
const AHEAD_S = 0.1;
// A beat this late still clicks, a later one is left out.
const LATE_S = 0.03;
// The track time of a jump target is a sum: it may end up a hair behind the beat.
const EDGE_S = 0.002;
// Track and context clock run side by side; a larger step between them is a jump.
const JUMP_S = 0.001;
const CLICK_S = 0.03;
const CLICK_LEVEL = 0.5;
const SILENCE = 0.001;
const FIRST_HZ = 1500;
const OTHER_HZ = 1000;

const indexFrom = (beats, time) => {
    let low = 0;
    let high = beats.length;
    while (low < high) {
        const mid = (low + high) >> 1;
        if (beats[mid].time < time) low = mid + 1;
        else high = mid;
    }
    return low;
};

/**
 * `player` is the WebAudioPlayer of wavesurfer: the clicks go through its gain node and so
 * have the volume of the track. `getBeats()` are the beats of computeBeats, `getEnd()` is
 * where a running loop jumps back (Infinity without one). Call `update()` after either
 * changed and `stop()` at the end.
 */
export function createMetronome({ player, getBeats, getEnd, timers = globalThis }) {
    const context = player.audioContext;
    let timer = null;
    // Context time minus track time, null while nothing plays.
    let offset = null;
    // Beats before this track time are dealt with.
    let from = 0;
    let planned = [];
    // Track time of the last click that was heard since the last jump.
    let heard = null;
    // The same, from a change of the grid until the next click is heard, else null.
    let heardBefore = null;

    const settle = () => {
        const now = context.currentTime;
        for (const click of planned) {
            if (click.at > now) continue;
            heard = click.time;
            heardBefore = null;
        }
        planned = planned.filter((click) => click.at > now);
    };
    const cancel = () => {
        settle();
        planned.forEach((click) => click.out.disconnect());
        planned = [];
    };
    const click = (beat, at) => {
        const tone = context.createOscillator();
        const out = context.createGain();
        tone.frequency.value = beat.isDownbeat ? FIRST_HZ : OTHER_HZ;
        out.gain.setValueAtTime(CLICK_LEVEL, at);
        out.gain.exponentialRampToValueAtTime(SILENCE, at + CLICK_S);
        tone.connect(out);
        out.connect(player.gainNode);
        tone.start(at);
        tone.stop(at + CLICK_S);
        tone.onended = () => out.disconnect();
        planned.push({ time: beat.time, at, out });
    };
    // A grid that moved on a little would click twice for the same beat.
    const isEcho = (beats, i) => {
        const near = beats[i + 1] ?? beats[i - 1];
        if (heardBefore === null || !near) return false;
        const gap = Math.abs(near.time - beats[i].time);
        return Math.abs(beats[i].time - heardBefore) < gap / 2;
    };

    const plan = () => {
        if (player.paused) return;
        const now = context.currentTime;
        const position = player.currentTime;
        if (offset === null || Math.abs(now - position - offset) > JUMP_S) {
            cancel();
            heard = null;
            heardBefore = null;
            offset = now - position;
            from = position - EDGE_S;
        }
        settle();
        const beats = getBeats();
        const end = Math.min(position + AHEAD_S, getEnd());
        for (let i = indexFrom(beats, from); i < beats.length && beats[i].time < end; i += 1) {
            const at = offset + beats[i].time;
            if (at >= now - LATE_S && !isEcho(beats, i)) click(beats[i], Math.max(now, at));
        }
        from = Math.max(from, end);
    };
    const pause = () => {
        timers.clearInterval(timer);
        timer = null;
        cancel();
        offset = null;
    };
    const play = () => {
        if (timer === null) timer = timers.setInterval(plan, TICK_MS);
        plan();
    };

    const stops = [player.on('play', play), player.on('pause', pause), player.on('seeking', plan)];
    if (!player.paused) play();

    return {
        update: () => {
            if (offset === null) return;
            cancel();
            heardBefore = heard;
            from = player.currentTime - EDGE_S;
            plan();
        },
        stop: () => {
            stops.forEach((off) => off());
            pause();
        },
    };
}
