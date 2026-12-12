"""Tests for scripts/changelog_assemble.py: changelog.d/ fragments -> CHANGELOG.md."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import changelog_assemble as ca  # noqa: E402

BASE = """# Changelog

## [Unreleased]

- USB stick extras:
  - Fixed: settings were never saved.
- Library:
  - Added: every column sorts.
    Second line of the entry.

## v1.0.0-beta — 2026-05-07

First public beta.
"""

PLAYER = "- Player:\n  - Fixed: seek jumped back.\n"


def make_repo(root: Path, changelog: str = BASE, fragments: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "CHANGELOG.md").write_bytes(changelog.encode("utf-8"))
    frag_dir = root / "changelog.d"
    frag_dir.mkdir(exist_ok=True)
    (frag_dir / "README.md").write_bytes(b"# changelog.d\n\nNot a fragment.\n")
    for name, text in (fragments or {}).items():
        (frag_dir / name).write_bytes(text.encode("utf-8"))
    return root


def read_changelog(root: Path) -> str:
    return (root / "CHANGELOG.md").read_bytes().decode("utf-8")


def left(root: Path) -> list[str]:
    return sorted(p.name for p in (root / "changelog.d").iterdir())


def run(root: Path, *flags: str) -> int:
    return ca.main([*flags, "--root", str(root)])


# --- folding -----------------------------------------------------------------


def test_no_fragments_leaves_changelog_untouched(tmp_path, capsys):
    root = make_repo(tmp_path)
    path = root / "CHANGELOG.md"
    before, mtime = path.read_bytes(), path.stat().st_mtime_ns

    assert run(root) == 0

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == mtime
    assert "CHANGELOG.md unchanged" in capsys.readouterr().out
    assert left(root) == ["README.md"]


def test_new_group_goes_to_the_top_and_the_fragment_is_deleted(tmp_path):
    root = make_repo(tmp_path, fragments={"player.md": PLAYER})

    assert run(root) == 0

    assert read_changelog(root) == BASE.replace(
        "## [Unreleased]\n\n", "## [Unreleased]\n\n" + PLAYER
    )
    assert left(root) == ["README.md"]


def test_existing_heading_gets_the_entries_at_the_top_of_its_group(tmp_path):
    fragment = "- usb  STICK extras:\n  - Fixed: colours never reached the stick.\n    More.\n"
    root = make_repo(tmp_path, fragments={"usb-colours.md": fragment})

    assert run(root) == 0

    assert read_changelog(root) == BASE.replace(
        "- USB stick extras:\n",
        "- USB stick extras:\n  - Fixed: colours never reached the stick.\n    More.\n",
    )


def test_new_groups_and_existing_groups_in_one_fold(tmp_path):
    """New groups go above everything; entries for the top group and a lower group
    land at the top of their own group - the insert positions do not shift each other."""
    fragments = {
        "a-library.md": "- Library:\n  - Fixed: lower group.\n",
        "b-player.md": PLAYER,
        "c-usb.md": "- USB stick extras:\n  - Fixed: top group.\n",
        "d-waveforms.md": "- Waveforms:\n  - Fixed: second new group.\n",
    }
    root = make_repo(tmp_path, fragments=fragments)

    assert run(root) == 0

    assert read_changelog(root) == (
        "# Changelog\n\n## [Unreleased]\n\n"
        "- Player:\n  - Fixed: seek jumped back.\n"
        "- Waveforms:\n  - Fixed: second new group.\n"
        "- USB stick extras:\n  - Fixed: top group.\n  - Fixed: settings were never saved.\n"
        "- Library:\n  - Fixed: lower group.\n  - Added: every column sorts.\n"
        "    Second line of the entry.\n\n"
        "## v1.0.0-beta — 2026-05-07\n\nFirst public beta.\n"
    )
    assert left(root) == ["README.md"]


def test_topmost_group_wins_when_a_heading_exists_twice(tmp_path):
    changelog = BASE.replace(
        "- Library:\n", "- Library:\n  - Fixed: old.\n- Player:\n  - Fixed: x.\n- Library:\n"
    )
    root = make_repo(
        tmp_path, changelog=changelog, fragments={"lib.md": "- Library:\n  - Fixed: new.\n"}
    )

    assert run(root) == 0

    assert read_changelog(root) == changelog.replace(
        "- Library:\n  - Fixed: old.\n", "- Library:\n  - Fixed: new.\n  - Fixed: old.\n", 1
    )


def test_order_follows_file_names_not_creation_order(tmp_path):
    fragments = {
        "c-more.md": "- player:\n  - Fixed: third.\n",
        "a-first.md": "- Waveforms:\n  - Fixed: first.\n",
        "b-second.md": "- Player:\n  - Fixed: second.\n",
    }
    one = make_repo(tmp_path / "one", fragments=fragments)
    two = make_repo(tmp_path / "two", fragments=dict(reversed(list(fragments.items()))))

    assert run(one) == 0
    assert run(two) == 0

    # One block per heading (case ignored), spelled like the first fragment's.
    expected = BASE.replace(
        "## [Unreleased]\n\n",
        "## [Unreleased]\n\n"
        "- Waveforms:\n  - Fixed: first.\n"
        "- Player:\n  - Fixed: second.\n  - Fixed: third.\n",
    )
    assert read_changelog(one) == expected
    assert read_changelog(two) == expected
    assert left(one) == left(two) == ["README.md"]


def test_continuation_and_nested_lines_are_kept_trailing_spaces_dropped(tmp_path):
    fragment = (
        "\n- Player:   \n"
        "  - Fixed: seek jumped back.  \n"
        "    It now stays put.\n"
        "    - nested detail\n"
        "      deeper line\n\n\n"
    )
    root = make_repo(tmp_path, fragments={"player.md": fragment})

    assert run(root) == 0

    block = (
        "- Player:\n  - Fixed: seek jumped back.\n    It now stays put.\n"
        "    - nested detail\n      deeper line\n"
    )
    assert read_changelog(root) == BASE.replace(
        "## [Unreleased]\n\n", "## [Unreleased]\n\n" + block
    )


def test_bom_and_crlf_in_a_fragment_are_normalised(tmp_path):
    root = make_repo(tmp_path)
    (root / "changelog.d" / "player.md").write_bytes(
        b"\xef\xbb\xbf- Player:\r\n  - Fixed: seek jumped back.\r\n"
    )

    assert run(root) == 0

    text = read_changelog(root)
    assert "\r" not in text and "\ufeff" not in text
    assert text == BASE.replace("## [Unreleased]\n\n", "## [Unreleased]\n\n" + PLAYER)


def test_crlf_changelog_keeps_crlf(tmp_path):
    root = make_repo(tmp_path, changelog=BASE.replace("\n", "\r\n"), fragments={"p.md": PLAYER})

    assert run(root) == 0

    expected = BASE.replace("## [Unreleased]\n\n", "## [Unreleased]\n\n" + PLAYER)
    assert read_changelog(root) == expected.replace("\n", "\r\n")


@pytest.mark.parametrize(
    ("changelog", "expected"),
    [
        (
            "# Changelog\n\n## [Unreleased]\n\n## v1.0.0 — 2026-05-07\n\nx\n",
            "# Changelog\n\n## [Unreleased]\n\n" + PLAYER + "\n## v1.0.0 — 2026-05-07\n\nx\n",
        ),
        (
            "# Changelog\n\n## [Unreleased]\n## v1.0.0 — 2026-05-07\n",
            "# Changelog\n\n## [Unreleased]\n\n" + PLAYER + "\n## v1.0.0 — 2026-05-07\n",
        ),
        ("# Changelog\n\n## [Unreleased]\n", "# Changelog\n\n## [Unreleased]\n\n" + PLAYER),
        (
            "# Changelog\n\n## [Unreleased]\n\n\n## v1.0.0 — 2026-05-07\n\nx\n",
            "# Changelog\n\n## [Unreleased]\n\n" + PLAYER + "\n## v1.0.0 — 2026-05-07\n\nx\n",
        ),
        ("# Changelog\n\n## [Unreleased]\n\n\n", "# Changelog\n\n## [Unreleased]\n\n" + PLAYER),
    ],
    ids=["blank-line", "no-blank-line", "end-of-file", "two-blank-lines", "blank-lines-at-eof"],
)
def test_empty_unreleased_section(tmp_path, changelog, expected):
    """An empty [Unreleased] gets exactly one blank line above and below the new groups."""
    root = make_repo(tmp_path, changelog=changelog, fragments={"player.md": PLAYER})

    assert run(root) == 0

    assert read_changelog(root) == expected


def test_fragment_already_in_changelog_is_deleted_not_folded_twice(tmp_path, capsys):
    stale = "- USB stick extras:\n  - Fixed: settings were never saved.\n"
    root = make_repo(tmp_path, fragments={"stale.md": stale, "player.md": PLAYER})

    assert run(root, "--check") == 1
    out = capsys.readouterr().out
    assert "changelog.d/stale.md: already in CHANGELOG.md [Unreleased] (line 6)" in out

    assert run(root) == 0

    assert read_changelog(root) == BASE.replace(
        "## [Unreleased]\n\n", "## [Unreleased]\n\n" + PLAYER
    )
    assert left(root) == ["README.md"]


def test_identical_fragments_in_one_batch_fold_once(tmp_path, capsys):
    root = make_repo(tmp_path, fragments={"a.md": PLAYER, "b.md": PLAYER})

    assert run(root, "--check") == 1
    assert "changelog.d/b.md: already in changelog.d/a.md - delete it" in capsys.readouterr().out

    assert run(root) == 0

    assert read_changelog(root).count("seek jumped back") == 1
    assert left(root) == ["README.md"]


@pytest.mark.parametrize(
    ("fragment", "expected"),
    [
        (
            "- Player:\n  - Fixed: settings were never saved.\n",
            BASE.replace(
                "## [Unreleased]\n\n",
                "## [Unreleased]\n\n- Player:\n  - Fixed: settings were never saved.\n",
            ),
        ),
        (
            "- Library:\n  - Added: every column sorts.\n",
            BASE.replace("- Library:\n", "- Library:\n  - Added: every column sorts.\n"),
        ),
    ],
    ids=["same-text-under-another-heading", "first-line-of-a-longer-entry"],
)
def test_only_whole_entries_under_the_same_heading_count_as_folded(
    tmp_path, capsys, fragment, expected
):
    """Text that matches only under another heading, or only the start of a longer
    entry, is new: --check passes and the fold adds it instead of deleting it."""
    root = make_repo(tmp_path, fragments={"new.md": fragment})

    assert run(root, "--check") == 0
    assert "1 fragment OK" in capsys.readouterr().out

    assert run(root) == 0

    assert read_changelog(root) == expected
    assert left(root) == ["README.md"]


def test_same_entries_under_different_headings_in_one_batch_both_fold(tmp_path):
    fragments = {
        "a-player.md": "- Player:\n  - Fixed: typo.\n",
        "b-waveforms.md": "- Waveforms:\n  - Fixed: typo.\n",
    }
    root = make_repo(tmp_path, fragments=fragments)

    assert run(root, "--check") == 0
    assert run(root) == 0

    assert read_changelog(root) == BASE.replace(
        "## [Unreleased]\n\n",
        "## [Unreleased]\n\n- Player:\n  - Fixed: typo.\n- Waveforms:\n  - Fixed: typo.\n",
    )


def test_fragment_left_behind_by_a_fold_is_caught_after_a_release_cut(tmp_path, capsys):
    """Fold, release cut, fragment deletion not committed: the entries now sit in the
    newest release, not in [Unreleased] - --check must still flag the fragment, and a
    second fold must not add the released entries to [Unreleased] again."""
    root = make_repo(tmp_path, fragments={"player.md": PLAYER})
    assert run(root) == 0
    cut = read_changelog(root).replace(
        "## [Unreleased]\n", "## [Unreleased]\n\n## v1.1.0 — 2026-12-11\n", 1
    )
    (root / "CHANGELOG.md").write_bytes(cut.encode("utf-8"))
    (root / "changelog.d" / "player.md").write_bytes(PLAYER.encode("utf-8"))

    assert run(root, "--check") == 1
    assert (
        "changelog.d/player.md: already in CHANGELOG.md '## v1.1.0 — 2026-12-11' (line 8)"
        in capsys.readouterr().out
    )

    assert run(root) == 0

    assert read_changelog(root) == cut
    assert left(root) == ["README.md"]


def test_failed_delete_is_reported_and_a_rerun_skips_the_folded_fragment(
    tmp_path, monkeypatch, capsys
):
    usb = "- USB stick extras:\n  - Fixed: colours never reached the stick.\n"
    root = make_repo(tmp_path, fragments={"player.md": PLAYER, "usb.md": usb})
    real_unlink = Path.unlink

    def locked(self, *args, **kwargs):
        if self.name == "player.md":
            raise PermissionError("open in an editor")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)

    assert run(root) == 1

    out = capsys.readouterr().out
    assert "Could not delete" in out
    assert "changelog.d/player.md (open in an editor)" in out
    folded = read_changelog(root)
    assert folded == BASE.replace("## [Unreleased]\n\n", "## [Unreleased]\n\n" + PLAYER).replace(
        "- USB stick extras:\n", usb
    )
    assert left(root) == ["README.md", "player.md"]

    monkeypatch.undo()
    assert run(root) == 0

    assert "skipped changelog.d/player.md - already in CHANGELOG.md [Unreleased] (line 6)" in (
        capsys.readouterr().out
    )
    assert read_changelog(root) == folded
    assert left(root) == ["README.md"]


def test_dry_run_prints_the_diff_and_writes_nothing(tmp_path, capsys):
    root = make_repo(tmp_path, fragments={"player.md": PLAYER})
    before = (root / "CHANGELOG.md").read_bytes()

    assert run(root, "--dry-run") == 0

    out = capsys.readouterr().out
    assert "+- Player:" in out
    assert "+  - Fixed: seek jumped back." in out
    assert "would fold changelog.d/player.md -> new group 'Player' at the top" in out
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert left(root) == ["README.md", "player.md"]


def test_failed_write_keeps_changelog_and_fragments(tmp_path, monkeypatch, capsys):
    root = make_repo(tmp_path, fragments={"player.md": PLAYER})
    before = (root / "CHANGELOG.md").read_bytes()

    def locked(src, dst):
        raise PermissionError("file is locked")

    monkeypatch.setattr(ca.os, "replace", locked)

    assert run(root) == 1

    assert "write failed" in capsys.readouterr().out
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert left(root) == ["README.md", "player.md"]
    assert sorted(p.name for p in root.iterdir()) == ["CHANGELOG.md", "changelog.d"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_fold_keeps_the_changelog_file_mode(tmp_path):
    """The temp file behind the atomic write is created 0600; the fold must not
    leave CHANGELOG.md readable by its owner only."""
    root = make_repo(tmp_path, fragments={"player.md": PLAYER})
    path = root / "CHANGELOG.md"
    path.chmod(0o664)

    assert run(root) == 0

    assert "seek jumped back" in read_changelog(root)
    assert stat.S_IMODE(path.stat().st_mode) == 0o664


# --- validation --------------------------------------------------------------


def test_check_accepts_valid_fragments(tmp_path, capsys):
    root = make_repo(
        tmp_path,
        fragments={"player.md": PLAYER, "usb_2.fix.md": "- USB stick extras:\n  - Fixed: y.\n"},
    )
    (root / "changelog.d" / ".gitkeep").write_bytes(b"")

    assert run(root, "--check") == 0

    assert "changelog: 2 fragments OK" in capsys.readouterr().out
    assert read_changelog(root) == BASE


@pytest.mark.parametrize(
    ("name", "text", "where", "message"),
    [
        ("empty.md", "\n \n", "changelog.d/empty.md", "empty fragment"),
        ("entry-only.md", "  - Fixed: x\n", "changelog.d/entry-only.md:1", "group heading"),
        ("no-colon.md", "- Player\n  - Fixed: x\n", "changelog.d/no-colon.md:1", "group heading"),
        ("no-entry.md", "- Player:\n", "changelog.d/no-entry.md:1", "no entry below the heading"),
        ("flat.md", "- Player:\n- Fixed: x\n", "changelog.d/flat.md:2", "entry not indented"),
        (
            "two-groups.md",
            "- Player:\n  - Fixed: x\n- Library:\n  - Fixed: y\n",
            "changelog.d/two-groups.md:3",
            "one group per fragment",
        ),
        (
            "blank.md",
            "- Player:\n  - Fixed: x\n\n  - Fixed: y\n",
            "changelog.d/blank.md:3",
            "blank line inside the fragment",
        ),
        ("indent.md", "- Player:\n   - Fixed: x\n", "changelog.d/indent.md:2", "bad indent"),
        (
            "continuation.md",
            "- Player:\n    loose text\n",
            "changelog.d/continuation.md:2",
            "must start an entry",
        ),
        ("tab.md", "- Player:\n\t- Fixed: x\n", "changelog.d/tab.md:2", "tab character"),
        ("Upper.md", PLAYER, "changelog.d/Upper.md", "bad file name"),
        ("with space.md", PLAYER, "changelog.d/with space.md", "bad file name"),
        ("player.txt", PLAYER, "changelog.d/player.txt", "bad file name"),
        ("-player.md", PLAYER, "changelog.d/-player.md", "bad file name"),
    ],
)
def test_check_rejects_bad_fragments_and_fold_writes_nothing(
    tmp_path, capsys, name, text, where, message
):
    root = make_repo(tmp_path, fragments={name: text})
    before = (root / "CHANGELOG.md").read_bytes()

    assert run(root, "--check") == 1
    out = capsys.readouterr().out
    assert f"{where}: " in out
    assert message in out

    assert run(root) == 1
    assert (root / "CHANGELOG.md").read_bytes() == before
    assert name in left(root)


def test_check_rejects_non_utf8_and_subfolders(tmp_path, capsys):
    root = make_repo(tmp_path)
    (root / "changelog.d" / "latin1.md").write_bytes("- Größe:\n  - Fixed: x\n".encode("latin-1"))
    (root / "changelog.d" / "nested").mkdir()

    assert run(root, "--check") == 1

    out = capsys.readouterr().out
    assert "changelog.d/latin1.md: not UTF-8" in out
    assert "changelog.d/nested: folder inside changelog.d/" in out


@pytest.mark.parametrize(
    ("changelog", "message"),
    [
        ("# Changelog\n\n- Player:\n  - Fixed: x\n", "no '## [Unreleased]' heading"),
        ("## [Unreleased]\n\n## [Unreleased]\n", "CHANGELOG.md:3: second '## [Unreleased]'"),
    ],
)
def test_check_needs_exactly_one_unreleased_heading(tmp_path, capsys, changelog, message):
    root = make_repo(tmp_path, changelog=changelog)

    assert run(root, "--check") == 1

    assert message in capsys.readouterr().out


def test_missing_fragment_folder_means_no_fragments(tmp_path, capsys):
    (tmp_path / "CHANGELOG.md").write_bytes(BASE.encode("utf-8"))

    assert run(tmp_path, "--check") == 0
    assert run(tmp_path) == 0

    assert read_changelog(tmp_path) == BASE


# --- the real repo -----------------------------------------------------------


def _standard_groups(cl: ca.Changelog) -> list[tuple[int, list[tuple[int, int]], int]]:
    """(heading, [(entry_start, entry_end)], group_end) per '- X:' group in [Unreleased]."""
    out = []
    i = cl.start + 1
    while i < cl.end - 1:
        if not (ca.group_key(cl.lines[i]) and ca.ENTRY_RE.match(cl.lines[i + 1])):
            i += 1
            continue
        j, entries = i + 1, []
        while j < cl.end and (
            ca.ENTRY_RE.match(cl.lines[j]) or ca.CONTINUATION_RE.match(cl.lines[j])
        ):
            if ca.ENTRY_RE.match(cl.lines[j]):
                entries.append((j, j + 1))
            else:
                entries[-1] = (entries[-1][0], j + 1)
            j += 1
        out.append((i, entries, j))
        i = j
    return out


def _already_folded(cl: ca.Changelog, cut: tuple[int, int], fragment: list[str]) -> bool:
    """True if `fragment` still counts as folded once lines[cut] are cut out."""
    reduced, problems = ca.parse_changelog(cl.render(cl.lines[: cut[0]] + cl.lines[cut[1] :]))
    assert reduced is not None, problems
    frag = ca.Fragment(Path("probe.md"), fragment[0], tuple(fragment[1:]))
    return ca.find_folded(reduced, frag) is not None


def _round_trip(text: str, tmp_path: Path) -> int:
    """Cut [Unreleased] groups and entries of `text` out into fragments, fold each back
    in, require the original bytes. Returns the number of cases checked.

    Left out, because the answer depends on the file's history and not on the fold:
    a heading or entry that exists twice (merged on purpose), a blank line after the
    top group (a new group lands right above the first content line), trailing
    whitespace (markdown hard break) and tabs (fragments drop / refuse them).
    """
    cl, problems = ca.parse_changelog(text)
    assert cl is not None, problems
    lines = cl.lines
    groups = _standard_groups(cl)
    keys = [ca.group_key(lines[h]) for h, _, _ in groups]
    cases: list[tuple[str, tuple[int, int], list[str]]] = []

    if groups:
        # The top group, folded back in as a new group: right above the next content
        # line, or alone in [Unreleased] with one blank line on each side.
        heading, _, end = groups[0]
        first_content = next(i for i in range(cl.start + 1, cl.end) if lines[i].strip())
        followed = end < cl.end and bool(lines[end].strip())
        alone = lines[cl.start + 1 : heading] == [""] and lines[end : cl.end] == (
            [""] if cl.end < len(lines) else []
        )
        if heading == first_content and (followed or alone) and keys.count(keys[0]) == 1:
            cases.append(("top", (heading, end), lines[heading:end]))

    # The first entry of every multi-entry group whose heading is unique, merged back in.
    for n, (heading, entries, _) in enumerate(groups):
        start, stop = entries[0]
        if len(entries) >= 2 and keys.count(keys[n]) == 1:
            cases.append((f"entry{n}", (start, stop), [lines[heading], *lines[start:stop]]))

    checked = 0
    for name, (cut_start, cut_stop), fragment in cases:
        if any(ln != ln.rstrip() or "\t" in ln for ln in fragment):
            continue
        if _already_folded(cl, (cut_start, cut_stop), fragment):
            continue
        root = make_repo(
            tmp_path / name,
            changelog=cl.render(lines[:cut_start] + lines[cut_stop:]),
            fragments={f"{name}.md": "\n".join(fragment) + "\n"},
        )
        assert run(root) == 0, (name, fragment[0])
        assert read_changelog(root) == text, (name, fragment[0])
        checked += 1
    return checked


def test_real_changelog_round_trips_through_fragments(tmp_path):
    """Today's [Unreleased] entries, cut back out into fragments, fold back byte for byte."""
    real = (ROOT / "CHANGELOG.md").read_bytes().decode("utf-8")
    if not _round_trip(real, tmp_path):
        pytest.skip("no [Unreleased] group fits a byte-exact round trip right now")


