/**
 * Rules of Rekordbox's intelligent playlists for the editor: which properties, operators
 * and units exist, and the way from the JSON of `app/smart_list_rules.py` to values a form
 * can show and back. The backend stays the source of truth; tests/test_smart_list_model.py
 * and smartListModel.test.js check both sides against tests/fixtures/smart_list_model.json.
 *
 * A rule here is `{ logical, automatic_update, conditions }` like the JSON. A condition is
 *
 *     { property, operator, raw, unit, value, valueTo, stored }
 *
 * `value` / `valueTo` (second value of "is in the range") hold what the form shows: text,
 * BPM "128.5", whole numbers as text, time `{ minutes, seconds }`, stars 0-5, a date
 * "YYYY-MM-DD", a colour id "1"-"8", a My Tag id as in the tag list. `unit` is only used by
 * "is (not) in the last". `stored` is the JSON the condition came from: as long as the
 * other fields say the same, it is sent back untouched. Edit with
 * `{ ...condition, value: ... }`, start over with `newCondition` when the property changes.
 *
 * `raw` conditions are ones Rekordbox stored but this app cannot read: show them read-only.
 */

export const MATCH_ALL = 1;
export const MATCH_ANY = 2;

export const OP = Object.freeze({
    IS: 1,
    IS_NOT: 2,
    GREATER: 3,
    LESS: 4,
    IN_RANGE: 5,
    IN_LAST: 6,
    NOT_IN_LAST: 7,
    CONTAINS: 8,
    NOT_CONTAINS: 9,
    STARTS_WITH: 10,
    ENDS_WITH: 11,
});

// Wording of the Rekordbox manual, p. 58.
export const OPERATOR_LABELS = Object.freeze({
    [OP.IS]: 'is',
    [OP.IS_NOT]: 'is not',
    [OP.GREATER]: 'is greater than',
    [OP.LESS]: 'is less than',
    [OP.IN_RANGE]: 'is in the range',
    [OP.IN_LAST]: 'is in the last',
    [OP.NOT_IN_LAST]: 'is not in the last',
    [OP.CONTAINS]: 'contains',
    [OP.NOT_CONTAINS]: 'does not contain',
    [OP.STARTS_WITH]: 'starts with',
    [OP.ENDS_WITH]: 'ends with',
});

const TEXT_OPS = [OP.IS, OP.IS_NOT, OP.CONTAINS, OP.NOT_CONTAINS, OP.STARTS_WITH, OP.ENDS_WITH];
const NUMBER_OPS = [OP.IS, OP.IS_NOT, OP.GREATER, OP.LESS, OP.IN_RANGE];
const OPERATORS_BY_KIND = {
    text: TEXT_OPS,
    bpm: NUMBER_OPS,
    duration: NUMBER_OPS,
    number: NUMBER_OPS,
    rating: NUMBER_OPS,
    date: [...NUMBER_OPS, OP.IN_LAST, OP.NOT_IN_LAST],
    tag: [OP.CONTAINS, OP.NOT_CONTAINS],
    colour: [OP.IS, OP.IS_NOT],
};

// `property` is Rekordbox's own name; some differ from the label ("Composer" = producer).
export const SMART_PROPERTIES = Object.freeze(
    [
        ['name', 'Track Title', 'text'],
        ['artist', 'Artist', 'text'],
        ['album', 'Album', 'text'],
        ['genre', 'Genre', 'text'],
        ['albumArtist', 'Album artist', 'text'],
        ['comments', 'Comments', 'text'],
        ['producer', 'Composer', 'text'],
        ['mixName', 'Mix name', 'text'],
        ['remixedBy', 'Remixer', 'text'],
        ['label', 'Label', 'text'],
        ['key', 'Key', 'text'],
        ['originalArtist', 'Original artist', 'text'],
        ['fileName', 'File name', 'text'],
        ['bpm', 'BPM', 'bpm'],
        ['duration', 'Time', 'duration'],
        ['year', 'Year', 'number'],
        ['counter', 'DJ play count', 'number'],
        ['rating', 'Rating', 'rating'],
        ['stockDate', 'Date Added', 'date'],
        ['dateCreated', 'Date Created', 'date'],
        ['dateReleased', 'Release Date', 'date'],
        ['myTag', 'My Tag', 'tag'],
        ['grouping', 'Color', 'colour'],
    ].map(([property, label, kind]) =>
        Object.freeze({
            property,
            label,
            kind,
            operators: Object.freeze([...OPERATORS_BY_KIND[kind]]),
        })
    )
);

