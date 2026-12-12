#!/usr/bin/env python3
"""Fold changelog fragments from changelog.d/ into the [Unreleased] section of CHANGELOG.md.

Why: every PR used to add its entry at the top of `## [Unreleased]`. As soon as
one merged, every other open PR conflicted there and needed another CI round.
Now each change adds its own file `changelog.d/<slug>.md`. Files never collide;
this script folds them in later (after a batch of merges, before a release).

A fragment is exactly the block that used to go into CHANGELOG.md:

    - USB stick extras:
      - Fixed: CDJ settings with Play Mode "Continue" were never saved. Bad
        values are now refused with the reason and nothing is written.
      - Changed: a save changes only the fields you changed.

Rules (--check enforces them): file name `[a-z0-9][a-z0-9._-]*.md`; the first
line is one group heading `- <Area>:`; below it one or more entries `  - ...`
(two spaces), continuation lines indented by four or more spaces; no blank
lines, no tabs, one group per file. `README.md` and dotfiles are not fragments.

Fold order (deterministic, independent of file dates):
- fragments in file-name order;
- a heading that already exists in [Unreleased] (case and spacing ignored; the
  topmost one if it exists twice) gets the new entries at the top of its group;
- every other heading becomes a new group at the top of [Unreleased], in
  fragment order; fragments sharing a heading are merged into one group; an
  empty [Unreleased] gets exactly one blank line above and below them;
- folded fragments are deleted. A fragment that was folded before (an earlier
  fold whose deletions were not committed, maybe followed by a release cut) is
  deleted without being folded twice; --check reports it as a problem. "Folded
  before" = its entries sit as whole entries under the same heading, in
  [Unreleased] or in the newest release below it. The same text under another
  heading, or only the first lines of a longer entry, is new.

Usage:
    python scripts/changelog_assemble.py            # fold, then delete the fragments
    python scripts/changelog_assemble.py --check    # validate only, exit 1 on problems (CI)
    python scripts/changelog_assemble.py --dry-run  # print the CHANGELOG.md diff, write nothing

Stdlib only.
"""

from __future__ import annotations

import argparse
import contextlib
import difflib
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CHANGELOG = "CHANGELOG.md"
FRAGMENT_DIR = "changelog.d"
NOT_FRAGMENTS = {"readme.md"}

FRAGMENT_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\.md")
UNRELEASED_RE = re.compile(r"## \[unreleased\]\s*", re.IGNORECASE)
GROUP_RE = re.compile(r"- (\S.*):")
ENTRY_RE = re.compile(r"  - \S")
CONTINUATION_RE = re.compile(r" {4,}\S")


@dataclass(frozen=True)
class Problem:
    where: str
    line: int  # 1-based; 0 = the whole file
    message: str

    def __str__(self) -> str:
        loc = f"{self.where}:{self.line}" if self.line else self.where
        return f"{loc}: {self.message}"


@dataclass(frozen=True)
class Fragment:
    path: Path
    heading: str  # "- USB stick extras:"
    entries: tuple[str, ...]  # "  - Fixed: ...", "    continuation"

    @property
    def where(self) -> str:
        return f"{FRAGMENT_DIR}/{self.path.name}"

    @property
    def key(self) -> str:
        return group_key(self.heading) or ""


@dataclass
class Changelog:
    lines: list[str]
    newline: str
    final_newline: bool
    start: int  # index of the "## [Unreleased]" line
    end: int  # index of the next "## " heading, or len(lines)

    def render(self, lines: list[str]) -> str:
        return self.newline.join(lines) + (self.newline if self.final_newline else "")

    def searched_sections(self) -> list[tuple[str, int, int]]:
        """(label, first, stop) of [Unreleased] and of the newest release below it.

        A release cut right after a fold moves the folded entries out of
        [Unreleased]; a fragment left behind must still count as folded.
        """
        lines, end = self.lines, self.end
        sections = [("[Unreleased]", self.start + 1, end)]
        if end < len(lines):
            heads = (i for i in range(end + 1, len(lines)) if lines[i].startswith("## "))
            sections.append((f"'{lines[end].rstrip()}'", end + 1, next(heads, len(lines))))
        return sections


