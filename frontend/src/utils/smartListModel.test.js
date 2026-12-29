import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import {
    COLOURS,
    MATCH_ALL,
    MATCH_ANY,
    MAX_CONDITIONS,
    MAX_RULE_BYTES,
    MAX_VALUE_CHARS,
    OP,
    OPERATOR_LABELS,
    SMART_PROPERTIES,
    SmartListValueError,
    UNITS,
    conditionFromJson,
    conditionToJson,
    isRelativeDate,
    newCondition,
    newRule,
    propertySpec,
    ruleBytes,
    ruleFromJson,
    ruleToJson,
    validateRule,
} from './smartListModel.js';

// What the backend knows and how it judges values, written by tests/test_smart_list_model.py.
const BACKEND = JSON.parse(
    readFileSync(new URL('../../../tests/fixtures/smart_list_model.json', import.meta.url), 'utf8')
);

const json = (property, operator, left, right = '', unit = '') => ({
    property,
    operator,
    unit,
    left,
    right,
    raw: false,
});

// The stored text of one typed value, null when the model refuses it.
const storedOrNull = (condition) => {
    try {
        return conditionToJson(condition).left;
    } catch (error) {
        assert.ok(error instanceof SmartListValueError, String(error));
        return null;
    }
};

const withoutStored = (condition) => {
    const copy = { ...condition };
    delete copy.stored;
    return copy;
};

test('properties, operators, units and colours are those of the backend', () => {
    assert.equal(SMART_PROPERTIES.length, 23);
    assert.deepEqual(SMART_PROPERTIES, BACKEND.properties);
    assert.deepEqual({ ...OP }, BACKEND.operators[0]);
    assert.deepEqual(
        UNITS.map(({ id }) => id),
        BACKEND.units
    );
    assert.deepEqual(
        COLOURS.map(({ id, name }) => [id, name]),
        BACKEND.colours
    );
    assert.deepEqual({ ALL: MATCH_ALL, ANY: MATCH_ANY }, BACKEND.logical[0]);
    assert.deepEqual(
        { conditions: MAX_CONDITIONS, value_chars: MAX_VALUE_CHARS, rule_bytes: MAX_RULE_BYTES },
        BACKEND.limits[0]
    );
});

test('operators and units show the text that belongs to their code', () => {
    // The backend has no such texts; the codes are written out so that a swap shows.
    assert.deepEqual(
        { ...OPERATOR_LABELS },
        {
            1: 'is',
            2: 'is not',
            3: 'is greater than',
            4: 'is less than',
            5: 'is in the range',
            6: 'is in the last',
            7: 'is not in the last',
            8: 'contains',
            9: 'does not contain',
            10: 'starts with',
            11: 'ends with',
        }
    );
    assert.deepEqual(UNITS, [
        { id: 'day', label: 'days' },
        { id: 'month', label: 'months' },
    ]);
    assert.equal(propertySpec('producer').label, 'Composer');
    assert.equal(propertySpec('constructor'), null);
});

test('every rule of the fixture survives JSON -> model -> JSON', () => {
    assert.ok(BACKEND.rules.length >= 49);
    for (const rule of BACKEND.rules) {
        const model = ruleFromJson(rule);
        assert.deepEqual(ruleToJson(model), rule);
        assert.deepEqual(
            model.conditions.map(({ raw }) => raw),
            rule.conditions.map(({ raw }) => raw)
        );
        // A rule without conditions is stored, but not worth saving.
        assert.equal(validateRule(model).length, rule.conditions.length ? 0 : 1);
    }
});

test('new conditions are written like the backend writes them, fillers included', () => {
    const covered = new Set();
    for (const condition of BACKEND.new_conditions) {
        covered.add(`${condition.property} ${condition.operator}`);
        const typed = withoutStored(conditionFromJson(condition));
        assert.equal(typed.raw, false);
        assert.deepEqual(conditionToJson(typed), condition);
    }
    const all = SMART_PROPERTIES.flatMap(({ operators }) => operators);
    assert.equal(covered.size, all.length);
});

