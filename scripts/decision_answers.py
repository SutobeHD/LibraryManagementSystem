#!/usr/bin/env python3
"""
Record the user's answer to one open decision in docs/features/_decisions.toml.

Used by scripts/dev_dashboard.py (buttons under "Wartet auf dich"); no command line of its own.

Design:
- Line edit, no TOML writer: only `status`, `antwort` and `datum` of the one `[[decision]]`
  block change, every other byte (comments, order, line endings) stays.
- An edit is trusted only after a re-parse: every other decision must be equal to before and
  the edited one must hold exactly the new values. Anything the line edit cannot handle
  (multi-line strings, odd layouts) is refused, never half-written.
- Before writing, the whole registry is loaded with the new text and may have no error of
  `feature_map.py --check` that was not there before. The rules on options and approval gates
  (`Registry.question_errors`) are left out: no click can break those or repair them.
- "Später" is an edit like an answer: status `zurueckgestellt`, no `antwort`, answerable later.
- An answer is an uncommitted change until a session commits it. Undo is possible exactly that
  long: it puts the block back as it is in HEAD.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
from collections.abc import Callable
from datetime import date
from pathlib import Path

import feature_map as fm
import tomllib

MAX_TEXT = 2000

_HEADER_RE = re.compile(r"^\s*\[\[\s*decision\s*\]\]\s*(#.*)?$")
_TABLE_RE = re.compile(r"^\s*\[")
_KEY_RE = re.compile(r"^(status|antwort|datum)\s*=\s*")
# One-line string or bare value (a TOML date), then an optional comment.
_VALUE_RE = re.compile(r"""("(?!"")(?:[^"\\]|\\.)*"|'(?!'')[^']*'|[^\s#"']+)(\s*(?:#.*)?)$""")
_SURROGATE_RE = re.compile("[\ud800-\udfff]")

_write_lock = threading.Lock()


class AnswerError(Exception):
    """Refused answer; `code` is the HTTP status, the message is shown on the page."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def toml_string(text: str) -> str:
    # JSON escapes are valid in a TOML basic string; DEL is the one character JSON leaves raw.
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def parse_entries(text: str) -> list[dict]:
    try:
        entries = tomllib.loads(text).get("decision", [])
    except tomllib.TOMLDecodeError as e:
        raise AnswerError(422, f"_decisions.toml ist nicht lesbar: {e}") from e
    return [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []


def _index(entries: list[dict], did: str) -> int:
    hits = [i for i, e in enumerate(entries) if e.get("id") == did]
    if len(hits) != 1:
        raise AnswerError(404, f"Entscheidung {did!r} gibt es in _decisions.toml nicht (mehr).")
    return hits[0]


def _block(lines: list[str], entries: list[dict], index: int) -> tuple[int, int]:
    """[start, end) of the n-th block, without the blank and comment lines that follow it."""
    heads = [i for i, ln in enumerate(lines) if _HEADER_RE.match(ln)]
    if len(heads) != len(entries):
        raise AnswerError(
            422, "_decisions.toml hat ein unerwartetes Layout, bitte von Hand ändern."
        )
    start = heads[index]
    end = start + 1
    while end < len(lines) and not _TABLE_RE.match(lines[end]):
        end += 1
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip()[0] == "#"):
        end -= 1
    return start, end


def _verified(new: str, before: list[dict], index: int, expected: dict) -> str:
    after = parse_entries(new)
    if after != [*before[:index], expected, *before[index + 1 :]]:
        raise AnswerError(
            422, "_decisions.toml hat ein unerwartetes Layout, bitte von Hand ändern."
        )
    return new


def set_answer(text: str, did: str, antwort: str, today: str) -> str:
    """`text` with the decision `did` answered; nothing else changes."""
    return _set_status(text, did, "beantwortet", antwort, today)


def set_later(text: str, did: str, today: str) -> str:
    """`text` with the decision `did` set aside; nothing else changes."""
    return _set_status(text, did, "zurueckgestellt", "", today)


def _set_status(text: str, did: str, status: str, antwort: str, today: str) -> str:
    entries = parse_entries(text)
    index = _index(entries, did)
    lines = text.split("\n")
    start, end = _block(lines, entries, index)
    values = {
        "status": toml_string(status),
        "antwort": toml_string(antwort),
        "datum": f'"{today}"',
    }
    at: dict[str, int] = {}
    for i in range(start + 1, end):
        cr = "\r" if lines[i].endswith("\r") else ""
        line = lines[i].removesuffix("\r")
        key = _KEY_RE.match(line)
        if not key:
            continue
        value = _VALUE_RE.match(line[key.end() :])
        if value:
            at[key.group(1)] = i
            lines[i] = line[: key.end()] + values[key.group(1)] + value.group(2) + cr
    if antwort and "antwort" not in at and "status" in at:
        cr = "\r" if lines[at["status"]].endswith("\r") else ""
        lines.insert(at["status"], f"antwort = {values['antwort']}{cr}")
    expected = {**entries[index], "status": status, "datum": today}
    if antwort or "antwort" in entries[index]:
        expected["antwort"] = antwort
    return _verified("\n".join(lines), entries, index, expected)


def restore_block(text: str, head: str, did: str) -> str:
    """`text` with the block of `did` as it is in `head`."""
    entries, head_entries = parse_entries(text), parse_entries(head)
    index, head_index = _index(entries, did), _index(head_entries, did)
    lines, head_lines = text.split("\n"), head.replace("\r\n", "\n").split("\n")
    start, end = _block(lines, entries, index)
    head_start, head_end = _block(head_lines, head_entries, head_index)
    cr = "\r" if lines[start].endswith("\r") else ""
    lines[start:end] = [ln + cr for ln in head_lines[head_start:head_end]]
    return _verified("\n".join(lines), entries, index, head_entries[head_index])


def compose_answer(entry: dict, options: object, text: object) -> str:
    """The `antwort` value from the clicked options and the free text."""
    known = fm.question_options(entry.get("optionen"), entry.get("empfehlung"))
    if not isinstance(options, list) or not all(isinstance(o, str) for o in options):
        raise AnswerError(400, "optionen muss eine Liste von Texten sein.")
    if not isinstance(text, str):
        raise AnswerError(400, "text muss ein Text sein.")
    if unknown := [o for o in options if o not in known]:
        raise AnswerError(409, f"Diese Option gibt es nicht (mehr): {unknown[0][:120]}")
    picked = [o for o in known if o in options]
    if len(picked) > 1 and not (entry.get("mehrfach") is True and entry.get("optionen")):
        raise AnswerError(400, "Bei dieser Entscheidung ist nur eine Option möglich.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if len(text) > MAX_TEXT:
        raise AnswerError(400, f"Der Text ist zu lang (höchstens {MAX_TEXT} Zeichen).")
    if _SURROGATE_RE.search(text):
        raise AnswerError(400, "Der Text enthält ungültige Zeichen.")
    if not picked and not text:
        raise AnswerError(400, "Erst eine Option wählen oder eine Antwort schreiben.")
    if not picked:
        return text
    return "; ".join(picked) + (f" - Anmerkung: {text}" if text else "")


def check_text(text: str, *known: str) -> None:
    """Refuse `text` as _decisions.toml when `feature_map.py --check` finds an error in it that
    none of the `known` versions has: an old error elsewhere must not block a click. The rules on
    options and gates do not count: those are for the session that writes the question."""
    tracked = fm.tracked_files()

    def errors_of(content: str) -> list[str]:
        return fm.check_errors(fm.load_registry(decisions_text=content), tracked)

    errors = errors_of(text)
    for old in known:
        if errors:
            had = set(errors_of(old))
            errors = [e for e in errors if e not in had]
    if errors:
        shown = " · ".join(errors[:5])
        raise AnswerError(422, f"feature_map.py --check lehnt die Änderung ab: {shown}")


def _read(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError as e:
        raise AnswerError(500, f"{path.name} nicht lesbar: {e}") from e


def _write(path: Path, old: bytes, text: str) -> None:
    """Replace the file whole, unless it changed since `old` was read (git checkout, editor)."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        if _read(path) != old:
            raise AnswerError(409, f"{path.name} hat sich gerade geändert, bitte noch einmal.")
        tmp.replace(path)
    except OSError as e:
        raise AnswerError(500, f"{path.name} nicht geschrieben: {e}") from e
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _decode(raw: bytes, path: Path) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise AnswerError(422, f"{path.name} ist kein UTF-8: {e}") from e


