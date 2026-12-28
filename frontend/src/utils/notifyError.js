/**
 * One error box for a failed user action: what failed, why in plain words, and details to
 * fold out and copy (time, method + path, status, the backend's text).
 *
 *   try { await api.post(...) } catch (err) { notifyError('Could not unload the library', err); }
 *
 * The details are built from a fixed list of fields. An axios error also carries the session
 * token in its headers and file paths in its query, so it is never written out as a whole.
 */
import toast from 'react-hot-toast';
import { TOAST_CAUSE_MAX_CHARS, TOAST_DETAIL_MAX_CHARS } from '../config/constants.js';
import { plainText } from './toastRules.js';

const NO_ANSWER = 'The backend does not answer.';
const NO_ANSWER_IN_TIME =
    'The backend did not answer in time. It may still be working on it, so check before you try again.';

const STATUS_CAUSES = {
    401: 'The session is no longer valid. Restart the app if this keeps happening.',
    403: 'The backend does not allow this.',
    404: 'It was not found. It may have been moved or removed.',
    409: 'Something else is using the library right now. Try again in a moment.',
    413: 'The file is too large.',
    422: 'The backend did not accept the values.',
    429: 'Too many requests. Wait a moment, then try again.',
    500: 'Something went wrong in the backend.',
};

// Texts of the framework that say no more than the status does.
const EMPTY_WORDS =
    /^(internal server error( occurred)?|not found|request validation failed|unauthorized|forbidden|conflict|bad request|auth_expired)\.?$/i;

const cut = (text, max) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);

const FILE_END = String.raw`\.(?:mp3|wav|aiff?|flac|m4a|aac|ogg|xml|db|json|dat|ext)\b`;
// A folder of a path. A file name ends the path, even when a slash follows in the sentence.
const FOLDER = String.raw`(?![^\\/]*${FILE_END})[^\\/:*?"<>|\r\n]*[^\\/:*?"'<>|\s(=]`;
// The last name of a path: one word, and further words with a capital ("Max Muster").
const WORD = String.raw`[^\\/:*?"'<>|\s]`;
const LAST_NAME = String.raw`(?:${WORD}+(?: (?![A-Za-z]:[\\/])[A-Z]${WORD}*)*)?`;
// C:\Users\me\a b.mp3 -> a b.mp3; one kind of separator per path, doubled in a repr.
const DRIVE_PATH = new RegExp(String.raw`\b[A-Za-z]:(\\+|/)(?:${FOLDER}\1)*${LAST_NAME}`, 'g');
const SHARE_PATH = new RegExp(
    String.raw`\\\\+[^\\/:*?"<>|\s]+\\+(?:${FOLDER}\\+)*${LAST_NAME}`,
    'g'
);
const HOME_PATH = new RegExp(
    String.raw`(^|[\s"'(=:])(/(?:home|Users|root|run|data|mnt|media|tmp|var|opt|srv|Volumes|private)/(?:${FOLDER}/)*${LAST_NAME})`,
    'g'
);

const IS_FILE = new RegExp(FILE_END, 'i');
// Only the last name stays, and not even that one when it is the name of a user.
const lastName = (path) => {
    const [, parent, name] = /([^\\/]*)[\\/]+([^\\/]*)$/.exec(path);
    const isUser = /^(users|home|media)$/i.test(parent) && name && !IS_FILE.test(name);
    return isUser ? '[hidden]' : name;
};