@dataclass
class FoldResult:
    text: str
    placed: list[tuple[Fragment, str]] = field(default_factory=list)
    duplicates: list[tuple[Fragment, str]] = field(default_factory=list)  # (fragment, where)


def group_key(line: str) -> str | None:
    """'- USB  Export:' -> 'usb export'; None if the line is no group heading."""
    m = GROUP_RE.fullmatch(line.rstrip())
    return " ".join(m.group(1).split()).casefold() if m else None


def heading_text(line: str) -> str:
    m = GROUP_RE.fullmatch(line.rstrip())
    return m.group(1) if m else line.strip()


def parse_fragment(path: Path, text: str) -> tuple[Fragment | None, list[Problem]]:
    where = f"{FRAGMENT_DIR}/{path.name}"
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in text.split("\n")]
    filled = [i for i, ln in enumerate(lines) if ln]
    if not filled:
        return None, [Problem(where, 0, "empty fragment")]
    first, last = filled[0], filled[-1]
    problems: list[Problem] = []
    for i in range(first, last + 1):
        if "\t" in lines[i]:
            problems.append(Problem(where, i + 1, "tab character - indent with spaces"))
    if "\t" not in lines[first] and not GROUP_RE.fullmatch(lines[first]):
        problems.append(
            Problem(
                where,
                first + 1,
                "first line must be one group heading like '- USB export:' "
                "(no indent, ends with ':')",
            )
        )
    body = lines[first + 1 : last + 1]
    if not body:
        problems.append(
            Problem(where, first + 1, "no entry below the heading - add '  - Fixed: ...'")
        )
    for offset, ln in enumerate(body):
        no = first + 2 + offset
        if "\t" in ln or ENTRY_RE.match(ln):
            continue
        if not ln:
            problems.append(Problem(where, no, "blank line inside the fragment - remove it"))
        elif CONTINUATION_RE.match(ln):
            if offset == 0:
                problems.append(
                    Problem(where, no, "the line below the heading must start an entry: '  - ...'")
                )
        elif GROUP_RE.fullmatch(ln):
            problems.append(
                Problem(where, no, "second group heading - one group per fragment, own file for it")
            )
        elif ln.startswith("- "):
            problems.append(
                Problem(where, no, "entry not indented - entries start with '  - ' (two spaces)")
            )
        else:
            problems.append(
                Problem(
                    where,
                    no,
                    "bad indent - entries start with '  - ' (two spaces), "
                    "continuation lines with four spaces",
                )
            )
    if problems:
        return None, problems
    return Fragment(path, lines[first], tuple(body)), []


def load_fragments(root: Path) -> tuple[list[Fragment], list[Problem]]:
    frag_dir = root / FRAGMENT_DIR
    if not frag_dir.is_dir():
        return [], []
    fragments: list[Fragment] = []
    problems: list[Problem] = []
    for path in sorted(frag_dir.iterdir(), key=lambda p: p.name):
        name = path.name
        if name.startswith(".") or name.lower() in NOT_FRAGMENTS:
            continue
        where = f"{FRAGMENT_DIR}/{name}"
        if path.is_dir():
            problems.append(
                Problem(where, 0, "folder inside changelog.d/ - fragments are plain files")
            )
            continue
        if not FRAGMENT_NAME_RE.fullmatch(name):
            problems.append(
                Problem(
                    where, 0, "bad file name - use lowercase '<slug>.md' (a-z, 0-9, '-', '_', '.')"
                )
            )
            continue
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            problems.append(Problem(where, 0, "not UTF-8 - save the file as UTF-8"))
            continue
        except OSError as exc:
            problems.append(Problem(where, 0, f"unreadable: {exc}"))
            continue
        frag, errors = parse_fragment(path, text)
        problems.extend(errors)
        if frag is not None:
            fragments.append(frag)
    return fragments, problems