def record_answer(
    path: Path,
    did: str,
    options: object,
    text: object,
    today: str | None = None,
    check: Callable[..., None] = check_text,
) -> str:
    """Write the answer to the waiting decision `did`; returns the stored `antwort`."""
    with _write_lock:
        raw = _read(path)
        old = _decode(raw, path)
        antwort = compose_answer(_waiting(old, did), options, text)
        new = set_answer(old, did, antwort, today or date.today().isoformat())
        check(new, old)
        _write(path, raw, new)
        return antwort


def postpone(
    path: Path, did: str, today: str | None = None, check: Callable[..., None] = check_text
) -> None:
    """Set the open decision `did` aside ("Später")."""
    with _write_lock:
        raw = _read(path)
        old = _decode(raw, path)
        if _waiting(old, did).get("status") != "offen":
            raise AnswerError(409, "Diese Frage ist schon zurückgestellt.")
        new = set_later(old, did, today or date.today().isoformat())
        check(new, old)
        _write(path, raw, new)


def _waiting(text: str, did: str) -> dict:
    entries = parse_entries(text)
    entry = entries[_index(entries, did)]
    if entry.get("status") not in fm.WAITING_STATUSES:
        raise AnswerError(409, "Diese Entscheidung ist schon beantwortet.")
    return entry


def undo_answer(
    path: Path, did: str, head: str | None, check: Callable[..., None] = check_text
) -> None:
    """Take an answer or a "Später" back that is not in HEAD yet."""
    if head is None:
        raise AnswerError(409, "Der Stand in git ist nicht lesbar, Zurücknehmen geht gerade nicht.")
    with _write_lock:
        raw = _read(path)
        old = _decode(raw, path)
        entry = next((e for e in parse_entries(head) if e.get("id") == did), None)
        if entry is None or entry.get("status") not in fm.WAITING_STATUSES:
            raise AnswerError(409, "Diese Antwort ist schon übernommen oder steht nicht in git.")
        new = restore_block(old, head, did)
        if new == old:
            raise AnswerError(409, "Hier gibt es nichts zurückzunehmen.")
        check(new, old, head)
        _write(path, raw, new)


def pending_answers(text: str, head: str) -> dict[str, bool]:
    """Decisions answered or set aside since HEAD: id -> can be taken back (HEAD has it open)."""
    try:
        now, before = parse_entries(text), {e.get("id"): e for e in parse_entries(head)}
    except AnswerError:
        return {}
    return {
        str(e["id"]): was.get("status") in fm.WAITING_STATUSES
        for e in now
        if "id" in e
        and (was := before.get(e["id"]) or {}) != e
        and (
            e.get("status") == "beantwortet"
            or (e.get("status") == "zurueckgestellt" and was.get("status") != "zurueckgestellt")
        )
    }
