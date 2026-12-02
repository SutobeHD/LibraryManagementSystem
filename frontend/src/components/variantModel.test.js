/**
 * node --test frontend/src/components/variantModel.test.js
 *
 * Pure helpers of the Versions panel — no DOM, no resolver needed. The load-bearing
 * cases: a link below 0.5 never gets a row, the canonical always does, and an
 * unscanned track (cluster null) is told apart from one without other versions.
 */

import assert from 'node:assert/strict';
import test from 'node:test';

import {
    STATE_CLUSTER,
    STATE_SINGLE,
    STATE_UNSCANNED,
    TIER_AUTO,
    TIER_HIDDEN,
    TIER_SUGGESTED,
    clusterSummary,
    confidenceTier,
    formatLength,
    trackIdOf,
    variantLabelText,
    visibleMembers,
} from './variantModel.js';

const member = (id, confidence, extra = {}) => ({
    track_id: id,
    variant_label: 'original',
    remixer: null,
    confidence,
    canonical: false,
    pinned: false,
    ...extra,
});

test('confidenceTier splits at 0.75 and 0.5', () => {
    assert.equal(confidenceTier(0.75), TIER_AUTO);
    assert.equal(confidenceTier(1), TIER_AUTO);
    assert.equal(confidenceTier(0.74), TIER_SUGGESTED);
    assert.equal(confidenceTier(0.55), TIER_SUGGESTED);
    assert.equal(confidenceTier(0.5), TIER_SUGGESTED);
    assert.equal(confidenceTier(0.49), TIER_HIDDEN);
    assert.equal(confidenceTier(0), TIER_HIDDEN);
    assert.equal(confidenceTier(undefined), TIER_HIDDEN);
    assert.equal(confidenceTier('x'), TIER_HIDDEN);
});

test('variantLabelText puts the remixer in front of the label', () => {
    assert.equal(variantLabelText('extended', null), 'Extended');
    assert.equal(variantLabelText('remix', 'Skone'), 'Skone Remix');
    assert.equal(variantLabelText('vip', '  '), 'VIP');
    assert.equal(variantLabelText(undefined, null), 'Original');
    assert.equal(variantLabelText('future-label', null), 'future-label');
});

test('visibleMembers keeps the canonical and drops links below 0.5', () => {
    const cluster = {
        members: [
            member('1', 0.0, { canonical: true }),
            member('2', 0.75),
            member('3', 0.55),
            member('4', 0.3),
        ],
    };
    assert.deepEqual(
        visibleMembers(cluster).map((m) => m.track_id),
        ['1', '2', '3']
    );
    assert.deepEqual(visibleMembers(null), []);
    assert.deepEqual(visibleMembers({}), []);
});

test('clusterSummary tells unscanned, single and cluster apart', () => {
    assert.deepEqual(clusterSummary(null), {
        state: STATE_UNSCANNED,
        versions: 0,
        auto: 0,
        suggested: 0,
    });
    // A scanned track with no other version: its own row, confidence 0.0.
    assert.equal(clusterSummary({ members: [member('9', 0)] }).state, STATE_SINGLE);
    const summary = clusterSummary({
        members: [
            member('1', 0.75, { canonical: true }),
            member('2', 0.75),
            member('3', 0.55),
            member('4', 0.2),
        ],
    });
    assert.deepEqual(summary, { state: STATE_CLUSTER, versions: 3, auto: 1, suggested: 1 });
    // Only hidden links left: nothing to group.
    assert.equal(
        clusterSummary({ members: [member('1', 0.3, { canonical: true }), member('2', 0.3)] })
            .state,
        STATE_SINGLE
    );
});

test('formatLength renders m:ss and a dash for unknown', () => {
    assert.equal(formatLength(0), '-');
    assert.equal(formatLength(null), '-');
    assert.equal(formatLength(65), '1:05');
    assert.equal(formatLength(421.9), '7:01');
});

test('trackIdOf reads id or ID as a string', () => {
    assert.equal(trackIdOf({ id: 12 }), '12');
    assert.equal(trackIdOf({ ID: '34' }), '34');
    assert.equal(trackIdOf({ id: '' }), null);
    assert.equal(trackIdOf(null), null);
});