test('the model reads and refuses the same stored values as the backend', () => {
    const isRead = (condition) => {
        const model = conditionFromJson(condition);
        assert.deepEqual(conditionToJson(model), condition); // kept in both cases
        return !model.raw;
    };
    for (const { property, operator, readable, unreadable } of BACKEND.stored_values) {
        const unit = isRelativeDate(operator) ? 'day' : '';
        const read = (left) => isRead(json(property, operator, left, '', unit));
        assert.deepEqual(readable.filter(read), readable, property);
        assert.deepEqual(unreadable.filter(read), [], property);
    }
    for (const { property, operator, left, readable, unreadable } of BACKEND.unit_and_right) {
        const read = ([unit, right]) => isRead(json(property, operator, left, right, unit));
        assert.deepEqual(readable.filter(read), readable, property);
        assert.deepEqual(unreadable.filter(read), [], property);
    }
});

test('typed values are stored like in the backend', () => {
    const typed = (property, operator, value) =>
        storedOrNull({ ...newCondition(property, operator), value });
    for (const [text, stored] of BACKEND.bpm_inputs) {
        assert.equal(typed('bpm', OP.IS, text), stored, `BPM ${text}`);
    }
    for (const [minutes, seconds, stored] of BACKEND.time_inputs) {
        assert.equal(typed('duration', OP.IS, { minutes, seconds }), stored);
    }
    for (const [stars, operator, stored] of BACKEND.rating_inputs) {
        assert.equal(typed('rating', operator, stars), stored, `${stars} stars, ${operator}`);
    }
    for (const [text, stored] of BACKEND.tag_inputs) {
        assert.equal(typed('myTag', OP.CONTAINS, text), stored, `My Tag ${text}`);
    }
});

test('stored values are shown the way a person reads them', () => {
    const shown = (...args) => conditionFromJson(json(...args)).value;
    assert.equal(shown('bpm', OP.IS, '12850', '0', '0'), '128.5');
    assert.deepEqual(shown('duration', OP.LESS, '125'), { minutes: '2', seconds: '5' });
    assert.equal(shown('rating', OP.IS, ''), 0);
    assert.equal(shown('rating', OP.IS, '3', '0'), 3);
    assert.equal(shown('grouping', OP.IS, '4'), COLOURS.find(({ name }) => name === 'Yellow').id);
    assert.equal(shown('stockDate', OP.GREATER, '2026-02-03'), '2026-02-03');
    const last = conditionFromJson(json('stockDate', OP.IN_LAST, '12', '', 'month'));
    assert.deepEqual([last.value, last.unit], ['12', 'month']);
    const range = conditionFromJson(json('bpm', OP.IN_RANGE, '12000', '12850', '0'));
    assert.deepEqual([range.value, range.valueTo], ['120', '128.5']);
});

test('an unknown My Tag id is kept', () => {
    const stored = json('myTag', OP.CONTAINS, '-315944554');
    const model = conditionFromJson(stored);
    assert.equal(model.value, '3979022742');
    assert.deepEqual(validateRule({ ...newRule(), conditions: [model] }), []);
    assert.deepEqual(conditionToJson(withoutStored(model)), stored);
});

test('an edited condition is written anew, an unedited one as it was stored', () => {
    const noStars = json('rating', OP.IS, '0', '0'); // second spelling of the real library
    const model = conditionFromJson(noStars);
    assert.deepEqual(conditionToJson({ ...model }), noStars);
    assert.deepEqual(conditionToJson({ ...model, value: 4 }), json('rating', OP.IS, '4', '0'));
    assert.deepEqual(
        conditionToJson({ ...model, operator: OP.IS_NOT }),
        json('rating', OP.IS_NOT, '')
    );
    const last = conditionFromJson(json('stockDate', OP.IN_LAST, '12', '', 'month'));
    assert.equal(conditionToJson({ ...last, unit: 'day' }).unit, 'day');
    const range = conditionFromJson(json('year', OP.IN_RANGE, '1990', '1999'));
    assert.equal(conditionToJson({ ...range, valueTo: '2005' }).right, '2005');
    assert.equal(conditionToJson({ ...range, operator: OP.LESS }).right, '');
});

