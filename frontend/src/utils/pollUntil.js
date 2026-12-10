// Ask `check` again until it gives a truthy result or `timeoutMs` has passed.
//
// Resolves to that result, or `null` once the time is up. A `check` that throws
// counts as "not yet". `now` and `sleep` are injectable for tests.
export async function pollUntil(check, { intervalMs, timeoutMs, now = Date.now, sleep }) {
    const wait = sleep ?? ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    const deadline = now() + timeoutMs;
    for (;;) {
        let result = null;
        try {
            result = await check();
        } catch (_err) {
            // Not reachable yet; the next round asks again.
            result = null;
        }
        if (result) return result;
        if (now() >= deadline) return null;
        await wait(intervalMs);
    }
}