def parse_changelog(text: str) -> tuple[Changelog | None, list[Problem]]:
    newline = "\r\n" if "\r\n" in text else "\n"
    body = text.replace("\r\n", "\n")
    final_newline = body.endswith("\n")
    lines = body.split("\n")
    if final_newline:
        lines.pop()
    hits = [i for i, ln in enumerate(lines) if UNRELEASED_RE.fullmatch(ln)]
    if not hits:
        return None, [
            Problem(CHANGELOG, 0, "no '## [Unreleased]' heading - fragments have no target")
        ]
    if len(hits) > 1:
        return None, [
            Problem(CHANGELOG, hits[1] + 1, "second '## [Unreleased]' heading - keep one")
        ]
    start = hits[0]
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return Changelog(lines, newline, final_newline, start, end), []


def find_group(cl: Changelog, key: str) -> int | None:
    """Index of the topmost '- <heading>:' line in [Unreleased] that heads entries."""
    for i in range(cl.start + 1, cl.end - 1):
        if group_key(cl.lines[i]) == key and ENTRY_RE.match(cl.lines[i + 1]):
            return i
    return None


def heading_above(lines: list[str], i: int, lo: int) -> int | None:
    """Index of the '- <heading>:' line whose group holds line i, or None."""
    j = i - 1
    while j >= lo and (ENTRY_RE.match(lines[j]) or CONTINUATION_RE.match(lines[j])):
        j -= 1
    return j if j >= lo and group_key(lines[j]) is not None else None


def find_folded(cl: Changelog, frag: Fragment) -> tuple[str, int] | None:
    """(section label, line index) where `frag` was already folded, else None.

    Folded = its entries sit as whole entries (the next line starts no
    continuation) in a group with the same heading, in [Unreleased] or the
    newest release. Anything looser would drop a real fragment silently.
    """
    n = len(frag.entries)
    for label, lo, hi in cl.searched_sections():
        for i in range(lo, hi - n + 1):
            if cl.lines[i].rstrip() != frag.entries[0]:
                continue
            if tuple(ln.rstrip() for ln in cl.lines[i : i + n]) != frag.entries:
                continue
            if i + n < hi and CONTINUATION_RE.match(cl.lines[i + n]):
                continue
            heading = heading_above(cl.lines, i, lo)
            if heading is not None and group_key(cl.lines[heading]) == frag.key:
                return label, i
    return None


def fold(cl: Changelog, fragments: list[Fragment]) -> FoldResult:
    result = FoldResult(text="")
    groups: dict[str, list[Fragment]] = {}
    first: dict[tuple[str, tuple[str, ...]], Fragment] = {}
    for frag in fragments:
        found = find_folded(cl, frag)
        if found is not None:
            label, index = found
            result.duplicates.append((frag, f"{CHANGELOG} {label} (line {index + 1})"))
            continue
        twin = first.setdefault((frag.key, frag.entries), frag)
        if twin is not frag:
            result.duplicates.append((frag, twin.where))
            continue
        groups.setdefault(frag.key, []).append(frag)

    lines = list(cl.lines)
    top = next((i for i in range(cl.start + 1, cl.end) if lines[i].strip()), None)
    new_block: list[str] = []
    into_existing: list[tuple[int, list[str]]] = []
    for key, frags in groups.items():
        entries = [ln for frag in frags for ln in frag.entries]
        at = find_group(cl, key)
        if at is None:
            new_block.append(frags[0].heading)
            new_block.extend(entries)
            where = f"new group '{heading_text(frags[0].heading)}' at the top"
        else:
            into_existing.append((at, entries))
            where = f"into '{heading_text(cl.lines[at])}' (line {at + 1})"
        result.placed.extend((frag, where) for frag in frags)

    # Bottom-up, so earlier insertions do not shift later targets. Every group
    # heading sits at or below `top`, so `top` stays valid for the new groups.
    for at, entries in sorted(into_existing, key=lambda item: item[0], reverse=True):
        lines[at + 1 : at + 1] = entries
    if new_block:
        if top is None:  # empty [Unreleased]: exactly one blank line on each side
            below = [""] if cl.end < len(cl.lines) else []
            lines[cl.start + 1 : cl.end] = ["", *new_block, *below]
        else:
            lines[top:top] = new_block
    result.text = cl.render(lines)
    return result


