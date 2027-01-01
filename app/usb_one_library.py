"""
USB OneLibrary writer — uses rbox.OneLibrary to build PIONEER/rekordbox/exportLibrary.db
that CDJ-3000 (and other modern Pioneer hardware) reads natively.

Workflow:
  1. Create empty exportLibrary.db at PIONEER/rekordbox/
  2. Iterate LibrarySource → insert artists, albums, genres, keys, labels (deduped)
  3. Insert contents (tracks) with FK references
  4. Build playlist tree (folders → playlists → playlist_contents)
  5. Copy each track's ANLZ (Rekordbox's own, else the LMS ANLZ cache) to
     PIONEER/USBANLZ/<bucket>/<hash>/
  6. Copy audio files to a stable USB layout
"""

from __future__ import annotations

import contextlib
import errno
import gc
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import usb_artwork, usb_cues, usb_history


def _copy_file_atomic(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` via a ``.part`` file + rename.

    ``shutil.copy2`` straight to ``dst`` creates the destination immediately
    and fills it progressively. Interrupt it — stick pulled, disk full, user
    cancels — and a TRUNCATED file is sitting at ``dst``. The caller's
    ``if not dest_path.exists()`` guard then treats it as already-copied on
    every later sync, so the damage is permanent and silent: the CDJ plays a
    track that stops early.

    Copying to a sibling ``.part`` first means an interrupted copy leaves
    nothing at ``dst``, and the next sync copies it properly.
    """
    tmp = dst.with_name(dst.name + ".part")
    try:
        shutil.copy2(str(src), str(tmp))
        os.replace(tmp, dst)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _remove_stick_file(path: Path) -> bool:
    """Delete ``path`` if present; False when Windows still holds it open.

    A handle that was never closed explicitly (an unclosed sqlite3 connection, an
    rbox object in a reference cycle) keeps the file locked until the garbage
    collector frees it, so one collection pass comes before giving up.
    """
    for attempt in range(2):
        try:
            path.unlink(missing_ok=True)
            return True
        except PermissionError as exc:
            if attempt:
                logger.error("[OneLibrary] cannot replace %s: %s", path, exc)
                return False
            gc.collect()
    return False


# Wait after a stick DB handle is closed, before its -wal file is looked at. The close
# itself is synchronous; the wait is for slow sticks and scanners. Tests set it to 0.
WAL_SETTLE_S = 0.5

_SHARING_VIOLATION = 32  # Windows error code: another handle is open


def _stick_file_in_use(path: Path) -> bool:
    """True when another program holds ``path`` open (Windows only, else False).

    Renaming a file to its own name changes nothing, but Windows refuses it while
    any handle is open - what deleting the file tells ``_remove_stick_file``, for a
    file that stays. Same collection pass first for handles of our own.
    """
    for attempt in range(2):
        try:
            os.rename(path, path)
            return False
        except OSError as exc:
            # Anything else (no such file, a file system that refuses the no-op; only
            # NTFS was tried) says nothing about other programs.
            if getattr(exc, "winerror", None) != _SHARING_VIOLATION:
                return False
            if attempt:
                logger.error("[OneLibrary] %s is in use: %s", path, exc)
                return True
            gc.collect()
    return False


def _in_use_event(name: str) -> dict[str, Any]:
    return {
        "stage": "error",
        "message": (
            f"{name} on the stick is in use by another program "
            "(Rekordbox, a file preview, a backup tool). Close it and sync again."
        ),
        "progress": -1,
    }


def _pdb_not_written_event(name: str) -> dict[str, Any]:
    return {
        "stage": "error",
        "message": (
            f"Device Library: {name} on the stick could not be written, so players that "
            "read only this format still show an older state. Close other programs that "
            "have the file open, check the free space on the stick and sync again."
        ),
        "progress": -1,
    }


#: Why a track's row on a kept stick DB stays as the last sync wrote it.
LEFT_FAILED = "failed"
LEFT_NOT_COPIED = "not_copied"
_LEFT_TEXT = {
    LEFT_FAILED: "write failed, see log",
    LEFT_NOT_COPIED: "renamed or re-tagged file not copied by a metadata sync",
}


def left_reasons(rows_left: dict[str, str]) -> str:
    """`rows_left` (track id -> LEFT_*) for a message, with counts when the reasons differ."""
    counts = Counter(rows_left.values())
    if len(counts) == 1:
        return _LEFT_TEXT[next(iter(counts))]
    return "; ".join(f"{n} {_LEFT_TEXT[reason]}" for reason, n in counts.most_common())


def _audio_format(path: Path) -> tuple[int, int, int, int]:
    """(Pioneer file type, sample rate, bit depth, file size) of an audio file.

    Sample rate and bit depth come from the file header (mutagen); 0 when it cannot
    be read. Lossy formats have no bit depth of their own and get 16, the value
    Rekordbox uses for them.
    """
    from .library_format_swap import FILE_TYPE_M4A, FILE_TYPE_MP3, file_type_for

    file_type = file_type_for(path)
    try:
        file_size = path.stat().st_size
    except OSError:
        file_size = 0
    sample_rate = bit_depth = 0
    try:
        import mutagen

        info = getattr(mutagen.File(str(path)), "info", None)
        sample_rate = int(getattr(info, "sample_rate", 0) or 0)
        bit_depth = int(getattr(info, "bits_per_sample", 0) or 0)
    except Exception as exc:  # mutagen raises its own error types per container
        logger.debug("[OneLibrary] audio header unreadable for %s: %s", path, exc)
    if not bit_depth and file_type in (FILE_TYPE_MP3, FILE_TYPE_M4A):
        bit_depth = 16
    return file_type, sample_rate, bit_depth, file_size


def _color_id(value: Any) -> int:
    """Library colour (1 Pink .. 8 Purple) as the stick's colour id; anything else 0."""
    try:
        cid = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return cid if 1 <= cid <= 8 else 0


def _needs_copy(src: Path, dst: Path) -> bool:
    """True when ``dst`` is missing or does not match ``src``'s size.

    The size check is what heals sticks already damaged by the previous
    truncate-in-place behaviour — existence alone would keep skipping them
    forever. copy2 is a byte-exact copy, so a size mismatch means truncation.
    """
    try:
        if not dst.exists():
            return True
        return dst.stat().st_size != src.stat().st_size
    except OSError:
        return True


logger = logging.getLogger(__name__)

try:
    import rbox

    RBOX_AVAILABLE = True
except Exception as e:
    rbox = None
    RBOX_AVAILABLE = False
    logger.warning(f"rbox library unavailable: {e}")


# ---------------------------------------------------------------------------
# Relocation pass — a renamed artist must MOVE audio, not re-copy it
# ---------------------------------------------------------------------------

#: Reference tables the template pre-fills; unused template rows are dropped per sync.
_REF_TABLES = ("album", "artist", "genre", "key", "label")

#: Intermediate name used by the two-step rename. Never left behind on success.
_RELOC_TMP_SUFFIX = ".lms-reloc-tmp"

#: Per-run cap on the report's `details` list, so a 10k-track stick stays cheap.
_RELOC_DETAIL_CAP = 200

#: Windows ERROR_NOT_SAME_DEVICE — the MoveFileEx twin of POSIX EXDEV.
_WIN_NOT_SAME_DEVICE = 17


def _dir_entries(path: Path) -> list[str]:
    """Real on-disk names inside `path`; empty when missing or unreadable."""
    try:
        return os.listdir(path)
    except OSError:
        return []


def _match_segment(parent: Path, wanted: str) -> tuple[str | None, list[str]]:
    """(exact name, case-insensitive matches) for `wanted` inside `parent`.

    `Path.exists()` cannot answer this: on Windows/exFAT it returns True for
    `Boys Noize` while the directory on disk is really `boys noize` — which is
    precisely the difference this pass exists to see.

    Windows stores and lists `N.W.A.` as `N.W.A`, yet opens it under both names. Such
    an entry counts as `wanted`; the names returned keep the dots the caller asked for.
    """
    names = _dir_entries(parent)
    if wanted in names:
        return wanted, []
    folded = wanted.casefold()
    variants = [n for n in names if n.casefold() == folded]
    stored = wanted.rstrip(" .")
    if variants or stored == wanted or not _exists_safe(parent / wanted):
        return None, variants
    if stored in names:
        return wanted, []
    dots = wanted[len(stored) :]
    return None, [n + dots for n in names if n.casefold() == stored.casefold()]


def _existing_ci(root: Path, target: Path) -> Path | None:
    """Real path under `root` matching `target`, tolerating case differences.

    An exact segment always wins, so on a case-sensitive volume holding both
    `boys noize/` and `Boys Noize/` this never crosses from one into the other.
    Ambiguity (several variants, no exact match) returns None instead of guessing.
    """
    try:
        parts = target.relative_to(root).parts
    except ValueError:
        return None
    cur = root
    for part in parts:
        exact, ci = _match_segment(cur, part)
        if exact is not None:
            cur = cur / exact
        elif len(ci) == 1:
            cur = cur / ci[0]
        else:
            return None
    return cur


def _two_step_rename(src: Path, dst: Path) -> None:
    """Rename `src` to `dst` through a temporary name.

    A case-only rename (`boys noize` -> `Boys Noize`) performed directly is
    either a no-op or a FileExistsError on Windows/exFAT, because both names
    address the same directory entry. Going through a third name is the only
    portable way to restyle a folder that already holds the files.
    """
    tmp = src.with_name(src.name + _RELOC_TMP_SUFFIX)
    n = 0
    while tmp.exists():
        n += 1
        tmp = src.with_name(f"{src.name}{_RELOC_TMP_SUFFIX}{n}")
    os.rename(src, tmp)
    try:
        os.rename(tmp, dst)
    except OSError:
        with contextlib.suppress(OSError):
            os.rename(tmp, src)
        raise


def _ensure_dirs_cased(root: Path, directory: Path) -> None:
    """Make `directory` exist under `root` with exactly the requested casing."""
    try:
        parts = directory.relative_to(root).parts
    except ValueError:
        return
    cur = root
    cur.mkdir(parents=True, exist_ok=True)
    for part in parts:
        exact, ci = _match_segment(cur, part)
        if exact is None:
            if len(ci) == 1:
                _two_step_rename(cur / ci[0], cur / part)
            else:
                (cur / part).mkdir(exist_ok=True)
        cur = cur / part


def _existing_ancestor(path: Path) -> Path:
    cur = path
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return cur


def _same_volume(src: Path, dst: Path) -> bool:
    """True when both paths live on one volume.

    `st_dev` carries the volume serial number on Windows too, so this is a real
    check on both platforms. Any stat failure answers False: a copy is slow, a
    half-move is unrecoverable.
    """
    try:
        return os.stat(_existing_ancestor(src)).st_dev == os.stat(_existing_ancestor(dst)).st_dev
    except OSError:
        return False


def _size_of(path: Path | None) -> int | None:
    if path is None:
        return None
    try:
        return path.stat().st_size
    except OSError:
        return None


def _exists_safe(path: Path | None) -> bool:
    """`Path.exists()` that answers False instead of raising.

    py3.11 `pathlib._IGNORED_ERRNOS` is (ENOENT, ENOTDIR, EBADF, WSAELOOP) — EACCES
    and EIO on a locked or read-only-reconnected share propagate out, and would abort
    an export whose DB has already been replaced with the bare template.
    """
    if path is None:
        return False
    try:
        return path.exists()
    except OSError:
        return False


#: Bytes hashed for the relocation identity check: the whole file up to 128 KiB,
#: above that its first and last 64 KiB. Enough to separate two different recordings
#: that happen to share a name and a byte count — audio headers and tags differ at the
#: head, the payload tail differs at the end — without reading gigabytes off a USB
#: stick to decide one move.
_FINGERPRINT_EDGE = 64 * 1024


def _content_fingerprint(path: Path | None) -> str | None:
    """A cheap identity: size, the whole file up to 128 KiB, above that both 64 KiB edges.

    Relocation moves and deletes files on removable media, and the only thing it
    otherwise knows about a candidate is its name and its byte count. Those two match
    routinely on a DJ stick full of re-exported versions of the same track, so acting
    on them alone can move — or delete — a recording the user cannot get back.
    Returns ``None`` when the file cannot be read, which callers must treat as
    "not proven identical", never as a match.
    """
    if path is None:
        return None
    try:
        size = path.stat().st_size
        digest = hashlib.sha1(str(size).encode("ascii"), usedforsecurity=False)
        with path.open("rb") as handle:
            if size <= _FINGERPRINT_EDGE * 2:
                # Read bounded rather than `read()`: `size` is a pre-open stat, so a
                # file that grew since would otherwise be pulled into memory whole.
                digest.update(handle.read(_FINGERPRINT_EDGE * 2))
            else:
                digest.update(handle.read(_FINGERPRINT_EDGE))
                handle.seek(-_FINGERPRINT_EDGE, os.SEEK_END)
                digest.update(handle.read(_FINGERPRINT_EDGE))
        return digest.hexdigest()
    except OSError:
        return None


def _same_content(left: Path | None, right: Path | None) -> bool:
    """True only when both files were readable AND fingerprint identical."""
    a = _content_fingerprint(left)
    return a is not None and a == _content_fingerprint(right)


def _copy_verify(src: Path, dst: Path) -> int:
    """Copy `src` to `dst` and prove it arrived. Returns the verified size.

    Raises before the caller is allowed to delete anything, so a failed copy can
    never cost the only surviving copy of a track.
    """
    expected = src.stat().st_size
    dst.parent.mkdir(parents=True, exist_ok=True)
    _copy_file_atomic(src, dst)
    landed = _size_of(dst)
    if landed != expected:
        raise OSError(f"relocation copy unverified: {dst} is {landed} B, expected {expected} B")
    return expected


def _free_name(dest: Path) -> Path:
    """A sibling of `dest` that nothing occupies yet."""
    n = 0
    cand = dest
    while cand.exists() or _existing_ci(dest.parent, cand) is not None:
        n += 1
        cand = dest.with_name(f"{dest.stem} ({n}){dest.suffix}")
    return cand


def _prune_empty_dirs(leaf: Path, stop: Path) -> int:
    """Remove `leaf` and its parents below `stop`, but only while truly empty."""
    removed = 0
    cur = leaf
    while cur != stop and stop in cur.parents:
        if not cur.is_dir() or _dir_entries(cur):
            break
        try:
            cur.rmdir()
        except OSError:
            break
        removed += 1
        cur = cur.parent
    return removed


def _index_contents(contents: Path) -> dict[str, list[Path]]:
    """Every file already on the stick, bucketed by case-folded filename."""
    index: dict[str, list[Path]] = {}
    for dirpath, _dirnames, filenames in os.walk(contents):
        base = Path(dirpath)
        for name in filenames:
            if name.endswith(".part") or _RELOC_TMP_SUFFIX in name:
                continue
            index.setdefault(name.casefold(), []).append(base / name)
    return index


def _index_drop(index: dict[str, list[Path]], path: Path) -> None:
    bucket = index.get(path.name.casefold())
    if bucket and path in bucket:
        bucket.remove(path)


def _index_move(index: dict[str, list[Path]], old: Path, new: Path) -> None:
    _index_drop(index, old)
    index.setdefault(new.name.casefold(), []).append(new)


def _reloc_detail(report: dict[str, Any], action: str, dest: Path, **fields: str) -> None:
    details = report["details"]
    if len(details) >= _RELOC_DETAIL_CAP:
        report["details_truncated"] = True
        return
    details.append({"action": action, "dest": str(dest), **fields})


def _pick_candidate(
    index: dict[str, list[Path]],
    dest: Path,
    expected: int,
    planned_dests: Counter[str],
    src: Path | None,
    recorded: frozenset[str],
    names: FolderNames,
) -> tuple[Path | None, Path | None]:
    """The file already on the stick that `dest` should be fed from, or None.

    Four guards stop this from stealing the wrong track: identical filename,
    identical byte size, never a path some other track in the same run is itself
    planning to occupy, and identical content fingerprint. Name and size collide
    routinely on a stick full of re-exported versions, so a stranger that matches the
    first three is skipped over — not treated as a veto on the whole relocation, which
    would strand the genuine old copy and re-copy the track.

    `planned_dests` counts destinations by `usb_history.path_key`. A candidate that folds onto this
    track's OWN destination is the case variant being merged (`boys noize/T/x` for
    `Boys Noize/T/x` on a case-sensitive volume) and stays eligible — unless a second
    track plans the same folded path, which leaves nothing safe to pick.

    `recorded` (`_recorded_files`) names one path per track of the last database write.
    When `dest` is this track's recorded path, another recorded path is another track's
    file, also when that track is not in the plan because its PC file is out of reach.

    A file a backup needs (`FolderNames.hold`) comes last: it cannot be moved.

    Returns `(chosen, rejected)`; `rejected` names a same-name, same-size file whose
    bytes differed, for the report, and is only set when nothing was chosen.
    """
    own = usb_history.path_key(str(dest))
    there = _exists_safe(dest)

    def _is_dest(p: Path) -> bool:
        # The index holds `N.W.A/T/x` for `N.W.A./T/x`: one file, not a second copy.
        return p == dest or (
            there and [n.rstrip(" .") for n in p.parts] == [n.rstrip(" .") for n in dest.parts]
        )

    def _claimed_by_another(p: Path) -> bool:
        folded = usb_history.path_key(str(p))
        if folded != own and own in recorded and folded in recorded:
            return True
        return planned_dests.get(folded, 0) > (1 if folded == own else 0)

    cands = [
        p
        for p in index.get(dest.name.casefold(), [])
        if not _is_dest(p) and not _claimed_by_another(p) and _size_of(p) == expected
    ]
    if not cands:
        return None, None
    same_title = dest.parent.name.casefold()
    cands.sort(key=lambda p: (names.is_held(p), p.parent.name.casefold() != same_title, str(p)))
    for p in cands:
        # An unreadable candidate counts as not proven, never as a match.
        if _same_content(p, src):
            return p, None
    return None, cands[0]


def _relocate_one(
    contents: Path,
    src: Path | None,
    dest: Path,
    index: dict[str, list[Path]],
    planned_dests: Counter[str],
    touched: set[Path],
    report: dict[str, Any],
    recorded: frozenset[str],
    names: FolderNames,
) -> None:
    if contents not in dest.parents:
        report["skipped"] += 1
        _reloc_detail(report, "outside_contents", dest)
        return

    expected = _size_of(src)
    if expected is None:
        report["skipped"] += 1
        return

    # `Path.__eq__` is case-insensitive on Windows, so every identity check below
    # compares strings — telling `boys noize` from `Boys Noize` is the whole job.
    actual = _existing_ci(contents, dest)
    planned_once = planned_dests.get(usb_history.path_key(str(dest)), 0) == 1
    if actual is not None and str(actual) != str(dest):
        if names.is_held(actual):
            report["skipped"] += 1
            _reloc_detail(report, "kept_for_backup", dest, source=str(actual))
            if planned_once:
                names.stays_at(dest, actual)
            return
        # Only the casing differs — the bytes already sit where they belong.
        _ensure_dirs_cased(contents, dest.parent)
        recased = _existing_ci(contents, dest)
        if recased is not None and str(recased) != str(dest):
            _two_step_rename(recased, dest)
        if not dest.exists():
            report["errors"] += 1
            _reloc_detail(report, "case_rename_failed", dest, source=str(actual))
            return
        _index_move(index, actual, dest)
        touched.add(actual.parent)
        report["relocated"] += 1
        report["bytes_moved"] += _size_of(dest) or 0
        _reloc_detail(report, "case_rename", dest, source=str(actual))
        return

    cand, rejected = _pick_candidate(index, dest, expected, planned_dests, src, recorded, names)
    if cand is None:
        report["skipped"] += 1
        if rejected is not None:
            _reloc_detail(report, "candidate_content_mismatch", dest, source=str(rejected))
        return
    if names.is_held(cand):
        report["skipped"] += 1
        _reloc_detail(report, "kept_for_backup", dest, source=str(cand))
        # The track plays from there. Not when two tracks plan this destination: the
        # copy of the second would overwrite the file.
        if actual is None and planned_once:
            names.stays_at(dest, cand)
            _index_drop(index, cand)  # one track per file
        return

    _ensure_dirs_cased(contents, dest.parent)
    if not cand.exists():
        # A directory rename just above may have carried the candidate with it.
        recased = _existing_ci(contents, cand)
        if recased is None:
            report["errors"] += 1
            _reloc_detail(report, "source_vanished", dest, source=str(cand))
            return
        cand = recased

    origin_dir = cand.parent
    occupied = _existing_ci(contents, dest)

    if occupied is not None and str(occupied) == str(cand):
        # The directory rename above already carried the candidate here.
        if str(cand) != str(dest):
            _two_step_rename(cand, dest)
        _index_move(index, cand, dest)
        touched.add(origin_dir)
        report["relocated"] += 1
        report["bytes_moved"] += _size_of(dest) or 0
        _reloc_detail(report, "case_rename", dest, source=str(cand))
        return

    if occupied is not None:
        report["collisions"] += 1
        # Deleting from the stick needs proof, not a size match: two different
        # recordings of the same track routinely share a name and a byte count, and
        # this file may be the user's only copy. Only a fingerprint match removes it;
        # anything else falls through to keeping BOTH files.
        if _size_of(occupied) == expected and _same_content(occupied, cand):
            cand.unlink()
            _index_drop(index, cand)
            touched.add(origin_dir)
            report["duplicates_removed"] += 1
            report["skipped"] += 1
            _reloc_detail(report, "collision_identical", dest, source=str(cand))
            return
        alt = _free_name(dest)
        report["bytes_copied"] += _copy_verify(cand, alt)
        cand.unlink()
        _index_move(index, cand, alt)
        touched.add(origin_dir)
        report["copied"] += 1
        _reloc_detail(report, "collision_renamed", alt, source=str(cand), occupied=str(occupied))
        return

    if _exists_safe(dest):
        # The listing does not show it (unreadable folder), but moving would replace it.
        report["skipped"] += 1
        _reloc_detail(report, "destination_not_listed", dest, source=str(cand))
        return

    if _same_volume(cand, dest.parent):
        try:
            os.replace(cand, dest)
        except OSError as exc:
            if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != _WIN_NOT_SAME_DEVICE:
                raise
        else:
            if _size_of(dest) != expected:
                report["errors"] += 1
                _reloc_detail(report, "move_unverified", dest, source=str(cand))
                return
            _index_move(index, cand, dest)
            touched.add(origin_dir)
            report["relocated"] += 1
            report["bytes_moved"] += expected
            _reloc_detail(report, "moved", dest, source=str(cand))
            return

    report["bytes_copied"] += _copy_verify(cand, dest)
    cand.unlink()
    _index_move(index, cand, dest)
    touched.add(origin_dir)
    report["copied"] += 1
    _reloc_detail(report, "copied_cross_volume", dest, source=str(cand))


class FolderNames:
    """One spelling per case-folded folder under `Contents/`, for one stick and one sync.

    FAT32 / exFAT / NTFS see `Stenoz/` and `STENOZ/` as one folder. Tracks asking
    for both spellings share one folder on disk while each DB row keeps its own
    spelling, and the relocation pass then case-renames the folder back and forth:
    after a sync several exportLibrary.db paths no longer match the case on disk.

    `settle()` fixes the spelling of every folder of a plan: the folder already on
    the stick when some track asks for exactly that spelling (no churn), else the
    first spelling asked for (an artist restyle still renames the folder).
    `apply()` rewrites a destination to the settled spellings; a folder no plan
    covered takes the on-disk spelling, else the asked one, and keeps it. Both
    writers of one sync share one instance, so their paths agree.

    `hold()` names the files a backup on the stick needs where they are
    (`usb_history.kept_audio`). Their folders keep the spelling on disk, and a track
    whose audio is such a file uses it there: `apply()` then returns that path
    (`stays_at`, set by the relocation pass).
    """

    def __init__(self, contents: Path) -> None:
        self.contents = Path(contents)
        # folded relative dir ("stenoz/intro") -> spelling of its last segment
        self._names: dict[str, str] = {}
        self._held: frozenset[str] = frozenset()
        self._held_dirs: frozenset[str] = frozenset()
        self._stays: dict[str, Path] = {}

    def hold(self, files: frozenset[str]) -> None:
        """Files that must not move: `usb_history.path_key` of the path below Contents/."""
        self._held = files
        self._held_dirs = frozenset(
            "/".join(parts[:n])
            for parts in (name.split("/") for name in files)
            for n in range(1, len(parts))
        )

    def is_held(self, path: Path) -> bool:
        if not self._held or self.contents not in path.parents:
            return False
        return usb_history.path_key(path.relative_to(self.contents).as_posix()) in self._held

    def stays_at(self, dest: Path, path: Path) -> None:
        """The track planned at `dest` uses the held file `path` instead."""
        self._stays[str(dest)] = path

    def _dirs(self, dest: Path) -> tuple[str, ...]:
        try:
            return Path(dest).relative_to(self.contents).parts[:-1]
        except ValueError:
            return ()

    @staticmethod
    def _key(dirs: tuple[str, ...], depth: int) -> str:
        return "/".join(part.casefold() for part in dirs[: depth + 1])

    @staticmethod
    def _on_disk(parent: Path, wanted: str) -> str | None:
        exact, ci = _match_segment(parent, wanted)
        if exact is not None:
            return exact
        return ci[0] if len(ci) == 1 else None

    def _parent(self, key: str) -> Path:
        cur = self.contents
        segs = key.split("/")[:-1]
        for i in range(len(segs)):
            cur = cur / self._names["/".join(segs[: i + 1])]
        return cur

    def settle(self, dests: Iterable[Path]) -> None:
        asked: dict[str, list[str]] = {}
        depth: dict[str, int] = {}
        for dest in dests:
            dirs = self._dirs(dest)
            for d, part in enumerate(dirs):
                key = self._key(dirs, d)
                spellings = asked.setdefault(key, [])
                if part not in spellings:
                    spellings.append(part)
                depth[key] = d
        # Parents first: a child's on-disk lookup needs its parent's settled name.
        for key in sorted(asked, key=depth.__getitem__):
            if key in self._names:
                continue
            spellings = asked[key]
            disk = self._on_disk(self._parent(key), spellings[0])
            held = usb_history.path_key(key) in self._held_dirs
            self._names[key] = disk if disk and (held or disk in spellings) else spellings[0]

    def apply(self, dest: Path) -> Path:
        dest = Path(dest)
        dirs = self._dirs(dest)
        if not dirs:
            return dest
        cur = self.contents
        for d, part in enumerate(dirs):
            key = self._key(dirs, d)
            name = self._names.get(key)
            if name is None:
                name = self._on_disk(cur, part) or part
                self._names[key] = name
            cur = cur / name
        settled = cur / dest.name
        return self._stays.get(str(settled), settled)


@dataclass
class _NameClaim:
    """One audio file of the library that asks for a stick path others ask for too."""

    ids: list[str]
    source: str
    order: tuple[int, int, str]
    planned: bool
    #: 3 decided for the plain name in this sync, 2 the last sync put it at exactly this
    #: path, 1 it had the plain name in another folder, 0 unknown, -1 has its own suffix.
    rank: int = 0
    token: str = ""


class TrackNames:
    """Which track keeps the plain file name when several ask for one stick path.

    `Contents/<artist>/<title>/<file>` says nothing about the track, so two versions
    with the same artist, title and file name (another master, another length) shared
    one file: the last copy won and both rows played it. One of them keeps the plain
    name, every other one gets ` (<token>)` before the extension. The token is the track
    id, or in a library without stable ids (XML) a hash of the PC path.

    `settle()` looks at the whole library, not only at this sync's playlists: a file of
    the same size at the plain path passes for already copied, so a track must not move
    in where the other one lies. The plain name stays with the track that has it, told
    by the paths of the last sync (`usb_history.load_stick_tracks`) and by comparing the
    file on the stick with the PC files. Only when nothing is there yet the lowest id of
    this sync takes it. A track that has its suffix keeps it, even alone.

    A track nobody shares a path with gets exactly the path it asked for. Both writers,
    the relocation pass and the metadata sync of one sync share one instance; what it
    decided once stays.
    """

    def __init__(
        self, contents: Path, *, library_id: str = "", stable_ids: bool = True, path_limit: int = 0
    ) -> None:
        self.contents = Path(contents)
        self.library_id = library_id
        self.stable_ids = stable_ids
        #: Longest whole path (FAT32), 0 = only the 255 characters of one name.
        self.path_limit = path_limit
        # (track id, key of the asked path) -> its path; only where paths are shared.
        self._dests: dict[tuple[str, str], Path] = {}
        # The same keys -> the asked path as it was spelled.
        self._asked: dict[tuple[str, str], Path] = {}
        self._shared: set[str] = set()
        # Every track of the last `settle()` -> the path it asked for.
        self._library: dict[str, Path] = {}

    def dest(self, track_id: Any, raw: Path) -> Path:
        """The path of this track, `raw` when it shares it with nobody."""
        return self._dests.get((str(track_id), usb_history.path_key(str(raw))), raw)

    def is_shared(self, track_id: Any) -> bool:
        """True when the file name alone does not tell this track from another one."""
        return str(track_id) in self._shared

    def files_left_out(self, everyone: Iterable[Any], synced: Iterable[Any]) -> list[str]:
        """Stick paths of library tracks outside this sync, for `relocate_audio_files`.

        `usb_history.files_left_out` knows them by track id. An XML library can come back
        with other ids, so there the path a track of the last `settle()` leads to counts too.
        """
        ids = {str(tid) for tid in synced}
        pioneer = self.contents.parent / "PIONEER"
        paths = usb_history.files_left_out(pioneer, self.library_id, everyone, ids)
        if not self.stable_ids:
            paths += [
                "/" + self.dest(tid, raw).relative_to(self.contents.parent).as_posix()
                for tid, raw in self._library.items()
                if tid not in ids
            ]
        return paths

    def settle(
        self, tracks: Iterable[tuple[Any, str, Path]], planned: Collection[str] | None = None
    ) -> None:
        """Decide for `(track id, PC file, asked path)` of every library track.

        `planned`: the ids this sync writes, None for all of them.
        """
        groups: dict[str, list[tuple[str, str, Path]]] = {}
        self._library = {}
        for tid, source, raw in tracks:
            if source and self.contents in Path(raw).parents:
                self._library[str(tid)] = Path(raw)
                key = usb_history.path_key(str(raw))
                groups.setdefault(key, []).append((str(tid), str(source), Path(raw)))
        last: dict[str, str] = {}
        if self.stable_ids and self.library_id:
            last = usb_history.load_stick_tracks(self.contents.parent / "PIONEER", self.library_id)
        on_disk = self.contents.is_dir()
        for key, members in groups.items():
            if all((tid, key) in self._dests for tid, _s, _r in members):
                continue
            raw = members[0][2]
            by_file: dict[str, list[tuple[str, str]]] = {}
            for tid, source, _raw in members:
                file_key = source if len(members) == 1 else self._file_key(source)
                by_file.setdefault(file_key, []).append((tid, source))
            alone = len(by_file) == 1
            claims = [
                self._claim(file_key, own, key, raw, planned, last, on_disk, alone)
                for file_key, own in by_file.items()
            ]
            if alone and claims[0].rank >= 0:
                continue
            owner = self._owner(claims, raw) if not alone else None
            raw_of = {tid: r for tid, _s, r in members}
            for claim in sorted(claims, key=lambda c: c.order):
                token, n = claim.token, 1
                while claim is not owner and self._taken(
                    self._suffixed(raw, token), groups, claim.ids
                ):
                    n += 1
                    token = f"{claim.token}-{n}"
                for tid in claim.ids:
                    own_raw = raw_of[tid]
                    self._asked.setdefault((tid, key), own_raw)
                    self._dests.setdefault(
                        (tid, key), own_raw if claim is owner else self._suffixed(own_raw, token)
                    )
                    self._shared.add(tid)

    def stay(self, rows: dict[str, str] | None) -> int:
        """For a sync that copies no audio: a track without a file of its own keeps the
        one it plays now, until a normal sync gives it one. Returns how many do.

        `rows`: track id -> path of its row in exportLibrary.db; a track without a row is
        new to the stick and stays out. None when that database is gone: then the paths
        of the last sync count, or the plain path where those tell nothing.
        """
        last: dict[str, str] = {}
        if rows is None and self.stable_ids and self.library_id:
            last = usb_history.load_stick_tracks(self.contents.parent / "PIONEER", self.library_id)
        now: dict[tuple[str, str], Path] = {}
        for (tid, key), raw in self._asked.items():
            if rows is not None or last:
                known = (last if rows is None else rows).get(tid, "")
                path = self.contents.parent / known.lstrip("/") if known else None
            else:
                path = raw
            if path is not None and path.name.casefold() == raw.name.casefold():
                now[(tid, key)] = path
        users = Counter(usb_history.path_key(str(p)) for p in now.values())
        kept = 0
        for who, path in now.items():
            dest = self._dests[who]
            if _exists_safe(dest) or not self._in_contents(path):
                continue
            # Its own file under an older artist or title: the relocation pass moves it.
            moves = path.name.casefold() == dest.name.casefold()
            if moves and users[usb_history.path_key(str(path))] == 1:
                continue
            self._dests[who] = path
            kept += 1
        return kept

    def _in_contents(self, path: Path) -> bool:
        """An existing file below `Contents/`; the path comes from a removable drive."""
        try:
            return (
                ".." not in path.parts
                and path.resolve().is_relative_to(self.contents.resolve())
                and path.is_file()
            )
        except (OSError, ValueError, RuntimeError) as exc:  # unreadable, NUL, symlink loop
            logger.warning("[OneLibrary] path on the stick not usable: %r (%s)", str(path), exc)
            return False

    @staticmethod
    def _file_key(source: str) -> str:
        """One key per PC file: two library entries of it share one file on the stick."""
        try:
            return os.path.normcase(str(Path(source).resolve(strict=False)))
        except (OSError, ValueError):
            return os.path.normcase(source)

    def _taken(self, dest: Path, groups: dict[str, Any], ids: list[str]) -> bool:
        key = usb_history.path_key(str(dest))
        return key in groups or any(
            tid not in ids and usb_history.path_key(str(other)) == key
            for (tid, _k), other in self._dests.items()
        )

    def _claim(
        self,
        file_key: str,
        own: list[tuple[str, str]],
        key: str,
        raw: Path,
        planned: Collection[str] | None,
        last: dict[str, str],
        on_disk: bool,
        alone: bool,
    ) -> _NameClaim:
        orders = sorted((0, int(t), t) if t.isdecimal() else (1, 0, t) for t, _s in own)
        ids = [t for _n, _i, t in orders]
        if self.stable_ids:
            tokens = ids
            order = orders[0]
        else:
            path = self._file_key(own[0][1]).replace("\\", "/")
            tokens = [hashlib.sha1(path.encode(), usedforsecurity=False).hexdigest()[:8]]
            order = (1, 0, file_key)
        claim = _NameClaim(
            ids=ids,
            source=own[0][1],
            order=order,
            planned=planned is None or any(t in planned for t in ids),
            token=tokens[0],
        )
        plain = usb_history.path_key(raw.name)
        full = usb_history.path_key("/" + raw.relative_to(self.contents.parent).as_posix())
        known = False
        for tid in ids:
            fixed = self._dests.get((tid, key))
            before = str(fixed) if fixed is not None else last.get(tid, "")
            if not before:
                continue
            before = usb_history.path_key(before)
            if before.rsplit("/", 1)[-1] == plain:
                exact = 3 if fixed is not None else 2 if before == full else 1
                claim.rank = max(claim.rank, exact)
                known = True
                continue
            for token in tokens:
                name = usb_history.path_key(self._suffixed(raw, token).name)
                if before.rsplit("/", 1)[-1] == name and claim.rank <= 0:
                    claim.rank, claim.token, known = -1, token, True
        # No path remembered (XML library, rekordbox.xml only): ask the stick itself.
        if not known and on_disk and (claim.planned or not alone):
            for token in tokens:
                if _exists_safe(self._suffixed(raw, token)):
                    claim.rank, claim.token = -1, token
                    break
        return claim

    def _owner(self, claims: list[_NameClaim], raw: Path) -> _NameClaim | None:
        """Who keeps the plain name; None when a file of unknown origin lies there."""
        waiting = sorted(
            (c for c in claims if c.rank >= 0),
            key=lambda c: (-c.rank, not c.planned, not _exists_safe(Path(c.source)), c.order),
        )
        if not waiting:
            return None
        there = _existing_ci(self.contents, raw)
        if waiting[0].rank == 3 or there is None:
            return waiting[0]
        content = _content_fingerprint(there)
        for claim in waiting:
            if content is not None and _content_fingerprint(Path(claim.source)) == content:
                return claim
        # Edited on the PC since: whoever had the name, or the only one without a suffix.
        had_it = [c for c in waiting if c.rank > 0] or waiting
        return had_it[0] if len(had_it) == 1 else None

    def _suffixed(self, raw: Path, token: str) -> Path:
        """`raw` with ` (<token>)` before the extension; a long name is cut, not the token."""
        tail = f" ({token}){raw.suffix}"
        room = 255 - len(tail.encode("utf-16-le")) // 2
        if self.path_limit:
            room = min(room, self.path_limit - len(str(raw.parent)) - 1 - len(tail))
        stem = raw.stem
        while stem and len(stem.encode("utf-16-le")) // 2 > room:
            stem = stem[:-1]
        if not stem:
            digest = hashlib.sha1(raw.name.encode(), usedforsecurity=False).hexdigest()[:8]
            return self.contents / f"track_{digest}{tail}"
        return raw.with_name(stem + tail)


def _recorded_files(root: Path) -> frozenset[str]:
    """`path_key`s of the files the last OneLibrary write recorded, one per track."""
    path = root / "PIONEER" / usb_history.STICK_TRACKS_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return frozenset()
    except (OSError, ValueError) as exc:
        logger.warning("[USB-relocate] %s not readable: %s", path.name, exc)
        return frozenset()
    tracks = data.get("tracks") if isinstance(data, dict) else None
    if not isinstance(tracks, dict):
        return frozenset()
    return frozenset(usb_history.path_key(str(root / str(p).lstrip("/"))) for p in tracks.values())


def relocate_audio_files(
    usb_root: str | Path,
    planned: Iterable[tuple[Path | None, Path]],
    *,
    contents_dir: str | Path | None = None,
    names: FolderNames | None = None,
    left_out: Iterable[str] = (),
) -> dict[str, Any]:
    """Move audio already on the stick to its new destination instead of re-copying it.

    An artist merge (`boys noize` + `Boys Noize` -> one artist) changes nothing
    about a track except the path it belongs at, so the copy phase would rewrite
    gigabytes that are already there. This pass runs first and settles a pure
    path change with a rename.

    `planned` is one `(local source, wanted USB destination)` pair per track; an
    entry whose source is missing locally is left to the copy phase (its destination
    still counts as taken: a file already there is not moved away). Nothing
    outside `contents_dir` is ever touched, and a file only becomes a candidate
    when it carries the destination's filename AND the source's exact byte size
    AND is not itself another track's planned destination.

    `names` is the sync's `FolderNames`. A file it holds for a backup is neither moved
    nor deleted; the track gets that path instead, so ask `names.apply()` again after
    this pass.

    `left_out`: stick paths of tracks that are not in this plan but still count on their
    file (`TrackNames.files_left_out`). Such a file is neither moved nor deleted.

    Report keys: `relocated`, `copied` (copy-and-verify fallback), `skipped`,
    `collisions`, `errors`, `bytes_moved`, `bytes_copied`, `duplicates_removed`,
    `pruned_dirs`, `details` (capped) and `details_truncated`.
    """
    report: dict[str, Any] = {
        "relocated": 0,
        "copied": 0,
        "skipped": 0,
        "collisions": 0,
        "errors": 0,
        "bytes_moved": 0,
        "bytes_copied": 0,
        "duplicates_removed": 0,
        "pruned_dirs": 0,
        "details": [],
        "details_truncated": False,
    }
    root = Path(usb_root)
    contents = Path(contents_dir) if contents_dir is not None else root / "Contents"
    entries = [(Path(s) if s is not None else None, Path(d)) for s, d in planned]
    if not entries or not contents.is_dir():
        report["skipped"] = len(entries)
        return report

    index = _index_contents(contents)
    if not index:
        report["skipped"] = len(entries)
        return report

    if names is None:
        names = FolderNames(contents)
    planned_dests = Counter(usb_history.path_key(str(d)) for _, d in entries)
    recorded = _recorded_files(root)
    # A path this plan writes to itself is guarded by `planned_dests`.
    others = {usb_history.path_key(str(root / p.lstrip("/"))) for p in left_out}
    if others := others - planned_dests.keys():
        index = {
            name: [p for p in paths if usb_history.path_key(str(p)) not in others]
            for name, paths in index.items()
        }
    touched: set[Path] = set()
    for src, dest in entries:
        try:
            _relocate_one(
                contents, src, dest, index, planned_dests, touched, report, recorded, names
            )
        except OSError as exc:
            report["errors"] += 1
            _reloc_detail(report, "error", dest, error=str(exc))
            logger.warning("[USB-relocate] %s failed: %s", dest, exc)

    for leaf in sorted(touched, key=lambda p: len(p.parts), reverse=True):
        report["pruned_dirs"] += _prune_empty_dirs(leaf, contents)

    logger.info(
        "[USB-relocate] relocated=%d copied=%d skipped=%d collisions=%d errors=%d "
        "moved=%dB copied=%dB pruned=%d dupes=%d",
        report["relocated"],
        report["copied"],
        report["skipped"],
        report["collisions"],
        report["errors"],
        report["bytes_moved"],
        report["bytes_copied"],
        report["pruned_dirs"],
        report["duplicates_removed"],
    )
    return report


class OneLibraryUsbWriter:
    """
    Writes the modern Library One DB (exportLibrary.db) plus ANLZ sidecars
    and audio files to a USB stick CDJ-3000 understands.
    """

    def __init__(
        self,
        usb_root: str,
        dest_resolver: Callable[[str, str, str], Path] | None = None,
        folder_names: FolderNames | None = None,
        library_id: str = "",
        track_names: TrackNames | None = None,
    ):
        """
        dest_resolver(artist, album, filename) -> absolute Path on the USB.
        When provided, OneLibrary uses the SAME destination logic as the
        legacy XML writer so files are not copied twice into different
        directory trees. Falls back to an internal `_dest_audio_path` when
        no resolver is passed (older callers, tests).

        folder_names: the case-insensitive folder spellings shared with the
        legacy writer of the same sync (the resolver then returns raw paths).
        Without one, each `sync()` keeps its own.

        library_id: the library the track ids belong to (`usb_metadata_sync.
        library_key`). With it the stick remembers each track's path, so a renamed
        track keeps its row and its plays (`usb_history.save_stick_tracks`).

        track_names: who keeps the plain name among tracks with the same path, shared
        with the legacy writer like `folder_names`.
        """
        if len(usb_root) == 2 and usb_root[1] == ":":
            usb_root = usb_root + "\\"
        self.usb_root = Path(usb_root)
        self.pioneer = self.usb_root / "PIONEER"
        self.rb_dir = self.pioneer / "rekordbox"
        self.anlz_root = self.pioneer / "USBANLZ"
        self.artwork_dir = self.pioneer / "Artwork"
        # Pioneer-canonical: audio at <USB>/Contents/, NOT under PIONEER/.
        # Verified against a real Rekordbox-exported stick. The actual final
        # path is determined by `dest_resolver` when one is supplied — the
        # legacy XML writer passes its own resolver so both writers land in
        # the same directory tree (no duplication).
        self.music_dir = self.usb_root / "Contents"
        self.db_path = self.rb_dir / "exportLibrary.db"
        self._dest_resolver = dest_resolver
        self._library_id = library_id
        self._shared_names = folder_names
        self._names = folder_names or FolderNames(self.music_dir)
        self._shared_track_names = track_names
        self._track_names = track_names or TrackNames(self.music_dir, library_id=library_id)
        # Metadata sync: source track id -> {suffix: {tag key: bytes}} the stick keeps
        # from its previous ANLZ files (categories not synced, see usb_metadata_sync).
        self.anlz_keep: dict[str, dict[str, dict[Any, bytes]]] = {}
        # Why rbox could not open exportLibrary.db just before this sync ("" = not known).
        self.stick_not_opened = ""
        # Same shape: cue lists the stick keeps because the library's could not be loaded.
        self._stick_cues: dict[str, usb_cues.FileTags] = {}
        # True once `sync()` knows whose library the stick holds and has copied a foreign
        # one. Until then nothing may replace it or move its audio (UsbSyncEngine asks).
        self.library_safe = False
        # Raises when the drive holds another stick by now (`UsbSyncEngine.check_stick`).
        # Asked before each track and before what the steps after them write or delete.
        self.check_stick: Callable[[], None] = lambda: None

    def ensure_structure(self):
        for d in (self.rb_dir, self.anlz_root, self.artwork_dir, self.music_dir):
            d.mkdir(parents=True, exist_ok=True)

        # Legacy export.pdb / exportExt.pdb policy:
        # * Stub disabled (default): DELETE any stale PDB left over from a
        #   previous Rekordbox-native sync. Without this Rekordbox shows an
        #   empty "Device Library" branch alongside our healthy "OneLibrary"
        #   branch — looks broken even though OneLibrary is fine.
        # * Stub enabled (`legacy_pdb_stub=true`): write the header-only
        #   stub so older CDJ firmware sees a valid (if empty) PDB. Real
        #   row encoders aren't implemented — see app/usb_pdb.py.
        try:
            from .services import SettingsManager

            stub_enabled = SettingsManager.load().get("legacy_pdb_stub", False)
        except Exception:
            stub_enabled = False

        # PDB stub policy — preserved here for the case where the row-encoder
        # path can't run yet (e.g. write_export_pdb hasn't been wired up by
        # the sync loop). The full PDB write happens later in `sync()` after
        # the OneLibrary DB has been populated, because we need the track
        # IDs the writer assigned in order to FK them from the PDB rows.
        # On `ensure_structure`, do nothing destructive — `sync()` overwrites
        # the PDBs with real data, or the stub policy below kicks in for
        # the `_legacy_pdb_stub` setting.
        self._stub_only = stub_enabled

    # Path to the bundled template DB (built by app.templates.build_template
    # from any Rekordbox-exported stick). The template ships with N
    # placeholder content rows that we mutate via update_content, working
    # around rbox 0.1.7's broken create_content path.
    TEMPLATE_DB = Path(__file__).parent / "templates" / "exportLibrary_template.db"

    def sync(
        self,
        source,
        audio_copy: bool = True,
        copy_anlz: bool = True,
        playlist_filter: list[str] | None = None,
        write_pdb: bool = True,
        copy_new_audio: bool = True,
    ) -> Generator[dict, None, None]:
        """Main entry: yields progress events.

        `copy_new_audio=False` (metadata sync): no audio file is copied; a track
        whose file is not on the stick yet is left out of both databases.

        TEMPLATE-BASED APPROACH (rbox 0.1.7 workaround):

        rbox 0.1.7's `OneLibrary.create()` returns a DB whose schema fails
        Diesel FK validation on every subsequent insert (verified
        empirically). Even on a real Rekordbox-created DB,
        `create_content(path)` raises "Unexpected null for non-null column".
        There is no Python-level constructor for `NewContent` so
        `insert_content` is unreachable too.

        Workaround: ship a clean template DB derived from a real Rekordbox
        export (see app/templates/build_template.py). The template contains
        N placeholder content rows. We copy it onto the USB, then mutate
        each row via `update_content` to populate user data — that path
        works fine. `create_image`, `create_artist`, `create_album` etc.
        also work, so reference tables get populated normally.

        The template has 16 slots (F: drive). A sync with more tracks first
        adds slots (`_grow_slots`). Only when that fails are the extra
        tracks skipped, with a warning; rekordbox.xml (always written)
        still covers the full library.

        `playlist_filter` (optional list of playlist IDs from the source):
        when set, only tracks reachable through these playlists are written,
        and the playlist tree on USB is restricted to those playlists +
        their folder ancestors. None / empty list = full library.
        """
        if not RBOX_AVAILABLE:
            yield {
                "stage": "error",
                "message": "rbox library missing — cannot write OneLibrary",
                "progress": -1,
            }
            return

        if not self.TEMPLATE_DB.exists():
            logger.warning(
                "[OneLibrary] No template DB at %s — Rekordbox auto-detect "
                "will be unavailable. Build one with: python -m "
                "app.templates.build_template <path_to_rekordbox_stick>",
                self.TEMPLATE_DB,
            )
            yield {
                "stage": "warning",
                "message": (
                    "OneLibrary template missing — Rekordbox won't auto-detect this stick. "
                    "Run `python -m app.templates.build_template <Rekordbox-exported-stick>` "
                    "once to build the template, then re-sync. Legacy XML still works for manual import."
                ),
                "progress": 100,
            }
            return

        yield {"stage": "preparing", "message": "Creating USB structure", "progress": 1}
        self.ensure_structure()
        if self._shared_names is None:
            self._names = FolderNames(self.music_dir)
        if self._shared_track_names is None:
            self._track_names = TrackNames(
                self.music_dir,
                library_id=self._library_id,
                stable_ids=getattr(source, "mode", "") != "xml",
            )

        library = all_tracks = list(source.iter_tracks())

        # Restrict to the playlists the user checked in the UI. Without this
        # the OneLibrary placeholder slots get overwritten with the first N
        # tracks of the entire library — playlist selection in the UI was a
        # no-op for everything except SetSticks.
        if playlist_filter:
            target_ids: set[str] = set()
            for pid in playlist_filter:
                try:
                    target_ids.update(str(tid) for tid in source.get_playlist_track_ids(pid))
                except Exception as exc:
                    logger.warning(
                        "[OneLibrary] couldn't resolve playlist %s: %s",
                        pid,
                        exc,
                    )
            before = len(all_tracks)
            all_tracks = [t for t in all_tracks if str(t.get("id")) in target_ids]
            logger.info(
                "[OneLibrary] Playlist filter: %d/%d tracks kept (%d playlists)",
                len(all_tracks),
                before,
                len(playlist_filter),
            )

        # Two tracks of the library with one path on the stick: each gets its own file.
        if audio_copy:
            self._track_names.settle(
                (
                    (t.get("id"), t["path"], self._asked_dest(t, Path(t["path"])))
                    for t in library
                    if t.get("path")
                ),
                planned={str(t.get("id")) for t in all_tracks},
            )

        # Another program with the database open would keep reading the old pages,
        # and SQLite could not move the -wal into the file at the end.
        if _stick_file_in_use(self.db_path):
            yield _in_use_event(self.db_path.name)
            return

        # A library Rekordbox wrote is replaced as a whole below: copy it first, before
        # anything on the stick changes (`read_stick_history` may already write to it).
        template_rows: list = self._template_rows() if self.db_path.is_file() else []
        backup = ""
        if template_rows:
            # Up to 30 s for a damaged file: rbox waits that long before it gives up.
            yield {
                "stage": "preparing",
                "message": "Reading the library on the stick…",
                "progress": 2,
            }
        try:
            origin = usb_history.foreign_library(
                self.pioneer,
                {int(row.master_content_id or 0) for row in template_rows},
                self.stick_not_opened,
            )
            if origin.foreign:
                yield {
                    "stage": "preparing",
                    "message": "Backing up the Rekordbox library on the stick…",
                    "progress": 2,
                }
                backup = usb_history.back_up(self.pioneer)
        except OSError as exc:
            logger.error("[OneLibrary] stick library not backed up, sync stopped: %s", exc)
            yield {
                "stage": "error",
                "message": (
                    "The Rekordbox library on this stick could not be backed up "
                    f"({exc.strerror or exc}). Nothing was synced."
                ),
                "progress": -1,
            }
            return
        self.library_safe = True
        if backup:
            held = f"This stick held a Rekordbox library. A copy is in PIONEER/{backup}"
            logger.warning("[OneLibrary] %s", held)
            yield {"stage": "warning", "message": held, "progress": 2}
        self._names.hold(usb_history.kept_audio(self.usb_root))

        # Stage 0 — play history a player recorded on this stick (app/usb_history).
        # rbox cannot write history rows, so they survive only on the stick's own
        # DB: when some of it belongs to a track that stays, the sync builds on
        # that file instead of the template.
        history: usb_history.StickHistory | None = None
        plan: usb_history.SlotPlan | None = None
        history_counts: dict[str, int] | None = None
        not_kept = ""
        # Read before anything on the stick changes; used on a template rebuild, and for the
        # cues of tracks whose library cues cannot be loaded.
        known_paths = (
            usb_history.load_stick_tracks(self.pioneer, self._library_id)
            if self._library_id
            else {}
        )
        try:
            if origin.unreadable:  # no second read: it would wait 30 s again
                raise usb_history.StickDbUnreadable(origin.unreadable)
            history = usb_history.read_stick_history(self.db_path)
        except usb_history.StickDbUnreadable as exc:
            logger.warning("[OneLibrary] stick DB unreadable, template rebuild: %s", exc)
            not_kept = (
                "exportLibrary.db on the stick could not be read: a play history in it was not kept"
            )
        if history is not None:
            plan, history_counts, not_kept = self._history_plan(
                history, all_tracks, audio_copy, source, template_rows
            )
        # Before the template replaces the database that says whose cover is whose.
        kept_covers = (
            self._kept_covers(all_tracks, known_paths)
            if audio_copy and plan is None and not origin.unreadable
            else {}
        )
        if not_kept:
            # The backup holds the file already: no second copy of it.
            aside = (
                f"{backup}/rekordbox/{self.db_path.name}"
                if backup
                else usb_history.set_aside(self.db_path, self.pioneer)
            )
            if aside:
                not_kept += f". The old file stays on the stick as PIONEER/{aside}"
            # Logged too: `/api/usb/sync` returns only the last event of the sync.
            logger.warning("[OneLibrary] %s", not_kept)
            yield {"stage": "warning", "message": not_kept, "progress": 2}

        if plan is None:
            # Stage 1 — copy template to USB (DB + WAL + SHM together)
            for ext in ("", "-shm", "-wal"):
                src = Path(str(self.TEMPLATE_DB) + ext)
                dst = Path(str(self.db_path) + ext)
                if not _remove_stick_file(dst):
                    yield _in_use_event(dst.name)
                    return
                if src.exists():
                    shutil.copy2(str(src), str(dst))
            logger.info(
                "[OneLibrary] Copied template to %s (%d B)",
                self.db_path,
                self.db_path.stat().st_size,
            )
        else:
            assert history is not None
            logger.info(
                "[OneLibrary] Keeping the stick DB for its %d recorded play(s) in %d list(s)",
                len(history.entries),
                history.lists,
            )
            yield {
                "stage": "preparing",
                "message": (
                    f"Keeping the play history recorded on the stick "
                    f"({len(history.entries)} plays in {history.lists} lists)"
                ),
                "progress": 2,
            }

        try:
            db = rbox.OneLibrary(str(self.db_path))
        except Exception as e:
            logger.error("[OneLibrary] Failed to open templated DB: %s", e, exc_info=True)
            yield {"stage": "error", "message": f"Cannot open template DB: {e}", "progress": -1}
            return

        # Set our device-unique my_tag_master_dbid so different sticks have
        # distinct Property records (CDJ behaviour expectation).
        try:
            mytag_dbid = (
                int(hashlib.sha1(str(self.usb_root).encode()).hexdigest()[:8], 16) & 0x7FFFFFFF
            )
            prop = next(iter(db.get_properties()))
            prop.my_tag_master_dbid = mytag_dbid
            try:
                db.update_property(prop)
            except Exception as exc:
                logger.debug("[OneLibrary] update_property skipped: %s", exc)
        except Exception as exc:
            logger.debug("[OneLibrary] property dbid update skipped: %s", exc)

        yield {"stage": "preparing", "message": "Reading placeholder slots…", "progress": 5}

        # Sorted by id — gives deterministic slot allocation
        placeholders = sorted(db.get_contents(), key=lambda c: c.id)
        slot_count = len(placeholders)
        logger.info(
            "[OneLibrary] %s provides %d content slots",
            "Template" if plan is None else "Stick DB",
            slot_count,
        )

        # Reference-table caches (these CAN be created fresh — only
        # create_content is broken, the others work).
        artist_cache: dict[str, str] = {}
        album_cache: dict[str, str] = {}
        genre_cache: dict[str, str] = {}
        key_cache: dict[str, str] = {}
        label_cache: dict[str, str] = {}

        # Pre-warm caches with what's already in the template, and remember those
        # rows: whichever no track ends up using is dropped after Stage 3.
        template_refs: dict[str, set[int]] = {t: set() for t in _REF_TABLES}
        used_refs: dict[str, set[int]] = {t: set() for t in _REF_TABLES}
        try:
            for a in db.get_artists():
                artist_cache.setdefault((a.name or ""), str(a.id))
                template_refs["artist"].add(int(a.id))
            for a in db.get_albums():
                album_cache.setdefault((a.name or ""), str(a.id))
                template_refs["album"].add(int(a.id))
            for g in db.get_genres():
                genre_cache.setdefault((g.name or ""), str(g.id))
                template_refs["genre"].add(int(g.id))
            for k in db.get_keys():
                key_cache.setdefault((k.name or ""), str(k.id))
                template_refs["key"].add(int(k.id))
            for lab in db.get_labels():
                label_cache.setdefault((lab.name or ""), str(lab.id))
                template_refs["label"].add(int(lab.id))
        except Exception as exc:
            logger.debug("[OneLibrary] cache pre-warm skipped: %s", exc)
        blank_refs = self._blank_refs(db, template_refs) if plan is not None else {}

        content_id_map: dict[str, str] = {}

        # Rows of tracks that left the stick (kept stick DB only): deleted in Stage 3.
        stale_rows: list = []
        if plan is None:
            placeholders = self._grow_slots(db, placeholders, len(all_tracks))
        else:
            placeholders, stale_rows = self._kept_slots(db, placeholders, plan, template_rows)
        slot_count = len(placeholders)

        total = len(all_tracks)
        used_slots = 0
        skipped_overflow = 0
        # Which artwork image ids the new database points at, and from which
        # source image each was made (rewrite on change, prune the rest).

        art_manifest = usb_artwork.load_manifest(self.pioneer)
        art_live: set[int] = set()
        # Which slot indices really carry a track. A failed slot leaves a gap, and
        # `placeholders[used_slots:]` would then delete a populated row instead.
        populated: set[int] = set()

        # Stage 1b — relocation. An artist rename (merge) changes only where a
        # track belongs, so move what is already on the stick before the copy
        # phase decides it is missing and rewrites gigabytes.
        # Track index -> file on the stick, for a PC file out of reach: the one of the last
        # sync (template only), else the one of an earlier sync.
        offline: dict[int, Path] = {}
        if audio_copy:
            earlier_paths = (
                usb_history.load_earlier_tracks(self.pioneer, self._library_id)
                if self._library_id
                else {}
            )
            before: dict[int, Path] = {}  # like `offline`, only from `earlier_paths`
            kept_rows: dict[int, Path] = {}  # files of the rows a kept stick DB goes on with
            raw: list[tuple[Path, Path]] = []
            online: list[int] = []  # track index per `raw` entry
            for i, t in enumerate(all_tracks[:slot_count]):
                p = Path(t["path"]) if t.get("path") else None
                if p is None:
                    continue
                if _exists_safe(p):
                    raw.append((p, self._raw_dest(t, p)))
                    online.append(i)
                    continue
                slot = placeholders[i]
                if plan is not None and slot is not None and self._row_file_on_stick(slot, plan):
                    kept_rows[i] = self._on_stick(slot.path)
                    continue
                tid = str(t.get("id"))
                if plan is None and tid in known_paths:
                    known = self._known_stick_file(known_paths[tid], t, p, source)
                    if known is not None:
                        offline[i] = known
                elif tid in earlier_paths:
                    known = self._known_stick_file(earlier_paths[tid], t, p, source)
                    if known is not None:
                        before[i] = known
            offline.update(before)  # behind the last sync's: the first one keeps a file
            # One spelling per case-folded folder before anything moves or copies. A
            # folder that holds an offline track's file keeps the one it has.
            self._names.settle([*(d for _, d in raw), *offline.values()])
            planned: list[tuple[Path | None, Path]] = [(p, self._names.apply(d)) for p, d in raw]
            offline = self._own_files(
                offline,
                {**dict(zip(online, (d for _, d in planned), strict=True)), **kept_rows},
                [known_paths.get(str(t.get("id")), "") for t in all_tracks],
            )
            planned += [(None, d) for d in offline.values()]
            reloc = relocate_audio_files(
                self.usb_root,
                planned,
                contents_dir=self.music_dir,
                names=self._names,
                left_out=self._track_names.files_left_out(
                    (t.get("id") for t in library), (t.get("id") for t in all_tracks)
                ),
            )
            if any(reloc[k] for k in ("relocated", "copied", "collisions", "errors")):
                yield {
                    "stage": "relocate",
                    "message": (
                        f"Moved {reloc['relocated']} file(s) in place "
                        f"({reloc['copied']} copied, {reloc['collisions']} collision(s), "
                        f"{reloc['errors']} error(s))"
                    ),
                    "progress": 5,
                    "report": reloc,
                }

        # Stage 2 — populate slots via update_content (the working path)
        not_on_stick = 0
        no_pc_file = 0
        # Tracks not written: index -> LEFT_*. On a kept stick DB their rows stay
        # (`_keep_left_rows`); on a fresh one the slot goes in Stage 3.
        left: dict[int, str] = {}
        if copy_anlz:
            self._stick_cues = self._cues_of_failed_loads(
                all_tracks,
                placeholders,
                plan,
                known_paths,
                stable_ids=getattr(source, "mode", "") != "xml",
            )
        for i, t in enumerate(all_tracks):
            # Outside the `try` below, which takes any error for a failed track. After a
            # pull the open database can fail for each track, and no event is sent then.
            self.check_stick()
            # None: a kept stick DB could not add the new row this track needed.
            if i >= slot_count or placeholders[i] is None:
                skipped_overflow += 1
                continue
            if not copy_new_audio and audio_copy and t.get("path"):
                src = Path(t["path"])
                if _exists_safe(src) and not _exists_safe(self._planned_dest(t, src)):
                    not_on_stick += 1
                    left[i] = LEFT_NOT_COPIED
                    continue
            try:
                slot = placeholders[i]

                # Resolve refs
                artist_id = self._get_or_create_artist(db, artist_cache, t.get("artist") or "")
                album_id = self._get_or_create_album(
                    db, album_cache, t.get("album") or "", artist_id
                )
                if album_id is not None and int(album_id) not in used_refs["album"]:
                    self._set_album_artist(db, int(album_id), artist_id)
                genre_id = self._get_or_create_genre(db, genre_cache, t.get("genre") or "")
                key_id = self._get_or_create_key(db, key_cache, t.get("key") or "")
                label_id = self._get_or_create_label(db, label_cache, t.get("label") or "")
                for table, ref in (
                    ("artist", artist_id),
                    ("album", album_id),
                    ("genre", genre_id),
                    ("key", key_id),
                    ("label", label_id),
                ):
                    if ref is not None:
                        used_refs[table].add(int(ref))
                    elif table in blank_refs:
                        setattr(slot, f"{table}_id", blank_refs[table])

                # Audio file copy → USB (Pioneer-canonical /Contents/<Artist>/<Title>/)
                src_path = Path(t["path"]) if t.get("path") else None
                if audio_copy and src_path is not None and _exists_safe(src_path):
                    dest_path = self._planned_dest(t, src_path)
                    if copy_new_audio and _needs_copy(src_path, dest_path):
                        dest_path.parent.mkdir(parents=True, exist_ok=True)
                        _copy_file_atomic(src_path, dest_path)
                    usb_rel_path = self._usb_rel(dest_path)
                    audio_on_stick: Path | None = dest_path
                elif audio_copy and plan is not None and self._row_file_on_stick(slot, plan):
                    # PC file out of reach (music drive off): the track keeps the file,
                    # and below the cover, the last sync copied.
                    usb_rel_path = slot.path
                    audio_on_stick = self._on_stick(slot.path)
                    no_pc_file += 1
                elif i in offline and _exists_safe(offline[i]):
                    # The same without a row of its own, from the paths the stick remembers.
                    audio_on_stick = offline[i]
                    usb_rel_path = self._usb_rel(audio_on_stick)
                    no_pc_file += 1
                else:
                    usb_rel_path = ""
                    audio_on_stick = None

                # Mutate the placeholder slot with user track data
                slot.title = t.get("title") or ""
                slot.title_for_search = (t.get("title") or "").lower()
                slot.subtitle = ""
                slot.path = usb_rel_path
                # Offline: the library may name another format by now (x.aiff for x.mp3).
                named = audio_on_stick if i in offline and audio_on_stick else src_path
                slot.file_name = named.name if named else ""
                slot.dj_comment = t.get("comment") or ""
                # round, not int: 127.96 * 100 is 12795.999..., which int() cuts to 127.95.
                slot.bpmx100 = round((t.get("bpm") or 0) * 100)
                slot.length = int((t.get("duration_ms") or 0) / 1000)
                # Stars 0..5 as-is: x51 (255 for five stars) shows no stars on
                # CDJ-3000X / XDJ-AZ (rbxport, observed on hardware).
                slot.rating = max(0, min(5, int(t.get("rating") or 0)))
                # Template slots 2, 3, 9, 10 carry colour 6: without this every
                # stick showed that colour on those tracks and lost the real ones.
                slot.color_id = _color_id(t.get("color_id"))
                slot.release_year = int(t.get("release_year") or 0)
                slot.bitrate = int(t.get("bitrate") or 0)
                slot.isrc = ""
                # Without these the slot keeps the template's values (an M4A of
                # 8.8 MB at 48 kHz) for every track, in exportLibrary.db and export.pdb.
                fmt_path = audio_on_stick or src_path
                if fmt_path is not None:
                    file_type, sample_rate, bit_depth, file_size = _audio_format(fmt_path)
                    slot.file_type = file_type
                    if sample_rate:
                        slot.sampling_rate = sample_rate
                    if bit_depth:
                        slot.bit_depth = bit_depth
                    if file_size:
                        slot.file_size = file_size
                if artist_id is not None:
                    slot.artist_id = int(artist_id)
                if album_id is not None:
                    slot.album_id = int(album_id)
                if genre_id is not None:
                    slot.genre_id = int(genre_id)
                if key_id is not None:
                    slot.key_id = int(key_id)
                if label_id is not None:
                    slot.label_id = int(label_id)

                # Artwork — the library's cover (else embedded, else sidecar),
                # small+medium JPEGs to PIONEER/Artwork/<bucket>/, point the
                # existing image row (image_id is preserved from the placeholder
                # slot) at the small variant. Done BEFORE update_content so the
                # FK stays valid in case the user-data overlay shifts image_id.
                art_id: int | None = None
                art_src = src_path if _exists_safe(src_path) else None
                if art_src is None and (plan is None or i in offline):
                    # A template slot's image id may have shown another track's cover
                    # last time: made anew, from the library or the file on the stick.
                    art_src = audio_on_stick
                if art_src is not None:
                    try:
                        art_id = self._write_track_artwork(
                            db,
                            slot,
                            art_src,
                            art_manifest,
                            t.get("artwork"),
                            kept_covers.get(usb_history.path_key(usb_rel_path))
                            if i in offline
                            else None,
                        )
                    except Exception as exc:
                        logger.debug(
                            "[OneLibrary] artwork skipped for slot %s: %s", slot.id, str(exc)
                        )
                elif audio_on_stick is not None and slot.image_id:
                    art_id = int(slot.image_id)

                # ANLZ sidecars (DAT/EXT/2EX) — beatgrid + cues + waveforms.
                # Done before update_content so the analysis_data_file_path
                # field can land in the same write.
                if copy_anlz:
                    try:
                        anlz_rel = self._generate_or_copy_anlz_for(
                            t, str(slot.id), source, usb_rel_path
                        )
                        if anlz_rel:
                            slot.analysis_data_file_path = anlz_rel
                    except Exception as exc:
                        logger.debug("[OneLibrary] ANLZ skipped for slot %s: %s", slot.id, exc)

                db.update_content(slot)
                content_id_map[t["id"]] = str(slot.id)
                populated.add(i)
                used_slots += 1
                if art_id is not None:
                    art_live.add(art_id)

                if i % 5 == 0 or i == slot_count - 1:
                    yield {
                        "stage": "tracks",
                        "message": f"Slot {i + 1}/{slot_count}: {(t.get('title') or '?')[:40]}",
                        "progress": 5 + int(70 * (i + 1) / max(slot_count, 1)),
                    }
            except Exception as e:
                logger.warning(
                    f"[OneLibrary] Slot {i} update failed for track {t.get('id')}: {e}",
                    exc_info=False,
                )
                left[i] = LEFT_FAILED

        # Kept stick DB: plays of tracks that leave go before their rows do. A
        # track Stage 2 did not write has not left: its row stays as it was.
        rows_left: dict[str, str] = {}
        if plan is not None and history is not None:
            unchanged = self._keep_left_rows(
                db, left, all_tracks, placeholders, plan, used_refs, art_live, content_id_map
            )
            rows_left = {str(all_tracks[i]["id"]): left[i] for i in sorted(unchanged)}
            populated |= unchanged
            history_counts = usb_history.drop_entries(
                db, history, {int(placeholders[i].id) for i in populated}
            )

        # Stage 3 — delete unused placeholder rows so the CDJ menu doesn't
        # show "__placeholder_X__" entries (and, on a kept stick DB, the rows
        # of tracks that left the stick)
        unused_rows = [
            row for j, row in enumerate(placeholders) if j not in populated and row is not None
        ]
        for unused in unused_rows + stale_rows:
            try:
                db.delete_content(unused.id)
            except Exception as exc:
                logger.debug(f"[OneLibrary] couldn't delete unused slot {unused.id}: {exc}")

        # The template's property row says 16 whatever the stick holds.
        self._set_number_of_contents(db, used_slots + len(rows_left))

        self._drop_template_refs(db, template_refs, used_refs)

        # Cover files of slots that are gone, or whose track has no cover now,
        # would otherwise stay on the stick (and an image id could show them).
        self._clear_image_paths(db, art_live)
        self.check_stick()
        try:
            usb_artwork.prune_artwork(self.pioneer, art_live, art_manifest)
            usb_artwork.save_manifest(self.pioneer, art_manifest)
        except OSError as exc:
            logger.warning("[OneLibrary] artwork cleanup skipped: %s", exc)

        # Tracks left out are not counted: they are in `rows_left` / `not_on_stick`.
        if copy_anlz and (
            failed := [
                str(t.get("id"))
                for i, t in enumerate(all_tracks)
                if t.get("cues_failed") and i in populated and i not in left
            ]
        ):
            kept = sum(usb_cues.has_cues(self._stick_cues.get(tid, {})) for tid in failed)
            yield {
                "stage": "warning",
                "message": usb_cues.failed_load_warning(len(failed), kept),
                "progress": 79,
            }

        # Stage 4 — playlist tree (create_playlist works, no template needed)
        yield {"stage": "playlists", "message": "Writing playlist tree…", "progress": 80}
        try:
            self._write_playlists(db, source, content_id_map, playlist_filter)
        except Exception as e:
            logger.warning(f"[OneLibrary] playlist tree write skipped: {e}")

        # NOTE: Previously we tried to force a SQLite auto-checkpoint here
        # by issuing 1000+ dummy `update_content` writes — the theory was
        # that crossing the wal_autocheckpoint=1000 threshold would merge
        # WAL into main DB. In practice this only ran a PASSIVE checkpoint
        # which leaves the WAL file un-truncated, and the residual WAL
        # frames caused Rekordbox to mark the library as corrupted.
        # The real flush now happens in Stage 6 below via handle close +
        # reopen, which guarantees a TRUNCATE-equivalent state.

        # Stage 5 — Mirror everything we just wrote into export.pdb /
        # exportExt.pdb so older CDJs (CDJ-2000nxs2 era) and Rekordbox's
        # "Device Library" view see the same tracks + playlists. We pull
        # the data straight from the OneLibrary DB so the FKs are
        # guaranteed to line up between the two formats.
        #
        # `write_pdb=False` escape hatch: the PDB writer's empty_candidate
        # field still doesn't match the F: drive Pioneer reference (we use
        # one global blank page; F: uses 20 per-table blanks). When the
        # mismatched .pdb is on the stick, Rekordbox 7 prompts "Device
        # library is corrupted" even though the OneLibrary DB itself is
        # valid. Skipping the PDB writes lets the user keep working with
        # OneLibrary-only sticks (CDJ-3000 / Rekordbox-7 native path)
        # until the PDB structural fix lands.
        if write_pdb:
            yield {"stage": "pdb", "message": "Writing legacy PDB…", "progress": 90}
            try:
                not_written = self._write_pdb_from_db(db, source)
            except Exception as e:  # rbox getters: no common base type
                logger.error("[OneLibrary] PDB write failed: %s", e, exc_info=True)
                not_written = "export.pdb / exportExt.pdb"
            if not_written:
                yield _pdb_not_written_event(not_written)
        else:
            # Make sure no stale PDB from a prior sync stays on the stick —
            # otherwise Rekordbox keeps reading the old (broken) PDB and
            # our skip would have no effect.
            self.check_stick()
            for stale in (
                self.rb_dir / "export.pdb",
                self.rb_dir / "exportExt.pdb",
            ):
                try:
                    stale.unlink(missing_ok=True)
                except Exception as exc:
                    logger.debug("[OneLibrary] couldn't remove stale PDB %s: %s", stale, exc)
            logger.info("[OneLibrary] PDB write disabled (write_pdb=False) — OneLibrary-only sync")

        stick_tracks = self._stick_tracks(db, content_id_map) if self._library_id else None

        # Stage 6 — Force WAL flush by destroying the rbox handle. WHY:
        # rbox 0.1.7 holds the SQLite connection open for the lifetime of
        # the Python wrapper and exposes no `close()` / no PRAGMA passthrough.
        # If `db` falls out of scope only at function return, the WAL
        # (~400 KB of unmerged frames) survives on the USB stick and
        # Rekordbox prompts "Device library is corrupted" on insert.
        #
        # CRITICAL: the `del db` MUST run in this scope — passing `db` to
        # a helper and `del`-ing the parameter inside the helper only
        # drops the local binding; the outer ref keeps the rbox object
        # alive and the handle is never released. Same trap with closures, and
        # with an rbox error kept in a log record: its traceback holds the frames
        # of the helpers that had `db`. Helpers therefore log `str(exc)`.
        # Verified: helper-based del leaves -wal=387312 B; inline del
        # leaves -wal=0 B.
        self.check_stick()
        try:
            del db
            gc.collect()
            time.sleep(WAL_SETTLE_S)
            self._reopen_for_recovery()
        except Exception as e:
            logger.warning(f"[OneLibrary] WAL flush failed: {e}", exc_info=False)
        wal_left = self._log_post_flush_state()
        if self._library_id:
            usb_history.save_stick_tracks(self.pioneer, self._library_id, stick_tracks)

        # Final summary
        history_note = ""
        if history_counts is not None:
            history_note = (
                f" — player history: {history_counts['kept']} play(s) kept in "
                f"{history_counts['lists']} list(s), {history_counts['dropped']} dropped "
                f"(track left the stick)"
            )
            if history_counts["lost"]:
                history_note += f", {history_counts['lost']} not kept (see log)"
        if rows_left:
            history_note = (
                f", {len(rows_left)} more left as the last sync wrote them "
                f"({left_reasons(rows_left)})" + history_note
            )
        if no_pc_file:
            history_note = (
                f", {no_pc_file} of them with the file already on the stick (PC file not found)"
                + history_note
            )
        result: dict[str, Any] = {"history": history_counts, "rows_left": rows_left}
        if wal_left:
            yield {
                "stage": "error",
                "message": (
                    f"{self.db_path.name} was opened by another program during the sync "
                    "(Rekordbox, a backup tool): the new data is still in its -wal file. "
                    "Close that program and sync again."
                ),
                "progress": -1,
                **result,
            }
        elif skipped_overflow > 0:
            yield {
                "stage": "warning",
                "message": (
                    f"OneLibrary: {used_slots}/{total} tracks written "
                    f"({skipped_overflow} skipped — could not add content slots past "
                    f"{slot_count}, see log). "
                    f"All {total} tracks are in rekordbox.xml for manual import"
                    + history_note
                    + "."
                ),
                "progress": 100,
                **result,
            }
        else:
            yield {
                "stage": "complete",
                "message": f"OneLibrary export written: {used_slots} tracks" + history_note,
                "progress": 100,
                "not_on_stick": not_on_stick,
                **result,
            }

    # ─── helpers ─────────────────────────────────────────────────────────

    def _template_rows(self) -> list:
        """The template's content rows, read from a throw-away copy of the file.

        What a new row on a kept stick DB starts from, so it carries the same values
        as on a fresh stick: a copy of another stick row would carry that track's.
        Their refs and analysis path mean nothing on the stick and are emptied here.
        """
        with tempfile.TemporaryDirectory(prefix="lms-template-", ignore_cleanup_errors=True) as tmp:
            copy = Path(tmp) / self.TEMPLATE_DB.name
            for ext in ("", "-wal"):
                part = Path(f"{self.TEMPLATE_DB}{ext}")
                if part.exists():
                    shutil.copyfile(part, f"{copy}{ext}")
            db = rbox.OneLibrary(str(copy))
            try:
                rows = list(db.get_contents())
            finally:
                del db
                gc.collect()
        for row in rows:
            for table in _REF_TABLES:
                setattr(row, f"{table}_id", None)
            row.analysis_data_file_path = ""
        return rows

    def _history_plan(
        self,
        history: usb_history.StickHistory,
        tracks: list[dict],
        audio_copy: bool,
        source,
        template_rows: list,
    ) -> tuple[usb_history.SlotPlan | None, dict[str, int] | None, str]:
        """`(slot plan, None, "")` when the sync keeps the stick DB for its history.

        Else `(None, counts, why)` and the template rebuild runs: when no recorded
        play belongs to a track of this sync (all `dropped`, no `why`), or with a
        `why` for the user when the plays could not be kept (all `lost`):

        - a row does not come from our template, so Rekordbox or another program
          wrote the file. Its rows carry values of their own (master ids, track
          numbers, remixers) this writer does not know; never tried on such a stick.
          Told by `master_content_id`: a new template file needs the 16 ids of
          today's, or the sticks written so far look foreign;
        - the stick's playlists cannot be cleared: Stage 4 would write them a
          second time next to the old ones.
        """
        plays = len(history.entries)
        lost = {"lists": 0, "kept": 0, "dropped": 0, "lost": plays}
        if history.master_ids - {int(row.master_content_id or 0) for row in template_rows}:
            return (
                None,
                lost,
                f"The play history on the stick ({plays} plays) could not be kept: "
                "its exportLibrary.db was written by Rekordbox or another program",
            )
        sources = [Path(t["path"]) if t.get("path") else None for t in tracks]
        known = usb_history.load_stick_tracks(self.pioneer, self._library_id)

        def same_file(i: int, cid: int) -> bool:
            return _same_content(self._on_stick(history.rows[cid][0]), sources[i])

        plan = usb_history.plan_slots(
            history.rows,
            self._wanted_files(tracks, sources, audio_copy),
            known=[known.get(str(t.get("id")), "") for t in tracks],
            stable_ids=getattr(source, "mode", "") == "live",
            same_file=same_file,
            played=history.played,
        )
        if not usb_history.carried(history, plan.kept):
            logger.info(
                "[OneLibrary] none of the %d recorded play(s) belongs to a track of this "
                "sync — template rebuild",
                plays,
            )
            return None, {"lists": 0, "kept": 0, "dropped": plays, "lost": 0}, ""
        if not usb_history.clear_playlists(self.db_path):
            return (
                None,
                lost,
                f"The play history on the stick ({plays} plays) could not be kept: "
                "its playlists could not be cleared (see log)",
            )
        return plan, None, ""

    def _on_stick(self, usb_path: str | None) -> Path:
        """The file a DB row's path (`/Contents/...`) names on this stick."""
        return self.usb_root / (usb_path or "").lstrip("/")

    def _known_stick_file(self, usb_path: str, track: dict, src_path: Path, source) -> Path | None:
        """The file the last sync recorded for this track, when it can be used.

        `usb_path` comes from a file on a removable drive: only an existing file that
        resolves inside `Contents/` counts. Without stable track ids (an XML library
        re-created with new ids) the id may name another song now, so there the path
        must be the one this track's artist, title and file name lead to.
        """
        if not usb_path:
            return None
        try:
            contents = self.music_dir.resolve()
            found = self._on_stick(usb_path).resolve()
            if not found.is_relative_to(contents):
                logger.warning(
                    "[OneLibrary] recorded path of track %s is outside Contents, ignored: %r",
                    track.get("id"),
                    usb_path,
                )
                return None
            if not found.is_file():
                return None
        except (OSError, ValueError, RuntimeError) as exc:  # unreadable, NUL, symlink loop
            logger.warning(
                "[OneLibrary] recorded path of track %s not usable: %s", track.get("id"), exc
            )
            return None
        path = self._on_stick(usb_path)
        # Else as recorded: resolve() spells a folder ending in a dot without it on
        # Windows, and the path would no longer match the record and the planned one.
        if ".." in path.parts or not path.is_relative_to(self.music_dir):
            path = self.music_dir / found.relative_to(contents)
        if getattr(source, "mode", "") != "live":
            # Same-named tracks: an older version wrote one file without a suffix for all
            # of them. It counts only while the track has no file of its own.
            wanted = self._raw_dest(track, src_path)
            if not _exists_safe(wanted):
                wanted = self._asked_dest(track, src_path)
            if usb_history.path_key(str(path)) != usb_history.path_key(str(wanted)):
                return None
        return path

    def _own_files(
        self, offline: dict[int, Path], online: dict[int, Path], recorded: list[str]
    ) -> dict[int, Path]:
        """`offline` without the files that belong to another track.

        Both map a track index to its file on the stick, `recorded` is each track's
        path of the last sync. Several library entries of one PC file share its file,
        and older versions wrote one file for all tracks of the same name (`TrackNames`
        gives each its own): when the last sync recorded it for all of them, they all
        keep it. Otherwise a reachable track wins, then the first one.
        """

        def recorded_there(i: int, key: str) -> bool:
            return usb_history.path_key(recorded[i]) == key

        takers: dict[str, list[int]] = {}
        for i, path in online.items():
            takers.setdefault(usb_history.path_key(self._usb_rel(path)), []).append(i)
        own: dict[int, Path] = {}
        for i, path in offline.items():
            key = usb_history.path_key(self._usb_rel(path))
            others = takers.setdefault(key, [])
            if others and not all(recorded_there(j, key) for j in (i, *others)):
                logger.warning("[OneLibrary] %s belongs to another track, not used twice", path)
                continue
            others.append(i)
            own[i] = path
        return own

    def _kept_covers(
        self, tracks: list[dict], known_paths: dict[str, str]
    ) -> dict[str, usb_artwork.KeptCover]:
        """Covers of the last sync by stick path key, for the tracks that may need them.

        Those are the ones with the PC file out of reach and no cover in the library:
        theirs may come from an image file in the PC folder, which is not on the stick.
        """
        from .library_artwork import library_artwork_file

        keys = {
            usb_history.path_key(known)
            for t in tracks
            if (known := known_paths.get(str(t.get("id")), ""))
            and t.get("path")
            and not _exists_safe(Path(t["path"]))
            and library_artwork_file(t.get("artwork")) is None
        }
        images = usb_history.read_cover_images(self.db_path, keys)
        manifest = usb_artwork.load_manifest(self.pioneer)
        covers = {
            key: usb_artwork.read_kept_cover(self.pioneer, image_id, path, manifest)
            for key, (image_id, path) in images.items()
        }
        return {key: cover for key, cover in covers.items() if cover is not None}

    def _row_file_on_stick(self, row, plan: usb_history.SlotPlan) -> bool:
        """True for a row the track already had, whose audio file is on the stick."""
        return (
            int(row.id) in plan.kept and bool(row.path) and _exists_safe(self._on_stick(row.path))
        )

    def _keep_left_rows(
        self,
        db,
        left: dict[int, str],
        tracks: list[dict],
        slots: list,
        plan: usb_history.SlotPlan,
        used_refs: dict[str, set[int]],
        art_live: set[int],
        content_id_map: dict[str, str],
    ) -> set[int]:
        """Slot indices whose stick row stays as the last sync wrote it.

        Stage 2 did not write these tracks: an rbox error, a full stick when a
        changed file is copied again, a renamed file a metadata sync does not
        copy. Stage 3 would delete their rows and with them the plays and player
        data of tracks that never left the stick. A row stays when its file is
        still on the stick; its refs and cover stay in use and it stays in its
        playlists. A new row (not in `plan.kept`) goes as before.
        """
        unchanged: set[int] = set()
        for i in left:
            slot = slots[i]
            if slot is None or int(slot.id) not in plan.kept:
                continue
            try:
                row = db.get_content_by_id(int(slot.id))
                if row is None or not self._row_file_on_stick(row, plan):
                    continue
                album = db.get_album_by_id(int(row.album_id)) if row.album_id else None
            except Exception as exc:  # rbox OneLibraryError: the row goes as before
                logger.warning("[OneLibrary] stick row %s not read back: %s", slot.id, str(exc))
                continue
            for table in _REF_TABLES:
                ref = getattr(row, f"{table}_id", None)
                if ref is not None:
                    used_refs[table].add(int(ref))
            if album is not None and album.artist_id:
                used_refs["artist"].add(int(album.artist_id))
            if row.image_id:
                art_live.add(int(row.image_id))
            content_id_map[tracks[i]["id"]] = str(row.id)
            unchanged.add(i)
        if unchanged:
            logger.warning(
                "[OneLibrary] %d track(s) not written keep their stick row from the last sync",
                len(unchanged),
            )
        return unchanged

    def _wanted_files(
        self, tracks: list[dict], sources: list[Path | None], audio_copy: bool
    ) -> list[tuple[str, int] | None]:
        """`(USB path, PC file size)` per track, None for a track without a file.

        Size 0 when the PC file cannot be read: a music drive that is switched off
        does not take its tracks off the stick. Settles the folder spellings for
        these tracks the way Stage 1b does (its own settle then finds them
        settled), so the paths match Stage 2's.
        """
        if not audio_copy:
            return [None] * len(tracks)
        files = list(zip(tracks, sources, strict=True))
        self._names.settle(self._raw_dest(t, p) for t, p in files if p is not None)
        return [
            (self._usb_rel(self._planned_dest(t, p)), _size_of(p) or 0) if p is not None else None
            for t, p in files
        ]

    @staticmethod
    def _stick_tracks(db, content_id_map: dict[str, str]) -> dict[str, str] | None:
        """Stick path per library track id, read back from the finished database.

        None when it cannot be read: then no path is known, not even whose file is whose.
        """
        try:
            paths = {int(c.id): c.path or "" for c in db.get_contents()}
        except Exception as exc:  # rbox OneLibraryError: nothing to remember this time
            logger.warning("[OneLibrary] track paths not read back: %s", str(exc))
            return None
        return {
            str(tid): paths[int(cid)] for tid, cid in content_id_map.items() if paths.get(int(cid))
        }

    def _usb_rel(self, dest: Path) -> str:
        """`dest` as the DB row stores it: `/Contents/...`, forward slashes."""
        return "/" + str(dest.relative_to(self.usb_root)).replace("\\", "/")

    def _kept_slots(
        self, db, rows: list, plan: usb_history.SlotPlan, template_rows: list
    ) -> tuple[list, list]:
        """Slots on a kept stick DB: `(one row or None per track, stale rows)`.

        A track keeps the row of its file; a track new on the stick gets a new
        row copied from `template_rows` (`_new_slot`), never the row of a track
        that left. None marks a track for which no row could be added (Stage 2
        counts it as skipped).
        """
        by_id = {int(c.id): c for c in rows}
        slots: list = [by_id.get(cid) if cid is not None else None for cid in plan.ordered]
        missing = [i for i, slot in enumerate(slots) if slot is None]
        next_id = max(by_id, default=0) + 1
        for n, i in enumerate(missing):
            slot = self._new_slot(db, 0, next_id, template_rows[n % len(template_rows)])
            if slot is None:
                logger.warning(
                    "[OneLibrary] Could not add content row %d — %d new track(s) left out",
                    next_id,
                    len(missing) - n,
                )
                break
            slots[i] = slot
            next_id = int(slot.id) + 1
        stale = [by_id[cid] for cid in plan.stale if cid in by_id]
        logger.info(
            "[OneLibrary] Stick DB slots: %d kept, %d new, %d to delete",
            len(plan.kept),
            len(missing),
            len(stale),
        )
        return slots, stale

    @staticmethod
    def _blank_refs(db, template_refs: dict[str, set[int]]) -> dict[str, int]:
        """One blank artist/album/genre/key/label row each, dropped again after Stage 3.

        On a kept stick DB a row still points at the refs the last sync gave its
        track. rbox 0.1.7 `update_content` skips a None ref, so a track that lost
        its album cannot clear it by assignment; it points at the blank row, and
        `_drop_template_refs` deletes that row (listed in `template_refs`, never
        used), which clears the ref - verified, the row reads back None.
        """
        makers = {
            "artist": lambda: db.create_artist(""),
            "album": lambda: db.create_album("", None, None),
            "genre": lambda: db.create_genre(""),
            "key": lambda: db.create_key(""),
            "label": lambda: db.create_label(""),
        }
        blank: dict[str, int] = {}
        for table, make in makers.items():
            try:
                blank[table] = int(make().id)
            except Exception as exc:  # rbox OneLibraryError: the row keeps its old ref
                logger.warning("[OneLibrary] blank %s row not created: %s", table, str(exc))
                continue
            template_refs[table].add(blank[table])
        return blank

    def _grow_slots(self, db, placeholders: list, needed: int) -> list:
        """Return the template's content slots extended to `needed` rows.

        The template ships 16 rows and rbox 0.1.7 cannot insert a content
        row directly, so each extra slot comes from `_new_slot`. Template
        rows are cloned round-robin, so every new row carries column values
        Rekordbox itself wrote. Stops at the first slot that cannot be made;
        the caller then writes as many tracks as there are slots.
        """
        if needed <= len(placeholders) or not placeholders:
            return placeholders
        slots = list(placeholders)
        next_id = max(int(c.id) for c in db.get_contents()) + 1
        while len(slots) < needed:
            base = placeholders[(len(slots) - len(placeholders)) % len(placeholders)]
            slot = self._new_slot(db, int(base.id), next_id)
            if slot is None:
                logger.warning(
                    "[OneLibrary] Could not add content slot %d — writing %d of %d tracks",
                    next_id,
                    len(slots),
                    needed,
                )
                break
            slots.append(slot)
            next_id = int(slot.id) + 1
        logger.info("[OneLibrary] Grew template slots %d -> %d", len(placeholders), len(slots))
        return slots

    @staticmethod
    def _new_slot(db, base_id: int, new_id: int, donor=None):
        """Add one content row at `new_id` as a copy of template row `base_id`.

        `donor`: a row object read from another file to copy instead (kept stick
        DB, `_template_rows`). It is re-labelled in place and can be used again.

        rbox 0.1.7: `create_content` INSERTs a row whose non-null model
        columns (`file_type`, …) stay NULL, then fails to read it back with
        "Unexpected null for non-null column"; `NewContent` has no Python
        constructor, so `insert_content` is unreachable. The INSERT survives
        that error, at id max+1. `update_content` with a template row
        re-labelled to that id fills every column — the write path the sync
        already uses for the template's own slots. A row that cannot be
        repaired is deleted again: left in place, every later read of the
        content table fails on it.

        rbox 0.3.x rolls the failed INSERT back (nothing to repair) but can
        construct `NewContent`; moving to it is a separate dependency bump.

        Returns the readable slot, or None with nothing left behind. Catches
        `Exception` on purpose: rbox raises `OneLibraryError`, but any failure
        of this workaround must fall back to the template cap, not end the
        export.
        """
        try:
            created = db.create_content(f"/__placeholder__/{new_id}.mp3")
        except Exception as exc:
            # Decide on what is in the table, not on the message: whatever the
            # error said, an unreadable row at new_id must be repaired or removed.
            try:
                found = db.get_content_by_id(new_id)
            except Exception:
                pass  # the half-written row ("Unexpected null …"), as expected
            else:
                # None = nothing was inserted; a readable row is not ours.
                logger.warning(
                    "[OneLibrary] create_content failed, no half-written row at id %d (%r): %s",
                    new_id,
                    found,
                    str(exc),
                )
                return None
        else:
            new_id = int(created.id)  # create_content works: still fill it from the template
        try:
            slot = donor if donor is not None else db.get_content_by_id(base_id)
            slot.id = new_id
            slot.title = f"__placeholder_{new_id}__"
            slot.path = f"/__placeholder__/{new_id}.mp3"
            slot.file_name = f"placeholder_{new_id}.mp3"
            # Every template slot owns one image row; sharing the base's would
            # make the two tracks overwrite each other's artwork.
            slot.image_id = int(db.create_image("").id)
            db.update_content(slot)
            return db.get_content_by_id(new_id)
        except Exception as exc:
            logger.warning("[OneLibrary] Content slot %d repair failed: %s", new_id, str(exc))
            try:
                db.delete_content(new_id)
            except Exception as del_exc:
                logger.error(
                    "[OneLibrary] Could not remove broken content row %d: %s", new_id, str(del_exc)
                )
            return None

    @staticmethod
    def _drop_template_refs(
        db, template_refs: dict[str, set[int]], used_refs: dict[str, set[int]]
    ) -> int:
        """Delete the template's artist/album/genre/key/label rows no track uses.

        The template ships 14 empty-name artists, 16 albums, a genre and 10 keys,
        and every slot points at some of them. A track without a key (artist,
        genre, …) kept the template's empty row, the rest stayed unreferenced.
        rbox 0.1.7 `delete_<table>` also clears the content FKs still pointing at
        the row (verified: the row reads back None, the file reopens), so such a
        track ends up with no key instead of an empty one — id 0 in export.pdb.
        Returns the number of rows deleted.
        """
        deleted = 0
        for table in _REF_TABLES:
            delete = getattr(db, f"delete_{table}", None)
            if delete is None:
                continue
            for row_id in sorted(template_refs[table] - used_refs[table]):
                try:
                    delete(row_id)
                    deleted += 1
                except Exception as exc:  # rbox OneLibraryError; keep the row, go on
                    logger.warning(
                        "[OneLibrary] template %s %d not deleted: %s", table, row_id, str(exc)
                    )
        if deleted:
            logger.info("[OneLibrary] dropped %d unused template reference row(s)", deleted)
        return deleted

    @staticmethod
    def _set_album_artist(db, album_id: int, artist_id: str | None) -> None:
        """Point an album at the artist of its first track in this sync (0 = none).

        A new album has that artist already. One reused from a kept stick DB still
        names the artist of the last sync, and `_drop_template_refs` deletes it
        when no track uses it any more (an artist rename).
        """
        try:
            album = db.get_album_by_id(album_id)
            artist = int(artist_id or 0)
            if album is not None and int(album.artist_id or 0) != artist:
                album.artist_id = artist  # rbox skips None here, as for content refs
                db.update_album(album)
        except Exception as exc:  # rbox OneLibraryError
            logger.warning("[OneLibrary] artist of album %d not updated: %s", album_id, str(exc))

    @staticmethod
    def _clear_image_paths(db, live: set[int]) -> None:
        """Empty the path of every image row whose cover files are about to go.

        On a kept stick DB a track that left, or lost its cover, leaves a row that
        names the deleted file, and export.pdb copies every row with a path.
        Template rows have none.
        """
        try:
            for image in db.get_images():
                if image.path and int(image.id) not in live:
                    image.path = ""
                    db.update_image(image)
        except Exception as exc:  # rbox OneLibraryError
            logger.warning("[OneLibrary] image rows without a cover not cleared: %s", str(exc))

    @staticmethod
    def _set_number_of_contents(db, count: int) -> None:
        """Make `property.numberOfContents` match the rows on the stick."""
        try:
            prop = db.get_properties()[0]
            prop.number_of_contents = count
            db.update_property(prop)
        except Exception as exc:  # rbox OneLibraryError, or no property row (IndexError)
            logger.warning("[OneLibrary] numberOfContents update skipped: %s", str(exc))

    def _reopen_for_recovery(self) -> None:
        """Open + immediately close the DB once more to force WAL recovery.

        Caller MUST have already `del`'d its own reference to the rbox
        handle and run `gc.collect()` BEFORE calling this — otherwise the
        first connection is still alive and SQLite can't truncate the WAL.

        SQLite's open path runs WAL recovery (merges complete frames into
        the main DB) and, when no other connection holds the WAL,
        performs a TRUNCATE checkpoint that empties the -wal file.
        """
        if rbox is None:
            return
        path = str(self.db_path)
        try:
            db2 = rbox.OneLibrary(path)
        except Exception as e:
            logger.warning("[OneLibrary] Reopen for WAL flush failed: %s", e)
            return
        with contextlib.suppress(Exception):
            list(db2.get_contents())
        del db2
        gc.collect()
        time.sleep(WAL_SETTLE_S)

    def _log_post_flush_state(self) -> int:
        """Bytes left in the -wal file after the flush (target 0), logged.

        More than 0: another connection has the database open, so SQLite could not
        empty the -wal file and the main file misses the new data. SHM may still
        exist (~32 KB), which is normal for a cleanly-closed WAL-mode SQLCipher DB.
        """
        try:
            wal_size = Path(f"{self.db_path}-wal").stat().st_size
        except OSError:  # no -wal file: everything is in the database
            wal_size = 0
        logger.info("[OneLibrary] WAL flush complete: -wal=%d B (target 0)", wal_size)
        if wal_size > 0:
            logger.warning(
                "[OneLibrary] WAL still has %d bytes after flush — "
                "Rekordbox may flag the library as corrupted.",
                wal_size,
            )
        return wal_size

    def _get_or_create_artist(self, db, cache: dict, name: str) -> str | None:
        if not name:
            return None
        if name in cache:
            return cache[name]
        try:
            existing = db.get_artist_by_name(name)
            if existing:
                cache[name] = str(existing.id)
                return cache[name]
        except Exception:
            pass
        try:
            obj = db.create_artist(name)
            cache[name] = str(obj.id)
            return cache[name]
        except Exception as e:
            logger.debug(f"create_artist failed for {name}: {e}")
            return None

    def _get_or_create_album(self, db, cache: dict, name: str, artist_id: str | None) -> str | None:
        if not name:
            return None
        key = f"{name}|{artist_id or ''}"
        if key in cache:
            return cache[key]
        try:
            existing = db.get_album_by_name(name)
            if existing:
                cache[key] = str(existing.id)
                return cache[key]
        except Exception:
            pass
        try:
            # rbox wants the artist id as an int; a str made every create fail,
            # so every exported track lost its album.
            obj = db.create_album(name, int(artist_id) if artist_id else None, None)
            cache[key] = str(obj.id)
            return cache[key]
        except Exception as e:
            logger.debug(f"create_album failed: {e}")
            return None

    def _get_or_create_genre(self, db, cache: dict, name: str) -> str | None:
        if not name:
            return None
        if name in cache:
            return cache[name]
        try:
            existing = db.get_genre_by_name(name)
            if existing:
                cache[name] = str(existing.id)
                return cache[name]
        except Exception:
            pass
        try:
            obj = db.create_genre(name)
            cache[name] = str(obj.id)
            return cache[name]
        except Exception:
            return None

    def _get_or_create_key(self, db, cache: dict, name: str) -> str | None:
        if not name:
            return None
        if name in cache:
            return cache[name]
        try:
            existing = db.get_key_by_name(name)
            if existing:
                cache[name] = str(existing.id)
                return cache[name]
        except Exception:
            pass
        try:
            obj = db.create_key(name)
            cache[name] = str(obj.id)
            return cache[name]
        except Exception:
            return None

    def _get_or_create_label(self, db, cache: dict, name: str) -> str | None:
        if not name:
            return None
        if name in cache:
            return cache[name]
        try:
            existing = db.get_label_by_name(name)
            if existing:
                cache[name] = str(existing.id)
                return cache[name]
        except Exception:
            pass
        try:
            obj = db.create_label(name)
            cache[name] = str(obj.id)
            return cache[name]
        except Exception:
            return None

    def _write_pdb_from_db(self, db, source) -> str | None:
        """Mirror the freshly-built OneLibrary DB into export.pdb / exportExt.pdb.

        Pulled from the OneLibrary DB rather than the source LibrarySource so
        the IDs are guaranteed to match what's in exportLibrary.db (each
        playlist_content row, every artist FK on every track, etc.).

        Returns the name of the file that could not be written, None when both are there.
        exportExt.pdb is left alone after a failed export.pdb: its tags name track ids of
        the export.pdb it was written with.
        """
        from . import usb_pdb
        from .usb_manager import _is_excluded_playlist

        # ── Gather rows ────────────────────────────────────────────────
        artists = {int(a.id): (a.name or "") for a in db.get_artists()}
        # Artwork rows: pull image table out of OneLibrary so the legacy
        # PDB's djmdArtwork has the same id ↔ path mapping the modern
        # OneLibrary DB has. Track rows already store their image_id;
        # without this table CDJ-2000NXS2-era hardware shows generic
        # placeholders instead of cover art (Rekordbox 7 native view
        # falls back to OneLibrary so it isn't affected).
        artworks = {
            int(img.id): (img.path or "") for img in db.get_images() if (img.path or "").strip()
        }
        albums = {
            int(a.id): (a.name or "", int(getattr(a, "artist_id", 0) or 0)) for a in db.get_albums()
        }
        keys = {int(k.id): (k.name or "") for k in db.get_keys()}
        genres = {int(g.id): (g.name or "") for g in db.get_genres()}
        labels = {int(lab.id): (lab.name or "") for lab in db.get_labels()}

        contents_data = []
        for c in db.get_contents():
            # Skip placeholder rows that still have the template title
            title = c.title or ""
            if title.startswith("__placeholder_"):
                continue
            # Date semantics — verified vs F: drive byte-by-byte:
            #   PDB slot 10 ("date_added") <- OneLibrary `date_created`
            #     (date when track first entered any rekordbox library)
            #   PDB slot 15 ("analyze_date") <- OneLibrary `date_added`
            #     (date when track was added to / synced onto the stick)
            # Despite the slot names, F: drive Pioneer exports use the
            # SWAPPED mapping above. Setting them the "obvious" way (using
            # date_added for slot 10) caused Rekordbox to flag the library
            # as corrupted — the dates didn't match what Rekordbox expected
            # to find based on its master.db record for the same content_id.
            date_created_str = ""
            try:
                if getattr(c, "date_created", None):
                    date_created_str = c.date_created.strftime("%Y-%m-%d")
            except Exception:
                pass
            date_added_str = ""
            try:
                if getattr(c, "date_added", None):
                    date_added_str = c.date_added.strftime("%Y-%m-%d")
            except Exception:
                pass
            # analyze_path: copy from OneLibrary's analysis_data_file_path —
            # without it the PDB row has no link to the .DAT sidecar and
            # Rekordbox flags the device library as corrupted.
            analyze_path_str = getattr(c, "analysis_data_file_path", "") or ""
            contents_data.append(
                {
                    "id": int(c.id),
                    "title": title,
                    "artist_id": int(getattr(c, "artist_id", 0) or 0),
                    "album_id": int(getattr(c, "album_id", 0) or 0),
                    "genre_id": int(getattr(c, "genre_id", 0) or 0),
                    "key_id": int(getattr(c, "key_id", 0) or 0),
                    "label_id": int(getattr(c, "label_id", 0) or 0),
                    "color_id": int(getattr(c, "color_id", 0) or 0),
                    "artwork_id": int(getattr(c, "image_id", 0) or 0),
                    "bpm": (int(getattr(c, "bpmx100", 0) or 0)) / 100.0,
                    "length_seconds": int(getattr(c, "length", 0) or 0),
                    "bitrate": int(getattr(c, "bitrate", 0) or 0),
                    "year": int(getattr(c, "release_year", 0) or 0),
                    "rating": int(getattr(c, "rating", 0) or 0),
                    "sample_rate": int(getattr(c, "sampling_rate", 0) or 0),
                    "sample_depth": int(getattr(c, "bit_depth", 0) or 0),
                    "file_size": int(getattr(c, "file_size", 0) or 0),
                    "file_path": getattr(c, "path", "") or "",
                    "file_name": getattr(c, "file_name", "") or "",
                    "comment": getattr(c, "dj_comment", "") or "",
                    "isrc": getattr(c, "isrc", "") or "",
                    # See date semantics comment above — slots are swapped on F: drive.
                    "date_added": date_created_str,  # PDB slot 10 ← OneLibrary date_created
                    "analyze_path": analyze_path_str,
                    "analyze_date": date_added_str,  # PDB slot 15 ← OneLibrary date_added
                    "file_type": int(getattr(c, "file_type", 0) or 0),
                    "play_count": int(getattr(c, "play_count", 0) or 0),
                    # FK back into the PC-side rekordbox masterdb. Real
                    # Rekordbox embeds these in every PDB track row so the
                    # CDJ can match a played track back to the desktop
                    # library when sticks rejoin. Without them present (the
                    # "magic constant" path the writer used previously),
                    # Rekordbox flags the PDB as corrupt on import.
                    "master_db_id": int(getattr(c, "master_db_id", 0) or 0),
                    "master_content_id": int(getattr(c, "master_content_id", 0) or 0),
                    # Bitmask + index_shift are observed non-zero on real
                    # exports (analysis-state flags). 0x000C0700 is the
                    # "fully analysed" bitmask seen on F: drive — safe
                    # default that doesn't claim missing analysis we lack.
                    "bitmask": int(getattr(c, "bitmask", 0x000C0700) or 0x000C0700),
                    "index_shift": int(getattr(c, "index_shift", 0) or 0),
                }
            )

        # Playlist tree — preserve folder hierarchy + per-sibling sort order.
        # rbox 0.1.7 returns `attribute` as a `PlaylistType` enum (unhashable),
        # so coerce via `int()` per the live_database.py shim.
        pls_by_id = {p.id: p for p in db.get_playlists()}

        def _attr_int(p):
            raw = getattr(p, "attribute", 0)
            try:
                return int(getattr(raw, "value", raw))
            except (TypeError, ValueError):
                return 0

        # Sort siblings within each parent so seq values reflect display order
        # in Rekordbox (matches what users see in the source library).
        siblings: dict[int, list[Any]] = {}
        for p in pls_by_id.values():
            parent = int(getattr(p, "parent_id", 0) or 0)
            siblings.setdefault(parent, []).append(p)
        for kids in siblings.values():
            kids.sort(key=lambda x: int(getattr(x, "seq", 0) or 0))

        playlists_pdb: list[dict[str, Any]] = []
        playlist_entries_pdb: list[tuple] = []
        for parent_id, kids in siblings.items():
            for sort_idx, p in enumerate(kids):
                pname = p.name or ""
                if _is_excluded_playlist(pname):
                    continue
                is_folder = _attr_int(p) == 1
                playlists_pdb.append(
                    {
                        "id": int(p.id),
                        "parent_id": parent_id,
                        "sort_order": sort_idx,  # 0-based within siblings
                        "is_folder": is_folder,
                        "name": pname,
                    }
                )
                if not is_folder:
                    try:
                        # rbox quirk: `get_playlist_contents` returns the
                        # joined Content rows themselves (not the link rows),
                        # so the content id is `pc.id`, not `pc.content_id`.
                        # Earlier version used the wrong attribute and
                        # shipped an empty playlist_entries table.
                        contents = db.get_playlist_contents(int(p.id))
                        for entry_idx, pc in enumerate(contents):
                            cid = int(getattr(pc, "id", 0) or 0)
                            if cid:
                                playlist_entries_pdb.append((entry_idx, cid, int(p.id)))
                    except Exception as exc:
                        logger.debug(
                            "[OneLibrary] PDB playlist_contents skipped for %s: %s",
                            p.id,
                            str(exc),
                        )

        # ── Write ──────────────────────────────────────────────────────
        # Truncate-write succeeds even if Rekordbox holds a read handle.
        written = usb_pdb.write_export_pdb(
            self.usb_root,
            contents=contents_data,
            artists=artists,
            albums=albums,
            keys=keys,
            genres=genres,
            labels=labels,
            playlists=playlists_pdb,
            playlist_entries=playlist_entries_pdb,
            artworks=artworks,
        )
        if written is None:
            return "export.pdb"

        # exportExt.pdb — MyTag definitions + tag-track associations.
        # Categories (rbox attribute MyTagType.Folder=1) and tags
        # (MyTagType.List=0) live in the same id space, so we just split
        # them by `attribute` and pass both buckets into the ext writer.
        tag_categories: dict[int, str] = {}
        tags: dict[int, str] = {}
        for mt in db.get_my_tags():
            attr_raw = getattr(mt, "attribute", 0)
            try:
                attr_int = int(getattr(attr_raw, "value", attr_raw))
            except (TypeError, ValueError):
                attr_int = 0
            if attr_int == 1:
                tag_categories[int(mt.id)] = mt.name or ""
            else:
                tags[int(mt.id)] = mt.name or ""
        tag_track_links: list[tuple[int, int]] = []
        for tag_id in tags:
            try:
                for tc in db.get_my_tag_contents(tag_id):
                    track_id = int(getattr(tc, "id", 0) or 0)
                    if track_id:
                        tag_track_links.append((track_id, tag_id))
            except Exception:
                pass

        written = usb_pdb.write_export_ext_pdb(
            self.usb_root,
            tags=tags,
            tag_categories=tag_categories,
            tag_track_links=tag_track_links,
        )
        if written is None:
            return "exportExt.pdb"
        logger.info(
            "[OneLibrary] PDB written: %d tracks, %d artists, %d albums, %d playlists, %d entries",
            len(contents_data),
            len(artists),
            len(albums),
            len(playlists_pdb),
            len(playlist_entries_pdb),
        )

    def _write_track_artwork(
        self,
        db,
        slot,
        audio_path: Path,
        manifest: dict[str, str] | None = None,
        library_artwork: str | None = None,
        kept_cover: usb_artwork.KeptCover | None = None,
    ) -> int | None:
        """Generate the bucketed artwork pair for one track and update the
        OneLibrary `image` row to point at the small JPEG.

        `library_artwork` is the track's artwork path in the library
        (master.db ImagePath), resolved like `GET /api/artwork` does: the cover
        the app and Rekordbox show wins over the file's embedded/sidecar art.
        `kept_cover` is the last sync's cover, used when none of them gives one: the
        image file beside the PC file is out of reach with it.

        Reuses whichever image_id the placeholder slot already references
        (template-baseline images carry empty paths after anonymisation).
        Returns the image id when the track has a cover on the stick, else None.
        The legacy export.pdb reads the same image rows (`_write_pdb_from_db`).
        """
        from .library_artwork import library_artwork_file

        image_id = getattr(slot, "image_id", None)
        if image_id in (None, 0):
            # No FK — try to create a fresh image row (works on real DBs). Empty
            # path until a cover is written: a placeholder path would show
            # image 1's cover for a track that has none.
            try:
                img = db.create_image("")
                image_id = int(img.id)
                slot.image_id = image_id
            except Exception as exc:
                logger.debug("[OneLibrary] create_image failed: %s", str(exc))
                return None

        result = usb_artwork.write_artwork_pair(
            audio_path,
            int(image_id),
            self.pioneer,
            manifest,
            library_image=library_artwork_file(library_artwork),
        )
        if not result and kept_cover is not None and manifest is not None:
            result = usb_artwork.write_kept_cover(kept_cover, int(image_id), self.pioneer, manifest)
        if not result:
            return None  # no cover: `_clear_image_paths` empties the row's path

        # Point the image record at our small JPEG so CDJ list-view can find it
        try:
            img_row = db.get_image_by_id(int(image_id))
            if img_row is not None:
                img_row.path = usb_artwork.usb_relative_path(int(image_id))
                db.update_image(img_row)
        except Exception as exc:
            logger.debug("[OneLibrary] update_image path skipped: %s", str(exc))
            return None
        return int(image_id)

    def _planned_dest(self, track: dict, src_path: Path) -> Path:
        """Where this track's audio belongs on the stick.

        Single source of truth for the relocation pass and the copy phase — the
        two disagreeing would relocate a file and then copy it again anyway.
        Folder names come out in this stick's one spelling per case-folded name.
        """
        return self._names.apply(self._raw_dest(track, src_path))

    def _raw_dest(self, track: dict, src_path: Path) -> Path:
        """This track's own destination, before folder-name settling."""
        return self._track_names.dest(track.get("id"), self._asked_dest(track, src_path))

    def _asked_dest(self, track: dict, src_path: Path) -> Path:
        """The destination as the resolver spells it; same-named tracks ask for one path."""
        if self._dest_resolver is not None:
            return self._dest_resolver(
                track.get("artist") or "",
                track.get("title") or "",
                src_path.name,
            )
        return self._dest_audio_path(track, src_path)

    def _dest_audio_path(self, track: dict, src_path: Path) -> Path:
        """Pioneer-canonical layout: <usb>/Contents/<Artist>/<Title>/<filename>.

        Used as a fallback when no `dest_resolver` is supplied. Title (not
        Album) is the second segment to match Rekordbox's own export format.
        """
        artist = self._safe_segment(track.get("artist") or "Unknown Artist")
        title = self._safe_segment(track.get("title") or src_path.stem or "Unknown Title")
        return self.music_dir / artist / title / src_path.name

    @staticmethod
    def _safe_segment(s: str) -> str:
        bad = '<>:"/\\|?*'
        out = "".join(c if c not in bad else "_" for c in s).strip()
        return out[:80] or "Unknown"

    @staticmethod
    def _anlz_bucket(content_id: int) -> tuple:
        """LMS bucket layout: PIONEER/USBANLZ/P<id // 256 hex>/<id hex>/.

        Only the `P###/########` shape copies Rekordbox. Rekordbox's own folder
        names are NOT derived from the stick content id — the template's rows
        point at e.g. `P018/00021E98` for content id 1. Players read the path
        from the DB row, so any unique folder works. Because ours is keyed by
        the stick content id, a re-sync that puts another track into the same
        slot reuses the folder; the export therefore removes ANLZ files it did
        not write (`anlz_usb_export.export_trio`).
        """
        return usb_history.anlz_bucket(content_id)

    def _cues_of_failed_loads(
        self,
        tracks: list[dict],
        slots: list,
        plan: usb_history.SlotPlan | None,
        known_paths: dict[str, str],
        *,
        stable_ids: bool,
    ) -> dict[str, usb_cues.FileTags]:
        """The stick's own cue lists of tracks whose library cues could not be loaded.

        Read before the first ANLZ is written: folders follow the row ids, so another
        track may take one over during the sync. The files on the stick still name the
        old place of a renamed track (`known_paths`: track id -> path of the last sync),
        so that place goes before the new one.
        """
        if not any(track.get("cues_failed") for track in tracks):
            return {}
        planned = [
            self._usb_rel(self._planned_dest(t, Path(t["path"]))) if t.get("path") else ""
            for t in tracks
        ]
        recorded = usb_history.recorded_paths(
            [known_paths.get(str(t.get("id")), "") for t in tracks],
            planned,
            stable_ids=stable_ids,
        )
        wanted: list[tuple[str, str]] = []
        failed = 0
        for i, track in enumerate(tracks):
            if not track.get("cues_failed"):
                continue
            failed += 1
            tid = str(track.get("id"))
            row = slots[i] if i < len(slots) else None
            if plan is not None and row is not None and int(row.id) in plan.kept:
                wanted.append((tid, row.path or ""))
            wanted += [(tid, recorded[i]), (tid, planned[i])]
        found = usb_cues.stick_cue_tags(self.anlz_root, wanted)
        logger.warning(
            "[USB-CUES] cues of %d track(s) could not be loaded or confirmed by the library: "
            "%d keep the cue lists on the stick",
            failed,
            len(found),
        )
        return found

    def _generate_or_copy_anlz_for(
        self,
        track: dict,
        content_id: str,
        source,
        usb_audio_path: str = "",
    ) -> str | None:
        """Write the track's ANLZ trio into PIONEER/USBANLZ/, Rekordbox-style.

        Sources, first one that validates wins:
          1. Rekordbox's own analysis: the `.DAT` at the AnalysisDataPath master.db
             records (live mode) — the user's grids, no DSP;
          2. LMS-generated ANLZ from the ANLZ cache (`anlz_sidecar`), or a
             pre-0.1 sidecar next to the audio (read only);
          3. a fresh analysis written to the ANLZ cache — only reached when 1 and
             2 are missing or invalid, and only for a track with a local audio
             file (streaming pseudo-tracks get None). Never into the music folder.

        Each goes through `anlz_usb_export.export_trio`: PPTH becomes
        `usb_audio_path`, PSSI is masked, only `.DAT`/`.EXT`/`.2EX` are written
        (never `.bak-*` backups) and other ANLZ files in the bucket are removed.
        The cue lists come from the library track (`usb_cues`); a track without cues
        there keeps the source's (automatic cues of this app's own analysis).

        Returns the `analysis_data_file_path` value — the `.DAT`, from which
        players derive `.EXT`/`.2EX` — or None when no source produced one.
        Raises `anlz_usb_export.UsbWriteError` when the stick cannot be written.
        """
        from . import anlz_usb_export

        bucket, inner = self._anlz_bucket(int(content_id))
        target_dir = self.anlz_root / bucket / inner
        tid = str(track.get("id"))
        cues = usb_cues.track_cues(track)
        cue_tags = cues.tags if cues.known else self._stick_cues.get(tid)
        for src_dat in self._anlz_sources(track, source):
            written = anlz_usb_export.export_trio(
                src_dat,
                target_dir,
                usb_audio_path,
                keep_tags=self.anlz_keep.get(tid),
                cue_tags=cue_tags,
            )
            if written:
                return f"/PIONEER/USBANLZ/{bucket}/{inner}/{written[0]}"
        return None

    @staticmethod
    def _anlz_sources(track: dict, source) -> Generator[Path, None, None]:
        """Candidate `.DAT` files, best first. The analysis fallback runs lazily."""
        rekordbox_lookup = getattr(source, "get_rekordbox_anlz_dat", None)
        try:
            rekordbox_dat = rekordbox_lookup(track) if rekordbox_lookup else None
        except Exception as exc:  # rbox raises its own types; fall through to the cache
            logger.warning("[ANLZ] Rekordbox lookup failed for %s: %s", track.get("id"), exc)
            rekordbox_dat = None
        if rekordbox_dat is not None:
            yield rekordbox_dat

        sidecar_dir = source.get_anlz_sidecar_dir(track)
        if sidecar_dir and sidecar_dir.exists():
            yield sidecar_dir / "ANLZ0000.DAT"

        audio_path_str = track.get("path")
        if not audio_path_str:
            return
        audio_path = Path(audio_path_str)
        if not _exists_safe(audio_path):
            return
        try:
            from . import anlz_sidecar

            generated = anlz_sidecar.write_companion_anlz(audio_path)
        except Exception as exc:  # analysis stack: librosa/madmom/numpy raise anything
            logger.debug("[ANLZ] generation failed for %s: %s", audio_path.name, exc)
            return
        if generated and generated.exists():
            yield generated / "ANLZ0000.DAT"

    # Back-compat shim — old `_copy_anlz_for` callers should switch to
    # `_generate_or_copy_anlz_for`. Kept while we transition the call sites.
    def _copy_anlz_for(self, track: dict, content_id: str, source) -> None:
        self._generate_or_copy_anlz_for(track, content_id, source)

    def _write_playlists(
        self,
        db,
        source,
        content_id_map: dict[str, str],
        playlist_filter: list[str] | None = None,
    ) -> None:
        """Walks playlist tree, creates folders / playlists, links tracks.

        rbox 0.1.7 caveat: `create_playlist_content(playlist_id, content_id,
        seq)` rejects str ids with TypeError ("'str' object cannot be
        interpreted as an integer"). Earlier code stored ids as str and the
        TypeError got silently swallowed — playlists shipped to USB but were
        empty on the CDJ. We now pass ints throughout.

        System playlists like "Import" are filtered out — see
        usb_manager.EXCLUDED_USB_PLAYLISTS.

        When `playlist_filter` is set, only those playlists (plus the folder
        ancestors needed to reach them in the tree) are emitted — keeps the
        CDJ menu clean when the user picks a subset to push.
        """
        from .usb_manager import _is_excluded_playlist

        playlists = [
            p for p in source.iter_playlists() if not _is_excluded_playlist(p.get("name", ""))
        ]

        # Prune to selected playlists + folder ancestors. We walk parent_id
        # chains so a deeply nested checked playlist still has its folders
        # written first (otherwise create_playlist would orphan it).
        if playlist_filter:
            keep = {str(p) for p in playlist_filter}
            by_id = {str(p["id"]): p for p in playlists}
            ancestors: set = set()
            for pid in list(keep):
                cur = by_id.get(pid)
                while cur:
                    parent = str(cur.get("parent_id") or "")
                    if not parent or parent.upper() == "ROOT":
                        break
                    if parent in ancestors or parent in keep:
                        break
                    ancestors.add(parent)
                    cur = by_id.get(parent)
            keep |= ancestors
            before = len(playlists)
            playlists = [p for p in playlists if str(p["id"]) in keep]
            logger.info(
                "[OneLibrary] Playlist filter: %d/%d playlists kept (incl. %d ancestor folders)",
                len(playlists),
                before,
                len(ancestors),
            )
        # Build parent → children map
        by_parent: dict[str, list[dict]] = {}
        for p in playlists:
            by_parent.setdefault(p["parent_id"], []).append(p)

        # ID-translation: source-pid → onelibrary-pid (kept as int)
        id_map: dict[str, int | None] = {"ROOT": None}

        def _emit(parent_src_id: str, parent_one_id: int | None):
            children = by_parent.get(parent_src_id, [])
            for seq, child in enumerate(children):
                try:
                    if child["type"] == "0":
                        obj = (
                            db.create_playlist_folder(child["name"], parent_one_id, seq)
                            if hasattr(db, "create_playlist_folder")
                            else db.create_playlist(child["name"], parent_one_id, seq)
                        )
                    else:
                        obj = db.create_playlist(child["name"], parent_one_id, seq)
                    one_id = int(getattr(obj, "id", 0)) or None
                    id_map[child["id"]] = one_id
                    # Link tracks (skip for folders/smart-without-materialised).
                    # Both ids MUST be int for rbox's create_playlist_content.
                    if child["type"] in ("1", "4") and one_id is not None:
                        linked = 0
                        for t_src_id in child["track_ids"]:
                            content_id_str = content_id_map.get(str(t_src_id))
                            if not content_id_str:
                                continue
                            try:
                                # seq = links made so far, not the source index:
                                # rbox rejects a gap ("Invalid sequence number"),
                                # and one track missing on the stick then emptied
                                # the rest of the playlist.
                                db.create_playlist_content(
                                    int(one_id),
                                    int(content_id_str),
                                    linked,
                                )
                                linked += 1
                            except Exception as e:
                                logger.warning(
                                    "[OneLibrary] playlist_content link failed "
                                    "(pl=%s,content=%s): %s",
                                    one_id,
                                    content_id_str,
                                    str(e),
                                )
                        logger.info(
                            "[OneLibrary] playlist '%s' linked %d/%d tracks",
                            child["name"],
                            linked,
                            len(child["track_ids"]),
                        )
                    _emit(child["id"], one_id)
                except Exception as e:
                    logger.warning(f"playlist '{child['name']}' skipped: {e}")

        _emit("ROOT", None)
