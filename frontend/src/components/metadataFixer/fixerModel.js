/**
 * fixerModel — the pure half of the metadata-fixer view (no React, no axios), so the
 * selection rules are testable with `node --test`.
 *
 * A finding (`match`) comes straight from `GET /api/metadata-fixer/scan`:
 * `{key, track_id, rule_id, applicable, preselect, note, title, artist, before, suggested}`.
 * Only `applicable` findings can be ticked; rule 2 ("feat.") only flags.
 */

export const RULE_LABELS = {
    1: { label: 'Artist in title brackets', hint: 'Empty artist, "Title (Artist)"' },
    2: { label: 'feat. in title', hint: 'Shown only — where "feat." belongs is not decided yet' },
    4: { label: 'Track number prefix', hint: '"01 - Intro" becomes "Intro"' },
    5: { label: 'HTML entities', hint: '"Rock &amp; Roll" becomes "Rock & Roll"' },
    6: {
        label: 'Typographic quotes & dashes',
        hint: 'Curly quotes and long dashes become plain ones',
    },
    7: {
        label: 'Artist repeated in title',
        hint: '"Artist - Title" by that artist becomes "Title"',
    },
    8: { label: 'Catalogue number in title', hint: '"Strobe [MAU5001]" becomes "Strobe"' },
};

export const NOTE_TEXT = {
    unicode_nfc_only:
        'Same letters, different bytes (Unicode NFC). Not ticked until the CDJ check is done.',
    artist_guess: 'The text in brackets is taken as the artist. Not ticked: check that it is one.',
};

export const ruleLabel = (ruleId) => RULE_LABELS[ruleId]?.label ?? `Rule ${ruleId}`;

/** Keys ticked by default: every applicable finding the detector preselects. */
export const defaultSelection = (matches) =>
    new Set(matches.filter((m) => m.applicable && m.preselect).map((m) => m.key));

/** Findings grouped by rule, in the report's rule order; empty rules left out. */
export const groupByRule = (report) => {
    const byRule = new Map();
    for (const m of report?.matches ?? []) {
        if (!byRule.has(m.rule_id)) byRule.set(m.rule_id, []);
        byRule.get(m.rule_id).push(m);
    }
    return (report?.rules ?? [])
        .filter((r) => byRule.has(r.rule_id))
        .map((r) => ({ ...r, label: ruleLabel(r.rule_id), matches: byRule.get(r.rule_id) }));
};

/** The apply body for the ticked keys — applicable findings only, scan `before` kept. */
export const selectedItems = (matches, selected) =>
    matches
        .filter((m) => m.applicable && selected.has(m.key))
        .map((m) => ({ track_id: m.track_id, rule_id: m.rule_id, before: m.before }));

export const trackCount = (items) => new Set(items.map((i) => i.track_id)).size;

/** More than `gate` tracks need the "I reviewed N tracks" confirmation. */
export const needsReviewGate = (tracks, gate) => tracks > gate;

/** `[{field, before, after}]` for a finding — a flag-only one lists its field unchanged. */
export const fieldChanges = (match) => {
    const before = match?.before ?? {};
    const suggested = match?.suggested ?? {};
    const changed = Object.keys(suggested).filter((f) => before[f] !== suggested[f]);
    const fields = changed.length ? changed : Object.keys(suggested);
    return fields.map((field) => ({ field, before: before[field] ?? '', after: suggested[field] }));
};

/** Tick (`on`) or untick every applicable finding of `matches`. */
export const setKeys = (selected, matches, on) => {
    const next = new Set(selected);
    for (const m of matches) {
        if (!m.applicable) continue;
        if (on) next.add(m.key);
        else next.delete(m.key);
    }
    return next;
};

/** `all` / `none` / `some` — the tri-state of a group's header checkbox. */
export const groupState = (matches, selected) => {
    const pickable = matches.filter((m) => m.applicable);
    const ticked = pickable.filter((m) => selected.has(m.key)).length;
    if (!pickable.length || ticked === 0) return 'none';
    return ticked === pickable.length ? 'all' : 'some';
};

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

const SKIP_TEXT = {
    changed_since_scan: 'changed since the scan',
    unknown_track: 'no longer in the library',
    not_applicable: 'not fixable automatically',
    nothing_to_fix: 'nothing left to fix',
};

/**
 * One sentence for the finished apply job. The route's answer (`start`) and the job
 * result both carry the plan's skip list, the same one: count it once.
 */
export const applySummary = (start, result) => {
    const stats = result?.stats ?? {};
    const parts = [
        `${plural(result?.applied ?? 0, 'change')} written to ${plural(result?.tracks_changed ?? 0, 'track')}`,
    ];
    const skipped = result?.skipped ?? start?.skipped ?? [];
    const reasons = {};
    for (const s of skipped) reasons[s.reason] = (reasons[s.reason] ?? 0) + 1;
    for (const [reason, n] of Object.entries(reasons)) {
        parts.push(`${plural(n, 'track')} skipped (${SKIP_TEXT[reason] ?? reason})`);
    }
    if (stats.stale) parts.push(`${plural(stats.stale, 'change')} skipped (edited meanwhile)`);
    if (stats.aborted) parts.push('stopped early: Rekordbox was opened');
    if (result?.write_tags) {
        parts.push(
            `file tags: ${stats.tags_written ?? 0} written, ${stats.tags_failed ?? 0} failed`
        );
    }
    return `${parts.join(' · ')}.`;
};

/** One sentence for the finished revert job. */
export const revertSummary = (result) => {
    const stats = result?.stats ?? {};
    const parts = [`${plural(result?.reverted ?? 0, 'change')} reverted`];
    if (stats.conflicts) {
        parts.push(`${plural(stats.conflicts, 'field')} kept (edited after the fix)`);
    }
    if (result?.left && result.left > (stats.conflicts ?? 0)) {
        parts.push(
            `${plural(result.left - (stats.conflicts ?? 0), 'change')} could not be reverted`
        );
    }
    if (stats.files_left) parts.push(`${plural(stats.files_left, 'file')} keep the fixed tags`);
    if (stats.files_failed)
        parts.push(`${plural(stats.files_failed, 'file')} could not be restored`);
    return `${parts.join(' · ')}.`;
};

/** `metadata-fixer-scan-2026-12-01.csv` for the given date. */
export const csvFileName = (date = new Date()) => {
    const pad = (n) => String(n).padStart(2, '0');
    const day = `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
    return `metadata-fixer-scan-${day}.csv`;
};