export const UNITS = Object.freeze([
    Object.freeze({ id: 'day', label: 'days' }),
    Object.freeze({ id: 'month', label: 'months' }),
]);

export const COLOURS = Object.freeze(
    ['Pink', 'Red', 'Orange', 'Yellow', 'Green', 'Aqua', 'Blue', 'Purple'].map((name, index) =>
        Object.freeze({ id: String(index + 1), name })
    )
);

export const MAX_CONDITIONS = 100;
export const MAX_VALUE_CHARS = 1024;
export const MAX_RULE_BYTES = 64 * 1024;

const SPEC_BY_PROPERTY = new Map(SMART_PROPERTIES.map((spec) => [spec.property, spec]));

export const propertySpec = (property) => SPEC_BY_PROPERTY.get(property) ?? null;

export const isRelativeDate = (operator) => operator === OP.IN_LAST || operator === OP.NOT_IN_LAST;

/**
 * A value the user has to correct. `field` names the part of the condition it is about.
 */
export class SmartListValueError extends Error {
    constructor(message, field = 'value') {
        super(message);
        this.name = 'SmartListValueError';
        this.field = field;
    }
}

// ── Values: stored text <-> what the form shows ──────────────────────────

const INT32_LIMIT = 2 ** 31;
const UINT32_LIMIT = 2 ** 32;
const WHOLE_NUMBER = /^[0-9]{1,9}$/;

const typed = (value) => String(value ?? '').trim();

const whole = (text, message) => {
    if (!WHOLE_NUMBER.test(text)) throw new SmartListValueError(message);
    return Number(text);
};

const checkText = (text) => {
    if (typeof text !== 'string') throw new SmartListValueError('Enter a text.');
    // Python counts code points, String.length UTF-16 units.
    if ([...text].length > MAX_VALUE_CHARS) {
        throw new SmartListValueError(`Use at most ${MAX_VALUE_CHARS} characters.`);
    }
    // With the u flag the surrogate range only hits halves without their partner.
    // eslint-disable-next-line no-control-regex
    if (/[\x00-\x1f\ud800-\udfff\ufffe\uffff]/u.test(text)) {
        throw new SmartListValueError('Remove line breaks, tabs and control characters.');
    }
    return text;
};

const BPM_MESSAGE = 'Enter a BPM like 128 or 128.5.';
const TIME_MESSAGE = 'Enter whole minutes and 0 to 59 seconds.';
const DATE_MESSAGE = 'Enter an existing date.';
const TAG_MESSAGE = 'Choose a My Tag.';

// Stored as BPM x 100. Works on the digits, because 0.29 * 100 is not 29 in floating point.
const encodeBpm = (value) => {
    const match = /^([0-9]*)(?:\.([0-9]*))?$/.exec(typed(value));
    if (!match || !(match[1] || match[2])) throw new SmartListValueError(BPM_MESSAGE);
    const digits = (match[2] ?? '').padEnd(3, '0');
    const roundUp = digits[2] >= '5' ? 1 : 0;
    const stored = String(Number(match[1] + digits.slice(0, 2)) + roundUp);
    whole(stored, BPM_MESSAGE);
    return stored;
};

const encodeTime = (value) => {
    const minutes = whole(typed(value?.minutes), TIME_MESSAGE);
    const seconds = whole(typed(value?.seconds), TIME_MESSAGE);
    if (seconds > 59) throw new SmartListValueError(TIME_MESSAGE);
    const stored = String(minutes * 60 + seconds);
    whole(stored, TIME_MESSAGE);
    return stored;
};

const decodeTime = (text) => {
    const total = whole(text, TIME_MESSAGE);
    return { minutes: String(Math.floor(total / 60)), seconds: String(total % 60) };
};

const checkDate = (text) => {
    // Date turns February 30 into March 2, so compare what comes back.
    const date = /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(text) ? new Date(`${text}T00:00:00Z`) : null;
    if (!date || Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== text) {
        throw new SmartListValueError(DATE_MESSAGE);
    }
    if (text < '0001') throw new SmartListValueError(DATE_MESSAGE); // Python starts at year 1
    return text;
};

// The database holds My Tag ids as 0..2^32, a rule holds the same bits as a signed number.
// An id that no longer exists in the tag list is still a valid value.
const encodeTag = (value) => {
    const text = typed(value);
    const id = /^-?[0-9]{1,10}$/.test(text) ? Number(text) : NaN;
    if (!(id >= -INT32_LIMIT && id < UINT32_LIMIT)) throw new SmartListValueError(TAG_MESSAGE);
    return String(id >= INT32_LIMIT ? id - UINT32_LIMIT : id);
};