POST_RELEASE = "# Changelog\n\n## [Unreleased]\n\n## v1.2.0 — 2026-12-01\n\n- Old:\n  - Fixed: o.\n"


def test_round_trip_after_a_release_cut_and_one_fold(tmp_path):
    """A release cut empties [Unreleased]; after the next fold of one fragment the top
    group must round-trip (it used to come back with one blank line too many)."""
    root = make_repo(tmp_path / "repo", changelog=POST_RELEASE, fragments={"player.md": PLAYER})
    assert run(root) == 0
    folded = read_changelog(root)
    assert folded == POST_RELEASE.replace(
        "## [Unreleased]\n\n", "## [Unreleased]\n\n" + PLAYER + "\n"
    )

    assert _round_trip(folded, tmp_path / "round-trip") == 1


@pytest.mark.parametrize(
    ("unreleased", "checked"),
    [
        ("- A:\n  - a1.\n- B:\n  - b1.\n  - b2.\n", 2),
        ("- A:\n  - a1.\n  - a2.\n\n- B:\n  - b1.\n  - b2.\n", 2),
        (
            "- A:\n  - a1.  \n  - a2.\n- B:\n  - b1.\n    tab\there\n  - b2.\n"
            "- C:\n  - c1.\n  - c2.\n",
            1,
        ),
    ],
    ids=["next-group-follows", "blank-line-after-the-top-group", "hard-break-and-tab"],
)
def test_round_trip_leaves_out_what_a_fold_cannot_reproduce(tmp_path, unreleased, checked):
    text = "# Changelog\n\n## [Unreleased]\n\n" + unreleased + "\n## v1.0.0 — 2026-05-07\n\nx\n"

    assert _round_trip(text, tmp_path) == checked


def test_repo_fragments_pass_check(capsys):
    """Same as the CI step: every fragment committed in changelog.d/ is well-formed."""
    assert ca.main(["--check"]) == 0, capsys.readouterr().out
