/**
 * node --test frontend/src/components/metadataFixer/fixerModel.test.js
 *
 * The selection rules of the metadata-fixer view. Load-bearing: a flag-only finding
 * can never be ticked or sent, an un-preselected one starts unticked, and the apply
 * body carries the `before` values the scan showed.
 */

import assert from 'node:assert/strict';
import test from 'node:test';

import {
    applySummary,
    csvFileName,
    defaultSelection,
    fieldChanges,
    groupByRule,
    groupState,
    needsReviewGate,
    revertSummary,
    selectedItems,
    setKeys,
    trackCount,
} from './fixerModel.js';

const m = (track, rule, extra = {}) => ({
    key: `${track}:${rule}`,
    track_id: String(track),
    rule_id: rule,
    applicable: true,
    preselect: true,
    note: '',
    before: { title: `0${track} - T${track}` },
    suggested: { title: `T${track}` },
    ...extra,
});

const report = {
    rules: [
        { rule_id: 1, name: 'artist_in_title_parens', active: true, count: 0 },
        { rule_id: 2, name: 'feat_in_title', active: false, count: 1 },
        { rule_id: 4, name: 'track_number_prefix', active: true, count: 2 },
        { rule_id: 6, name: 'smart_quotes', active: true, count: 1 },
    ],
    matches: [
        m(1, 4),
        m(2, 4),
        m(3, 2, {
            applicable: false,
            preselect: false,
            before: { title: 'A (feat. B)' },
            suggested: { title: 'A (feat. B)' },
        }),
        m(4, 6, { preselect: false, note: 'unicode_nfc_only' }),
    ],
};

test('default selection ticks preselected applicable findings only', () => {
    assert.deepEqual([...defaultSelection(report.matches)].sort(), ['1:4', '2:4']);
});

test('groups follow the rule order and drop empty rules', () => {
    const groups = groupByRule(report);
    assert.deepEqual(
        groups.map((g) => [g.rule_id, g.matches.length]),
        [
            [2, 1],
            [4, 2],
            [6, 1],
        ]
    );
    assert.equal(groups[1].label, 'Track number prefix');
});

test('a flag-only finding is never ticked nor sent', () => {
    const all = setKeys(new Set(), report.matches, true);
    assert.equal(all.has('3:2'), false);
    const forced = new Set(['3:2', '1:4']);
    assert.deepEqual(selectedItems(report.matches, forced), [
        { track_id: '1', rule_id: 4, before: { title: '01 - T1' } },
    ]);
});

test('group header state and untick', () => {
    const rule4 = report.matches.filter((x) => x.rule_id === 4);
    assert.equal(groupState(rule4, new Set(['1:4', '2:4'])), 'all');
    assert.equal(groupState(rule4, new Set(['1:4'])), 'some');
    assert.equal(groupState(rule4, new Set()), 'none');
    assert.equal(setKeys(new Set(['1:4', '2:4']), rule4, false).size, 0);
});

test('review gate counts tracks, not findings', () => {
    const items = [
        { track_id: '1', rule_id: 4, before: {} },
        { track_id: '1', rule_id: 6, before: {} },
        { track_id: '2', rule_id: 4, before: {} },
    ];
    assert.equal(trackCount(items), 2);
    assert.equal(needsReviewGate(50, 50), false);
    assert.equal(needsReviewGate(51, 50), true);
});

test('field changes list only what changes', () => {
    assert.deepEqual(fieldChanges(m(1, 4)), [{ field: 'title', before: '01 - T1', after: 'T1' }]);
    const two = m(5, 1, {
        before: { artist: '', title: 'Strobe (Deadmau5)' },
        suggested: { artist: 'Deadmau5', title: 'Strobe' },
    });
    assert.deepEqual(
        fieldChanges(two).map((c) => c.field),
        ['artist', 'title']
    );
});

test('summaries name skips, conflicts and files honestly', () => {
    // The backend's shape: the route's answer (`start`) and the job result both carry
    // the plan's skip list (app/main.py apply route, service.run_apply).
    const skipped = [{ track_id: '9', reason: 'changed_since_scan' }];
    const start = { job_id: 'j', total: 3, tracks: 2, skipped, write_tags: false };
    const result = {
        applied: 3,
        tracks_changed: 2,
        skipped,
        write_tags: false,
        stats: { stale: 0, aborted: false },
    };
    assert.equal(
        applySummary(start, result),
        '3 changes written to 2 tracks · 1 track skipped (changed since the scan).'
    );
    // a result without the list (job lost its payload) still names the route's skips
    assert.equal(
        applySummary(start, { ...result, skipped: undefined }),
        '3 changes written to 2 tracks · 1 track skipped (changed since the scan).'
    );
    assert.equal(
        revertSummary({ reverted: 2, left: 1, stats: { conflicts: 1, files_left: 0 } }),
        '2 changes reverted · 1 field kept (edited after the fix).'
    );
});

test('csv file name carries the local date', () => {
    assert.equal(csvFileName(new Date(2026, 11, 1)), 'metadata-fixer-scan-2026-12-01.csv');
});