test('conditions nobody can read stay as they are', () => {
    const raw = { ...json('energy', '99', 'x', 'y', 'week'), raw: true };
    const model = conditionFromJson(raw);
    assert.equal(model.raw, true);
    assert.deepEqual(conditionToJson(model), raw);
    assert.deepEqual(validateRule({ ...newRule(), conditions: [model] }), []);
});

test('"Update automatically" is carried as loaded and off for a new rule', () => {
    assert.equal(newRule().automatic_update, '0');
    for (const box of ['0', '1']) {
        const rule = {
            logical: MATCH_ANY,
            automatic_update: box,
            conditions: [json('genre', OP.IS, '')],
        };
        assert.equal(ruleFromJson(rule).automatic_update, box);
        assert.deepEqual(ruleToJson(ruleFromJson(rule)), rule);
    }
});

test('validateRule names the condition and the field to correct', () => {
    const errorsOf = (...conditions) =>
        validateRule({ ...newRule(), conditions }).map(({ index, field }) => [index, field]);
    const good = newCondition('genre');
    assert.deepEqual(errorsOf(good), []);
    assert.deepEqual(errorsOf(good, newCondition('bpm'), newCondition('myTag')), [
        [1, 'value'],
        [2, 'value'],
    ]);
    const range = { ...newCondition('year', OP.IN_RANGE), value: '1990' };
    assert.deepEqual(errorsOf(range), [[0, 'valueTo']]);
    assert.deepEqual(errorsOf({ ...good, property: 'bitrate' }), [[0, 'property']]);
    assert.deepEqual(errorsOf({ ...good, operator: OP.IN_LAST }), [[0, 'operator']]);
    const last = { ...newCondition('stockDate', OP.IN_LAST), value: '3' };
    assert.deepEqual(errorsOf(last), []);
    assert.deepEqual(errorsOf({ ...last, unit: 'week' }), [[0, 'unit']]);
    // Characters count like in Python: one emoji is one.
    assert.deepEqual(errorsOf({ ...good, value: '\u{1f600}'.repeat(MAX_VALUE_CHARS) }), []);
    assert.deepEqual(errorsOf({ ...good, value: 'x'.repeat(MAX_VALUE_CHARS + 1) }), [[0, 'value']]);

    assert.deepEqual(errorsOf(), [[null, 'conditions']]);
    assert.deepEqual(errorsOf(...Array(MAX_CONDITIONS).fill(good)), []);
    assert.deepEqual(errorsOf(...Array(MAX_CONDITIONS + 1).fill(good)), [[null, 'conditions']]);
    const wrong = validateRule({ logical: 3, automatic_update: 0, conditions: [good] });
    assert.deepEqual(
        wrong.map(({ field }) => field),
        ['logical', 'automatic_update']
    );
});

test('the size of a whole rule is measured and capped like in the backend', () => {
    assert.equal(BACKEND.rule_sizes.length, BACKEND.rules.length);
    BACKEND.rules.forEach((rule, index) => {
        assert.equal(ruleBytes(rule), BACKEND.rule_sizes[index], `rule ${index}`);
    });
    for (const [text, bytes] of BACKEND.text_sizes) {
        const rule = { ...newRule(), conditions: [json('name', OP.CONTAINS, text)] };
        assert.equal(ruleBytes(rule), bytes, text);
    }
    assert.deepEqual(
        BACKEND.full_rules.map(({ accepted }) => accepted),
        [true, false]
    );
    for (const { lengths, accepted } of BACKEND.full_rules) {
        const conditions = lengths.map((length) => ({
            ...newCondition('name', OP.CONTAINS),
            value: 'x'.repeat(length),
        }));
        assert.deepEqual(
            validateRule({ ...newRule(), conditions }).map(({ index, field }) => [index, field]),
            accepted ? [] : [[null, 'conditions']]
        );
    }
});

test('an empty form is not valid by accident', () => {
    for (const { property, kind, operators } of SMART_PROPERTIES) {
        for (const operator of operators) {
            const empty = newCondition(property, operator);
            // "" is Rekordbox's "no genre", 0 stars its "no stars".
            const isValue = kind === 'text' || kind === 'rating';
            assert.equal(storedOrNull(empty) !== null, isValue, `${property} ${operator}`);
        }
    }
    assert.throws(() => newCondition('bitrate'), SmartListValueError);
});