/** Takes out what must not be on screen or in a copied report: tokens, queries, folders. */
export const redact = (text) =>
    String(text)
        .replace(/\b(Bearer|OAuth|Basic)\s+[^\s"',;]+/gi, '$1 [hidden]')
        .replace(/\beyJ[\w-]+(\.[\w-]+)*/g, '[hidden]')
        .replace(
            /(unexpected )?((?:token|secret|password|authorization|api[_-]?key|cookie)["']?\s*[:=]\s*["']?)(?!(?:Bearer|OAuth|Basic)\b)[^\s"',;&]+/gi,
            (all, harmless, key) => (harmless ? all : `${key}[hidden]`)
        )
        .replace(/((?:https?:\/|\/api)\/[^\s?#"'<>]*)[?#][^\s"'<>]*/gi, '$1')
        .replace(DRIVE_PATH, lastName)
        .replace(SHARE_PATH, lastName)
        .replace(HOME_PATH, (_, before, path) => before + lastName(path));

const responseOf = (err) => err?.response ?? null;

const isAxiosError = (err) => Boolean(err?.isAxiosError || err?.response || err?.request);

const isCancelled = (err) => err?.code === 'ERR_CANCELED' || Boolean(err?.__CANCEL__);

const isTimeout = (err) => err?.code === 'ECONNABORTED' || err?.code === 'ETIMEDOUT';

// The dev server answers for a dead backend with an empty 500; the backend never does.
const isGatewayError = ({ status, data }) =>
    [502, 503, 504].includes(status)
        ? typeof data !== 'object'
        : status === 500 && (data === '' || data?.size === 0);

const isUnreachable = (err) => {
    const response = responseOf(err);
    return response ? isGatewayError(response) : true;
};

/** Refused fields of a 422, one line each. Never the values: they are the user's input. */
const refusedFields = (data) => {
    const entries = Array.isArray(data?.errors) ? data.errors : data?.detail;
    if (!Array.isArray(entries)) return [];
    return entries
        .map((entry) => {
            const where = [entry?.field ?? entry?.loc ?? []].flat().filter((p) => p !== 'body');
            const what = entry?.message ?? entry?.msg;
            return typeof what === 'string'
                ? [where.join('.'), what].filter(Boolean).join(': ')
                : '';
        })
        .filter(Boolean);
};

/** The backend's own words, or '' when it sent none that a person can read. */
const backendText = (data) => {
    if (typeof data === 'string') return data.trim();
    const detail = data?.detail;
    if (Array.isArray(detail) && refusedFields(data).length) return '';
    const text = plainText(detail) ?? detail?.message ?? data?.message;
    return typeof text === 'string' ? text.trim() : '';
};

const isMarkup = (text) => /^\s*</.test(text);

/**
 * Why it failed, as a sentence. Never the text of axios ("Request failed with status code
 * 500", "Network Error"). An error thrown by the app itself keeps its own text.
 */
export const errorCause = (err, fallback = 'Unknown error.') => {
    if (!isAxiosError(err)) {
        const text = typeof err === 'string' ? err : err?.message;
        return cut(redact(text || fallback), TOAST_CAUSE_MAX_CHARS);
    }
    if (isTimeout(err)) return NO_ANSWER_IN_TIME;
    if (isUnreachable(err)) return NO_ANSWER;
    const { status, data } = responseOf(err);
    const text = backendText(data);
    if (text && !isMarkup(text) && !EMPTY_WORDS.test(text)) {
        return cut(redact(text), TOAST_CAUSE_MAX_CHARS);
    }
    return STATUS_CAUSES[status] ?? `The backend answered with status ${status}.`;
};

const two = (number) => String(number).padStart(2, '0');

const clock = (date) => [date.getHours(), date.getMinutes(), date.getSeconds()].map(two).join(':');

// Method and path only: no host, no query, and no file path packed into a segment.
const requestLine = (config) => {
    if (!config?.url) return '';
    const path = String(config.url)
        .replace(/^[a-z][\w+.-]*:\/\/[^/?#]*/i, '')
        .split(/[?#]/)[0]
        .split('/')
        .map((part) => (/%(2f|5c|3a)|[\\:]/i.test(part) ? '…' : part))
        .join('/');
    return `${String(config.method ?? 'get').toUpperCase()} ${path}`;
};

/** Text for the fold-out, or undefined for an error that is not a failed request. */
export const errorDetails = (err, now = new Date()) => {
    if (!isAxiosError(err)) return undefined;
    const response = responseOf(err);
    const lines = [`${clock(now)}  ${requestLine(err.config ?? response?.config)}`.trim()];
    if (!response) {
        lines.push(isTimeout(err) ? 'No answer in time' : 'No answer');
        return lines.join('\n');
    }
    lines.push(`Status ${response.status}`);
    const { data } = response;
    const own = [backendText(data), ...refusedFields(data)].filter(Boolean).join('\n');
    if (own) lines.push(cut(redact(own), TOAST_DETAIL_MAX_CHARS));
    // The class name ("KeyError") is all the backend tells about an error it did not expect.
    if (/^\w{1,80}$/.test(data?.error_type ?? '')) lines.push(`Type ${data.error_type}`);
    return lines.join('\n');
};

/**
 * Shows the box and writes one line to the console. Returns the toast id, or null for a
 * request the app cancelled itself. `options` go to react-hot-toast (`id` ends a loading box).
 */
export const notifyError = (title, err, options = {}) => {
    if (isCancelled(err)) return null;
    // The error object itself is not logged for a request: it holds the token.
    if (isAxiosError(err)) {
        console.error(`[error] ${title}`, responseOf(err)?.status ?? err.code ?? 'no answer');
    } else {
        console.error(`[error] ${title}`, err);
    }
    return toast.error(`${title}: ${errorCause(err)}`, {
        ...options,
        details: errorDetails(err),
    });
};
