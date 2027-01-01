// Frees everything a WaveSurfer with `backend: 'WebAudio'` holds. WaveSurfer 7.12 treats its own
// WebAudioPlayer as external media, so destroy() returns before it touches the player: the
// AudioContext stays open and keeps the decoded track — one more per mount, until the app restarts.

function closeContext(context) {
    if (typeof context?.close !== 'function' || context.state === 'closed') return;
    // Rejects when somebody else closed it in the meantime — nothing left to free then.
    Promise.resolve(context.close()).catch(() => {});
}

// Destroys `ws` and closes its audio context. Accepts a missing player and a plain media element.
// Abort a running load BEFORE this call: closing the context rejects a decode still in flight.
export function releasePlayer(ws) {
    if (!ws) return;
    // Has to be read first: a destroyed WaveSurfer gives no guarantee to still hand it out.
    const player = ws.getMediaElement?.();
    try {
        ws.destroy();
    } finally {
        if (player && 'buffer' in player) player.buffer = null;
        closeContext(player?.audioContext);
    }
}