const decodeTag = (text) => {
    if (encodeTag(text) !== text) throw new SmartListValueError(TAG_MESSAGE);
    const id = Number(text);
    return String(id < 0 ? id + UINT32_LIMIT : id);
};

const checkColour = (text) => {
    if (!COLOURS.some((colour) => colour.id === text)) {
        throw new SmartListValueError('Choose a color.');
    }
    return text;
};

// "No stars" is an empty value for is / is not, "0" for the other operators.
const isOrIsNot = (operator) => operator === OP.IS || operator === OP.IS_NOT;

const checkStars = (text) => {
    if (!/^[0-5]$/.test(text)) throw new SmartListValueError('Choose 0 to 5 stars.');
    return Number(text);
};

const wholeCodec = {
    empty: () => '',
    decode: (text) => String(whole(text, 'Enter a whole number.')),
    encode: (value) => String(whole(typed(value), 'Enter a whole number.')),
};

const CODECS = {
    text: { empty: () => '', decode: checkText, encode: checkText },
    bpm: {
        empty: () => '',
        decode: (text) => String(whole(text, BPM_MESSAGE) / 100),
        encode: encodeBpm,
    },
    duration: {
        empty: () => ({ minutes: '', seconds: '0' }),
        decode: decodeTime,
        encode: encodeTime,
    },
    number: wholeCodec,
    rating: {
        empty: () => 0,
        decode: (text, operator) => checkStars(text === '' && isOrIsNot(operator) ? '0' : text),
        encode: (value, operator) => {
            const stars = checkStars(typed(value));
            return stars === 0 && isOrIsNot(operator) ? '' : String(stars);
        },
    },
    date: { empty: () => '', decode: checkDate, encode: (value) => checkDate(typed(value)) },
    tag: { empty: () => '', decode: decodeTag, encode: encodeTag },
    colour: { empty: () => '', decode: checkColour, encode: (value) => checkColour(typed(value)) },
};

// "in the last 12 months" holds a number where the other date operators hold a date.
const codecFor = (kind, operator) =>
    kind === 'date' && isRelativeDate(operator) ? wholeCodec : CODECS[kind];

const specFor = (property, operator) => {
    const spec = propertySpec(property);
    if (!spec) throw new SmartListValueError('Choose a property.', 'property');
    if (!spec.operators.includes(operator)) {
        throw new SmartListValueError(`Choose an operator for ${spec.label}.`, 'operator');
    }
    return spec;
};

const checkUnit = (unit) => {
    if (!UNITS.some(({ id }) => id === unit)) {
        throw new SmartListValueError('Choose days or months.', 'unit');
    }
    return unit;
};

// ── Conditions ───────────────────────────────────────────────────────────

const isFiller = (text) => text === '' || text === '0';

const readCondition = ({ property, operator, unit, left, right }) => {
    const { kind } = specFor(property, operator);
    const codec = codecFor(kind, operator);
    const relative = isRelativeDate(operator);
    const inRange = operator === OP.IN_RANGE;
    if (relative) checkUnit(unit);
    else if (!isFiller(unit)) throw new SmartListValueError('Unit without use.', 'unit');
    if (!inRange && !isFiller(right)) {
        throw new SmartListValueError('Second value without a range.', 'valueTo');
    }
    return {
        unit: relative ? unit : '',
        value: codec.decode(left, operator),
        valueTo: inRange ? codec.decode(right, operator) : codec.empty(),
    };
};

/**
 * One condition of the API's JSON -> condition for the form.
 */
export const conditionFromJson = (json) => {
    const { property, operator } = json;
    const stored = { ...json };
    if (json.raw !== true) {
        try {
            return { property, operator, raw: false, ...readCondition(json), stored };
        } catch (error) {
            if (!(error instanceof SmartListValueError)) throw error;
            // The backend can read more than this table: keep it like a raw one.
        }
    }
    return { property, operator, raw: true, unit: '', value: '', valueTo: '', stored };
};

const writeCondition = ({ property, operator, unit, value, valueTo }) => {
    const { kind } = specFor(property, operator);
    const codec = codecFor(kind, operator);
    const left = codec.encode(value, operator);
    // Fillers of unused fields as Rekordbox writes them: "0" for BPM and for stars.
    let right = kind === 'bpm' || (kind === 'rating' && left !== '') ? '0' : '';
    if (operator === OP.IN_RANGE) {
        try {
            right = codec.encode(valueTo, operator);
        } catch (error) {
            if (error instanceof SmartListValueError) error.field = 'valueTo';
            throw error;
        }
    }
    const fillerUnit = kind === 'bpm' ? '0' : '';
    return {
        property,
        operator,
        unit: isRelativeDate(operator) ? checkUnit(unit) : fillerUnit,
        left,
        right,
        raw: false,
    };
};

