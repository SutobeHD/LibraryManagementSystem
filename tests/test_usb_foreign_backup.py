"""A library Rekordbox exported is copied on the stick before the first sync replaces it.

The sticks are folders under `tmp_path`. No Rekordbox export can be shipped with the
tests, so `_as_rekordbox` turns a stick of ours into one: `master_content_id` values the
template does not have, a cover no row of ours names, none of our own `.lms-*` files.
"""

from __future__ import annotations

import errno
import gc
import shutil
from collections import namedtuple
from pathlib import Path

import pytest

from app import usb_history
from tests.test_usb_history import (
    _db_path,
    _edit_rows,
    _final,
    _only_warning,
    _state,
    _sync,
    _without,
    first_syncs,
    no_analysis,
    onelib,
    synced,
)

FOREIGN_COVER = "Artwork/00009/a4242_m.jpg"
HELD = "This stick held a Rekordbox library. A copy is in PIONEER/.lms-backup-{}"


def _forget_us(stick: Path) -> None:
    pioneer = stick / "PIONEER"
    (pioneer / usb_history.STICK_TRACKS_NAME).unlink(missing_ok=True)
    (pioneer / "Artwork" / ".lms-artwork.json").unlink(missing_ok=True)


def _as_rekordbox(stick: Path, master_id: int = 90_001) -> None:
    _edit_rows(stick, master_content_id=master_id)
    _forget_us(stick)
    cover = stick / "PIONEER" / FOREIGN_COVER
    cover.parent.mkdir(parents=True, exist_ok=True)
    cover.write_bytes(b"cover %d" % master_id)
    (stick / "PIONEER" / "rekordbox.xml").write_bytes(b"<xml %d/>" % master_id)


def _tree(folder: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else None
        for p in folder.rglob("*")
    }


def _library(stick: Path) -> dict[str, bytes | None]:
    """What a backup must hold, with the paths it must have there."""
    return {
        name: data
        for name, data in _tree(stick / "PIONEER").items()
        if data is not None
        and (
            name.startswith("Artwork/")
            or name == "rekordbox.xml"
            or (name.startswith("rekordbox/export") and not name.endswith("-shm"))
        )
    }


def _files(folder: Path) -> dict[str, bytes | None]:
    return {name: data for name, data in _tree(folder).items() if data is not None}


def _backups(stick: Path) -> list[str]:
    return sorted(p.name for p in (stick / "PIONEER").glob(f"{usb_history.BACKUP_PREFIX}*"))


def _open_backup(stick: Path, name: str, scratch: Path) -> dict:
    """The backup's content, read the way a restore would leave it on a stick."""
    shutil.copytree(stick / "PIONEER" / name, scratch / "PIONEER")
    return _state(scratch)


# ─── foreign library: copied, said, readable ─────────────────────────────


def test_rekordbox_library_without_plays_is_copied_before_the_sync(onelib, tmp_path, synced):
    source, stick = synced(4, covers=True)
    _as_rekordbox(stick)
    before, old = _library(stick), _state(stick)
    assert {"rekordbox/exportLibrary.db", "rekordbox/export.pdb", "rekordbox/exportExt.pdb"} < set(
        before
    )

    assert _only_warning(_sync(stick, _without(onelib, source, "Track 0001"))) == HELD.format(1)

    assert _files(stick / "PIONEER" / ".lms-backup-1") == before
    assert not (stick / "PIONEER" / FOREIGN_COVER).exists()  # the sync did prune it
    assert "Track 0001" not in _state(stick)["ids"]
    assert _open_backup(stick, ".lms-backup-1", tmp_path / "restored") == old
    assert all((stick / row["path"].lstrip("/")).is_file() for row in old["rows"].values())

    _final(_sync(stick, source))  # our own library now: no second copy
    assert _backups(stick) == [".lms-backup-1"]


def test_frames_in_the_wal_file_are_part_of_the_copy(tmp_path, synced):
    import rbox

    source, stick = synced(4)
    _as_rekordbox(stick)
    db_file = _db_path(stick)
    db = rbox.OneLibrary(str(db_file))
    row = db.get_contents()[0]
    row.title = "Only in the wal"
    db.update_content(row)
    for ext in ("", "-wal"):  # as a stick pulled without a clean end leaves them
        shutil.copyfile(f"{db_file}{ext}", tmp_path / f"pulled{ext}")
    del db, row
    gc.collect()
    for ext in ("", "-wal"):
        shutil.copyfile(tmp_path / f"pulled{ext}", f"{db_file}{ext}")
    before = _library(stick)
    assert before["rekordbox/exportLibrary.db-wal"]

    assert _only_warning(_sync(stick, source)) == HELD.format(1)
    assert _files(stick / "PIONEER" / ".lms-backup-1") == before
    assert "Only in the wal" in _open_backup(stick, ".lms-backup-1", tmp_path / "r")["ids"]


