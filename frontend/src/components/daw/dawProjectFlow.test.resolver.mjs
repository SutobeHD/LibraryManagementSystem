/**
 * ESM resolver hook for `dawProjectFlow.test.js`. Registered via Node's `--import` flag on the
 * test command; the mapping itself lives in `dawProjectFlow.test.resolver-impl.mjs`.
 */
import { register } from 'node:module';

register(new URL('./dawProjectFlow.test.resolver-impl.mjs', import.meta.url));