def write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        # mkstemp creates the file 0600; without this a fold would leave
        # CHANGELOG.md readable by its owner only (git does not track that bit).
        with contextlib.suppress(OSError):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def run(root: Path, mode: str) -> int:
    """mode: 'check', 'dry-run' or 'fold'. Returns the process exit code."""
    fragments, problems = load_fragments(root)
    changelog_path = root / CHANGELOG
    original: str | None = None
    try:
        original = changelog_path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        problems.append(Problem(CHANGELOG, 0, "missing"))
    except (OSError, UnicodeDecodeError) as exc:
        problems.append(Problem(CHANGELOG, 0, f"unreadable: {exc}"))
    cl: Changelog | None = None
    if original is not None:
        cl, errors = parse_changelog(original)
        problems.extend(errors)
    result = fold(cl, fragments) if cl is not None and fragments else None
    if mode == "check" and result is not None:
        for frag, where in result.duplicates:
            problems.append(Problem(frag.where, 0, f"already in {where} - delete it"))

    if problems:
        for problem in problems:
            print(problem)
        print(
            f"changelog: {_plural(len(problems), 'problem')} - nothing written. "
            f"Format: {FRAGMENT_DIR}/README.md"
        )
        return 1
    if mode == "check":
        print(f"changelog: {_plural(len(fragments), 'fragment')} OK")
        return 0
    if result is None or original is None:
        print(f"No fragments in {FRAGMENT_DIR}/ - CHANGELOG.md unchanged.")
        return 0

    gone = [frag for frag, _ in result.placed] + [frag for frag, _ in result.duplicates]
    if mode == "dry-run":
        diff = difflib.unified_diff(
            original.replace("\r\n", "\n").split("\n"),
            result.text.replace("\r\n", "\n").split("\n"),
            fromfile=f"a/{CHANGELOG}",
            tofile=f"b/{CHANGELOG}",
            lineterm="",
        )
        for row in diff:
            print(row)
        for frag, where in result.placed:
            print(f"would fold {frag.where} -> {where}")
        for frag, where in result.duplicates:
            print(f"would delete {frag.where} (already in {where})")
        return 0

    if result.text != original:
        try:
            write_atomic(changelog_path, result.text)
        except OSError as exc:
            print(f"{CHANGELOG}: write failed ({exc}) - nothing changed, fragments kept")
            return 1
    for frag, where in result.placed:
        print(f"folded {frag.where} -> {where}")
    for frag, where in result.duplicates:
        print(f"skipped {frag.where} - already in {where}")
    failed: list[str] = []
    for frag in gone:
        try:
            frag.path.unlink()
        except OSError as exc:
            failed.append(f"{frag.where} ({exc})")
    if failed:
        print("Could not delete (already folded - delete by hand, a re-run skips them):")
        for item in failed:
            print(f"  {item}")
        return 1
    print(
        f"Deleted {_plural(len(gone), 'fragment')}. "
        f"Commit both together: git add {CHANGELOG} {FRAGMENT_DIR}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    with contextlib.suppress(AttributeError, ValueError):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate only; exit 1 on problems")
    mode.add_argument("--dry-run", action="store_true", help="print the diff, write nothing")
    ap.add_argument("--root", type=Path, default=REPO_ROOT, help="repo root (default: this one)")
    args = ap.parse_args(argv)
    return run(args.root, "check" if args.check else "dry-run" if args.dry_run else "fold")


if __name__ == "__main__":
    sys.exit(main())
