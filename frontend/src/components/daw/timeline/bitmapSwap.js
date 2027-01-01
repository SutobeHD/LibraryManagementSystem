/**
 * Put `next` into the ref and free the bitmap it replaces. An ImageBitmap keeps
 * its pixels until close() or a garbage collection, about 2.6 MB per waveform.
 *
 * @param {{current: ImageBitmap|null}} ref
 * @param {ImageBitmap|null} next
 */
export function swapBitmap(ref, next) {
    const old = ref.current;
    ref.current = next;
    if (old && old !== next) old.close();
}