const sameCondition = (a, b) =>
    ['property', 'operator', 'unit', 'left', 'right'].every((key) => a[key] === b[key]);

/**
 * Condition of the form -> JSON for the API. Throws `SmartListValueError` when a value is
 * missing or wrong; `validateRule` finds those before.
 */
export const conditionToJson = (condition) => {
    const { raw, stored } = condition;
    if (raw) return { ...stored };
    const written = writeCondition(condition);
    // One value can be stored in two ways (no stars: "" or "0"): what was not edited keeps
    // the spelling it had.
    const unedited = stored && sameCondition(written, writeCondition(conditionFromJson(stored)));
    return unedited ? { ...stored } : written;
};

/**
 * Empty condition for `property`; without an operator the first one the property has.
 */
export const newCondition = (property = SMART_PROPERTIES[0].property, operator = undefined) => {
    const op = operator ?? propertySpec(property)?.operators[0];
    const codec = codecFor(specFor(property, op).kind, op);
    return {
        property,
        operator: op,
        raw: false,
        unit: isRelativeDate(op) ? UNITS[0].id : '',
        value: codec.empty(),
        valueTo: codec.empty(),
    };
};

/**
 * Rule of a new playlist. `automatic_update` is Rekordbox's "Update automatically" box: off
 * for a new rule, otherwise carried as it was loaded.
 */
export const newRule = () => ({
    logical: MATCH_ALL,
    automatic_update: '0',
    conditions: [newCondition()],
});

export const ruleFromJson = (json) => ({
    ...json,
    conditions: json.conditions.map(conditionFromJson),
});

export const ruleToJson = (rule) => ({
    ...rule,
    conditions: rule.conditions.map(conditionToJson),
});

const LONGEST_LIST_ID = -INT32_LIMIT;
const ESCAPED = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' };

/**
 * UTF-8 bytes of the text Rekordbox stores for a rule (JSON form), which the backend caps.
 * Only for measuring: the backend writes the real text. The id of the playlist is part of
 * it and not known here, so the longest one counts (at most 10 bytes too many).
 */
export const ruleBytes = ({ logical, automatic_update: automaticUpdate, conditions }) => {
    const attr = (name, value) =>
        `${name}="${String(value).replace(/[&<>"]/g, (char) => ESCAPED[char])}"`;
    const inner = conditions.map(({ property, operator, unit, left, right }) => {
        const attrs = [
            attr('PropertyName', property),
            attr('Operator', operator),
            attr('ValueUnit', unit),
            attr('ValueLeft', left),
            attr('ValueRight', right),
        ];
        return `<CONDITION ${attrs.join(' ')}/>`;
    });
    const node = [
        attr('Id', LONGEST_LIST_ID),
        attr('LogicalOperator', logical),
        attr('AutomaticUpdate', automaticUpdate),
    ];
    const text = `<NODE ${node.join(' ')}>${inner.join('')}</NODE>`;
    return new TextEncoder().encode(text).length;
};

/**
 * Everything the user has to correct before the rule can be saved: a list of
 * `{ index, field, message }`, empty when the rule is fine. `index` is the position of the
 * condition, `null` for the rule as a whole. The size of all conditions together is only
 * checked once nothing else is wrong.
 */
export const validateRule = ({ logical, automatic_update: automaticUpdate, conditions }) => {
    const errors = [];
    const add = (index, field, message) => errors.push({ index, field, message });
    if (logical !== MATCH_ALL && logical !== MATCH_ANY) {
        add(null, 'logical', 'Choose whether all or any conditions have to match.');
    }
    if (automaticUpdate !== '0' && automaticUpdate !== '1') {
        add(null, 'automatic_update', '"Update automatically" must be on or off.');
    }
    if (conditions.length === 0) add(null, 'conditions', 'Add at least one condition.');
    if (conditions.length > MAX_CONDITIONS) {
        add(null, 'conditions', `Use at most ${MAX_CONDITIONS} conditions.`);
    }
    conditions.forEach((condition, index) => {
        try {
            conditionToJson(condition);
        } catch (error) {
            if (!(error instanceof SmartListValueError)) throw error;
            add(index, error.field, error.message);
        }
    });
    if (
        errors.length === 0 &&
        ruleBytes(ruleToJson({ logical, automatic_update: automaticUpdate, conditions })) >
            MAX_RULE_BYTES
    ) {
        add(null, 'conditions', 'All conditions together are too long. Shorten or remove some.');
    }
    return errors;
};