def test_stick_with_export_pdb_only_is_copied(synced):
    source, stick = synced(4)
    _db_path(stick).unlink()
    _forget_us(stick)
    before = _library(stick)
    assert "rekordbox/exportLibrary.db" not in before and before["rekordbox/export.pdb"]

    assert _only_warning(_sync(stick, source)) == HELD.format(1)
    assert _files(stick / "PIONEER" / ".lms-backup-1") == before


def test_every_foreign_library_gets_its_own_backup(synced):
    source, stick = synced(4)
    _as_rekordbox(stick, 90_001)
    _sync(stick, source)
    first = _files(stick / "PIONEER" / ".lms-backup-1")
    _as_rekordbox(stick, 90_002)
    second = _library(stick)

    assert _only_warning(_sync(stick, source)) == HELD.format(2)
    assert _files(stick / "PIONEER" / ".lms-backup-1") == first
    assert _files(stick / "PIONEER" / ".lms-backup-2") == second


def test_unreadable_library_without_our_files_is_copied_not_moved(synced, monkeypatch):
    source, stick = synced(4)
    _forget_us(stick)
    damaged = _db_path(stick).read_bytes()[:9000]
    _db_path(stick).write_bytes(damaged)

    def unreadable(_path: Path):  # rbox retries for 30 s before it says this
        raise usb_history.StickDbUnreadable("malformed")

    monkeypatch.setattr(usb_history, "_master_ids", unreadable)
    monkeypatch.setattr(usb_history, "read_stick_history", unreadable)
    events = _sync(stick, source)
    held, plays = (e["message"] for e in events if e["stage"] == "warning")
    assert held == HELD.format(1)
    kept = "PIONEER/.lms-backup-1/rekordbox/exportLibrary.db"
    assert plays.endswith(kept) and (stick / kept).read_bytes() == damaged
    assert not list((stick / "PIONEER").glob(".lms-exportLibrary-old-*"))


# ─── our own stick ───────────────────────────────────────────────────────


@pytest.mark.parametrize("memory", ["whole", "deleted", "damaged"])
def test_our_own_stick_is_never_copied(synced, memory):
    source, stick = synced(4)
    if memory == "deleted":
        _forget_us(stick)
    elif memory == "damaged":
        (stick / "PIONEER" / usb_history.STICK_TRACKS_NAME).write_bytes(b"{")
    _final(_sync(stick, source))
    _final(_sync(stick, source))
    assert _backups(stick) == []


def test_our_stick_without_its_database_is_not_foreign(synced):
    source, stick = synced(4)
    _db_path(stick).unlink()
    _final(_sync(stick, source))
    assert _backups(stick) == []


# ─── no backup, no sync ──────────────────────────────────────────────────


def _refused(events: list[dict]) -> str:
    assert [e["stage"] for e in events if e["stage"] != "preparing"] == ["error"]
    assert "could not be backed up" in events[-1]["message"]
    return events[-1]["message"]


def test_failed_copy_stops_the_sync_and_leaves_the_stick_as_it_was(synced, monkeypatch):
    source, stick = synced(4)
    _as_rekordbox(stick)
    before = _tree(stick)
    copy2, done = shutil.copy2, []

    def full_after_two(src, dst, **kwargs):
        if len(done) == 2:
            Path(dst).write_bytes(b"half")
            raise OSError(errno.ENOSPC, "No space left on device")
        done.append(src)
        return copy2(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(usb_history.shutil, "copy2", full_after_two)
        assert "No space left on device" in _refused(_sync(stick, source))
    assert len(done) == 2
    assert _tree(stick) == before

    assert _only_warning(_sync(stick, source)) == HELD.format(1)  # with space it goes on


def test_too_little_free_space_is_told_before_the_first_byte(synced, monkeypatch):
    source, stick = synced(4)
    _as_rekordbox(stick)
    before = _tree(stick)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(usb_history.shutil, "disk_usage", lambda _p: usage(10**9, 10**9, 10**6))
    monkeypatch.setattr(usb_history.shutil, "copy2", lambda *_a, **_k: pytest.fail("copied"))
    assert "the stick has 1 MB" in _refused(_sync(stick, source))
    assert _tree(stick) == before


# ─── back_up alone ───────────────────────────────────────────────────────


def test_half_copy_of_a_killed_sync_goes_numbers_are_not_reused(tmp_path):
    (tmp_path / "rekordbox").mkdir()
    (tmp_path / "rekordbox" / "export.pdb").write_bytes(b"pdb")
    (tmp_path / ".lms-backup-3").mkdir()  # 1 and 2 deleted by the user
    half = tmp_path / ".lms-backup-4.part"
    half.mkdir()
    (half / "rest").write_bytes(b"x")

    assert usb_history.back_up(tmp_path) == ".lms-backup-4"
    assert _files(tmp_path / ".lms-backup-4") == {"rekordbox/export.pdb": b"pdb"}
    assert not half.exists()
