"""Split the pytest files into parts for the CI matrix, and prove nothing got lost.

    python scripts/ci_test_parts.py --part 2 --of 4    # files of part 2, one per line
    python scripts/ci_test_parts.py --check --of 4     # parts together == full suite

The split is by file: a new test file needs no entry, it lands in the part with the least
work. ``SECONDS`` only balances the parts; a missing or stale number costs time, never a
test. Whoever renames or deletes a file listed in ``SECONDS`` changes the entry too:
tests/test_ci_test_parts.py fails for a name that no longer exists.
Stdlib only (``--check`` runs pytest).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Seconds on the GitHub runner of the files that take 5 s or more, from CI run 52585221993
# (b98030ef, 6837 tests, 1890 s). Method: `gh run view <run> --log` has a timestamp
# per line; the time from one test line to the next, summed per file. Runners differ: in
# run 52596237356 test_usb_cues.py took 416 s and test_usb_metadata_sync_modes.py 241 s.
# test_usb_cues.py was missing here, so its part ran into the 15 minutes of the job.
# Measured on a PC and scaled by 1.2 (test_usb_identity_everywhere.py: 76 s there, 88 s here):
# saved_plays, sync_all_scope, offline_source, metadata_sync(_modes), play_history, manager
# and library_format_swap. Not measured again although it grew: test_usb_same_name.py.
SECONDS: dict[str, int] = {
    "tests/test_usb_same_name.py": 385,
    "tests/test_usb_cues.py": 340,
    "tests/test_usb_offline_source.py": 217,
    "tests/test_usb_metadata_sync_modes.py": 209,
    "tests/test_usb_foreign_backup.py": 208,
    "tests/test_usb_history.py": 119,
    "tests/test_usb_saved_plays.py": 118,
    "tests/test_usb_identity_everywhere.py": 88,
    "tests/test_usb_sync_all_scope.py": 69,
    "tests/test_analysis.py": 57,
    "tests/test_usb_play_history.py": 42,
    "tests/test_usb_metadata_sync.py": 42,
    "tests/test_track_vectors.py": 33,
    "tests/test_usb_artwork_resync.py": 32,
    "tests/test_library_format_swap.py": 25,
    "tests/test_release_files.py": 20,
    "tests/test_anlz_reference_parse.py": 18,
    "tests/test_duplicate_scan.py": 17,
    "tests/test_usb_resync.py": 17,
    "tests/test_usb_case_folders.py": 14,
    "tests/test_sc_fuzzy_index.py": 11,
    "tests/test_onelibrary_track_limit.py": 11,
    "tests/test_library_measure_audio.py": 9,
    "tests/test_onelibrary_template_refs.py": 9,
    "tests/test_bpm_regression_grid.py": 9,
    "tests/test_quality_audit.py": 7,
    "tests/test_rb_sandbox.py": 7,
    "tests/test_sc_playlist_queue.py": 7,
    "tests/test_external_track_match.py": 7,
    "tests/test_data_dir.py": 6,
    "tests/test_master_db_lock_guard.py": 5,
    "tests/test_smart_list_perf.py": 5,
    "tests/test_filetype_repair.py": 5,
    "tests/test_usb_export_fields.py": 5,
    "tests/test_usb_manager.py": 5,
}
_OTHER_SECONDS = 0.3
_COLLECT_TIMEOUT_S = 600


def test_files(root: Path = ROOT) -> list[str]:
    """Every file pytest collects from ``tests/`` (``python_files`` in pyproject.toml)."""
    return sorted(p.relative_to(root).as_posix() for p in (root / "tests").rglob("test_*.py"))


def split(files: Iterable[str], parts: int) -> list[list[str]]:
    """``files`` in ``parts`` lists of about equal work, each file in exactly one."""
    if parts < 1:
        raise ValueError(f"parts must be 1 or more, not {parts}")
    out: list[list[str]] = [[] for _ in range(parts)]
    load = [0.0] * parts
    for name in sorted(files, key=lambda f: (-SECONDS.get(f, _OTHER_SECONDS), f)):
        part = load.index(min(load))
        out[part].append(name)
        load[part] += SECONDS.get(name, _OTHER_SECONDS)
    return [sorted(part) for part in out]


def expected(files: Iterable[str]) -> float:
    """Seconds of pytest that ``SECONDS`` predicts for ``files``."""
    return sum(SECONDS.get(name, _OTHER_SECONDS) for name in files)


def difference(full: Iterable[str], parts: Iterable[Iterable[str]]) -> list[str]:
    """One line per test that the parts run less or more often than the full suite."""
    want, got = Counter(full), Counter(t for part in parts for t in part)
    return [
        f"{t}: full {want[t]}x, parts {got[t]}x" for t in sorted(want | got) if want[t] != got[t]
    ]


def collect(targets: Iterable[str]) -> list[str]:
    """Node ids pytest collects for ``targets``."""
    with tempfile.TemporaryDirectory(prefix="lms-collect-", ignore_cleanup_errors=True) as cache:
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "-p",
                "no:cacheprovider",
                *targets,
            ],
            cwd=ROOT,
            env={**os.environ, "NUMBA_CACHE_DIR": cache},
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_COLLECT_TIMEOUT_S,
            check=False,
        )
    if done.returncode != 0:
        raise RuntimeError(
            f"pytest --collect-only failed ({done.returncode})\n{done.stdout[-3000:]}"
        )
    return [ln for ln in done.stdout.splitlines() if ln.startswith("tests/") and "::" in ln]


def check(parts: int) -> int:
    """0 when the parts together collect exactly what ``pytest tests/`` collects."""
    full = collect(["tests/"])
    per_part = [collect(files) for files in split(test_files(), parts)]
    print(f"full suite: {len(full)} tests; parts: {' + '.join(str(len(p)) for p in per_part)}")
    wrong = difference(full, per_part)
    if not full or wrong:
        print(f"FAIL: {len(wrong)} test(s) differ" if full else "FAIL: nothing collected")
        print("\n".join(wrong[:50]))
        return 1
    print("OK: every test runs in exactly one part")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--of", type=int, required=True, help="number of parts")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--part", type=int, help="print the files of this part (1-based)")
    what.add_argument("--check", action="store_true", help="compare the parts with the full suite")
    args = parser.parse_args(argv)
    if args.of < 1 or (args.part is not None and not 1 <= args.part <= args.of):
        parser.error("--part must be between 1 and --of")
    if args.check:
        return check(args.of)
    files = split(test_files(), args.of)[args.part - 1]
    # stderr: the CI reads the files from stdout. pytest prints the real time at the end.
    print(f"part {args.part}/{args.of}: about {expected(files):.0f} s expected", file=sys.stderr)
    print("\n".join(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
