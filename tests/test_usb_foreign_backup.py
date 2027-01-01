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

rbox = pytest.importorskip("rbox")

from app import usb_one_library  # noqa: E402
from app.usb_manager import UsbSyncEngine  # noqa: E402
from app.usb_one_library import (  # noqa: E402
    FolderNames,
    OneLibraryUsbWriter,
    relocate_audio_files,
)
from tests.test_usb_case_folders import _sync as _engine_sync  # noqa: E402
from tests.test_usb_case_folders import env  # noqa: E402
from tests.test_usb_history import (  # noqa: E402
    _db_path,
    _edit_rows,
    _final,
    _only_warning,
    _played,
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


def _copied(stick: Path, number: int) -> dict[str, bytes | None]:
    """The library files in a backup, without our own list of the audio files."""
    files = _files(stick / "PIONEER" / f"{usb_history.BACKUP_PREFIX}{number}")
    assert files.pop(usb_history.AUDIO_LIST_NAME)
    return files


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

    assert _copied(stick, 1) == before
    assert not (stick / "PIONEER" / FOREIGN_COVER).exists()  # the sync did prune it
    assert "Track 0001" not in _state(stick)["ids"]
    assert _open_backup(stick, ".lms-backup-1", tmp_path / "restored") == old
    assert all((stick / row["path"].lstrip("/")).is_file() for row in old["rows"].values())

    _final(_sync(stick, source))  # our own library now: no second copy
    assert _backups(stick) == [".lms-backup-1"]


def test_frames_in_the_wal_file_are_part_of_the_copy(tmp_path, synced):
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
    assert _copied(stick, 1) == before
    assert "Only in the wal" in _open_backup(stick, ".lms-backup-1", tmp_path / "r")["ids"]


def test_stick_with_export_pdb_only_is_copied(synced):
    source, stick = synced(4)
    _db_path(stick).unlink()
    _forget_us(stick)
    before = _library(stick)
    assert "rekordbox/exportLibrary.db" not in before and before["rekordbox/export.pdb"]

    assert _only_warning(_sync(stick, source)) == HELD.format(1)
    assert _copied(stick, 1) == before


def test_every_foreign_library_gets_its_own_backup(synced):
    source, stick = synced(4)
    _as_rekordbox(stick, 90_001)
    _sync(stick, source)
    first = _copied(stick, 1)
    _as_rekordbox(stick, 90_002)
    second = _library(stick)

    assert _only_warning(_sync(stick, source)) == HELD.format(2)
    assert _copied(stick, 1) == first
    assert _copied(stick, 2) == second


def test_unreadable_library_without_our_files_is_copied_not_moved(synced, monkeypatch):
    source, stick = synced(4)
    _forget_us(stick)
    damaged = _db_path(stick).read_bytes()[:9000]
    _db_path(stick).write_bytes(damaged)

    def unreadable(_path: Path):  # rbox retries for 30 s before it says this
        raise usb_history.StickDbUnreadable("malformed")

    monkeypatch.setattr(usb_history, "_origin_rows", unreadable)
    monkeypatch.setattr(  # a second read would wait another 30 s
        usb_history, "read_stick_history", lambda _p: pytest.fail("read again")
    )
    events = _sync(stick, source)
    held, plays = (e["message"] for e in events if e["stage"] == "warning")
    assert held == HELD.format(1)
    kept = "PIONEER/.lms-backup-1/rekordbox/exportLibrary.db"
    assert plays.endswith(kept) and (stick / kept).read_bytes() == damaged
    assert not list((stick / "PIONEER").glob(".lms-exportLibrary-old-*"))


def _edit_each(stick: Path, change) -> None:
    db = rbox.OneLibrary(str(_db_path(stick)))
    try:
        for row in db.get_contents():
            change(row)
            db.update_content(row)
    finally:
        del db
        gc.collect()


def _rekordbox_anlz(row) -> None:
    row.analysis_data_file_path = f"/PIONEER/USBANLZ/P018/{0x21E98 + row.id:08X}/ANLZ0000.DAT"


def _no_anlz(row) -> None:
    row.analysis_data_file_path = ""


@pytest.mark.parametrize("anlz", [_rekordbox_anlz, _no_anlz])
def test_rekordbox_library_with_only_template_ids_is_copied(synced, anlz):
    """The template's ids are real tracks: a Rekordbox stick can hold just those."""
    source, stick = synced(4)
    _edit_each(stick, anlz)
    _forget_us(stick)
    before = _library(stick)

    assert _only_warning(_sync(stick, source)) == HELD.format(1)
    assert _copied(stick, 1) == before


# ─── the audio a backup names stays where it is ──────────────────────────


def _other_folders(stick: Path) -> list[str]:
    """Move the audio to Contents/<artist>/Some Album/, rows included, as another
    program lays it out; the paths."""
    paths = []

    def move(row) -> None:
        old = stick / row.path.lstrip("/")
        new = old.parent.parent / "Some Album" / old.name
        new.parent.mkdir(exist_ok=True)
        old.rename(new)
        if not any(old.parent.iterdir()):
            old.parent.rmdir()
        row.path = "/" + new.relative_to(stick).as_posix()
        paths.append(row.path)

    _edit_each(stick, move)
    return paths


def _audio(stick: Path) -> dict[str, bytes | None]:
    return {f"/Contents/{name}": data for name, data in _files(stick / "Contents").items()}


def _paths(stick: Path) -> list[str]:
    return sorted(row["path"] for row in _state(stick)["rows"].values())


@pytest.mark.parametrize("audio_list", ["whole", "damaged"])
def test_every_path_in_the_backup_still_plays_after_later_syncs(synced, tmp_path, audio_list):
    source, stick = synced(4)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    audio = _audio(stick)
    assert sorted(audio) == sorted(paths)

    assert _only_warning(_sync(stick, source)) == HELD.format(1)
    assert _audio(stick) == audio  # nothing moved, nothing stored twice
    if audio_list == "damaged":
        (stick / "PIONEER" / ".lms-backup-1" / usb_history.AUDIO_LIST_NAME).write_bytes(b"{")
    _final(_sync(stick, source))
    assert _audio(stick) == audio
    assert _paths(stick) == sorted(paths)  # our database uses the files there
    old = _open_backup(stick, ".lms-backup-1", tmp_path / "restored")
    assert sorted(row["path"] for row in old["rows"].values()) == sorted(paths)


def test_a_file_already_copied_to_our_folder_does_not_cost_the_old_one(synced):
    source, stick = synced(4)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    _sync(stick, source)
    track = source.tracks[0]
    ours = stick / "Contents" / track["artist"] / track["title"] / Path(track["path"]).name
    ours.parent.mkdir(parents=True)
    shutil.copy2(track["path"], ours)

    _final(_sync(stick, source))
    assert set(paths) < set(_audio(stick))
    assert "/" + ours.relative_to(stick).as_posix() in _paths(stick)


def test_an_edited_file_goes_to_our_folder_next_to_the_old_one(synced):
    source, stick = synced(4)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    _sync(stick, source)
    audio = _audio(stick)
    with open(source.tracks[0]["path"], "ab") as f:
        f.write(b"new tag")

    _final(_sync(stick, source))
    now = _audio(stick)
    assert {name: now[name] for name in paths} == audio
    assert len(now) == len(audio) + 1


def test_without_the_backup_folder_the_files_move_again(synced):
    source, stick = synced(4)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    _sync(stick, source)
    shutil.rmtree(stick / "PIONEER" / ".lms-backup-1")

    _final(_sync(stick, source))
    assert not set(paths) & set(_audio(stick))
    assert _paths(stick) == sorted(_audio(stick))


def test_plays_recorded_after_the_backup_stay_with_their_track(synced, monkeypatch):
    source, stick = synced(4)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    _sync(stick, source)
    before = _state(stick)["ids"]
    _played(monkeypatch, {"Track 0002": 3})

    final = _final(_sync(stick, source))
    assert (final["history"]["kept"], final["history"]["dropped"]) == (3, 0)
    assert _state(stick)["ids"] == before
    assert _paths(stick) == sorted(paths)


def test_both_writers_of_one_sync_use_the_files_where_they_are(env):
    stick = env["stick"]
    _engine_sync(env)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    audio = _audio(stick)
    for _ in range(2):
        _engine_sync(env)
        assert _audio(stick) == audio
        assert _paths(stick) == sorted(paths)
        xml = (stick / "PIONEER" / "rekordbox.xml").read_text(encoding="utf-8")
        assert xml.count("Some%20Album") + xml.count("Some Album") >= len(paths)
    assert _backups(stick) == [".lms-backup-1"]


def _hold(stick: Path, *files: str) -> FolderNames:
    names = FolderNames(stick / "Contents")
    for name in files:
        path = stick / "Contents" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio")
    names.hold(frozenset(usb_history.path_key(name) for name in files))
    return names


def test_a_held_folder_keeps_its_spelling(tmp_path):
    names = _hold(tmp_path, "boys noize/X/x.mp3")
    dest = tmp_path / "Contents" / "Boys Noize" / "X" / "x.mp3"
    names.settle([dest])
    assert str(names.apply(dest)) == str(tmp_path / "Contents" / "boys noize" / "X" / "x.mp3")


def test_a_held_file_is_not_shared_by_two_tracks_of_one_destination(tmp_path):
    """The copy of the second track would overwrite it."""
    names = _hold(tmp_path, "A/Album/x.mp3")
    src = tmp_path / "x.mp3"
    src.write_bytes(b"audio")
    dest = tmp_path / "Contents" / "A" / "T" / "x.mp3"
    for tracks, path in ((2, dest), (1, tmp_path / "Contents" / "A" / "Album" / "x.mp3")):
        report = relocate_audio_files(tmp_path, [(src, dest)] * tracks, names=names)
        assert report["skipped"] == tracks and not report["errors"]
        assert names.apply(dest) == path
    assert (tmp_path / "Contents" / "A" / "Album" / "x.mp3").is_file()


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


def _both_formats(env: dict, scope: str) -> list[dict]:
    engine = UsbSyncEngine(str(env["tmp"] / "library.xml"), str(env["stick"]), "FAT32")
    profile = {"device_id": "d", "drive": str(env["stick"])}
    if scope == "collection":
        return list(engine.sync_collection(profile))
    return list(engine.sync_playlists(profile, ["p"]))


@pytest.mark.parametrize("scope", ["collection", "playlists"])
def test_failed_copy_stops_the_xml_step_too(env, monkeypatch, scope):
    """It would replace rekordbox.xml and move the audio the stick's database names."""
    stick = env["stick"]
    _engine_sync(env)
    _other_folders(stick)
    _as_rekordbox(stick)
    before = _library(stick) | _audio(stick)

    def full(_pioneer: Path) -> str:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(usb_history, "back_up", full)
    events = _both_formats(env, scope)
    assert events[-1]["stage"] == "error"
    assert "could not be backed up" in events[-1]["message"]
    assert not [e for e in events if e["message"].startswith("Legacy: ")]
    assert _library(stick) | _audio(stick) == before


def _crash(*_a, **_k):
    raise RuntimeError("boom")


#: How the OneLibrary step can end before it knows whose library the stick holds.
EARLY_ENDS = {
    "in use": (usb_one_library, "_stick_file_in_use", lambda _p: True),
    "boom": (usb_history, "foreign_library", _crash),
    "could not be checked": (OneLibraryUsbWriter, "TEMPLATE_DB", Path("no-template.db")),
}


@pytest.mark.parametrize("scope", ["collection", "playlists"])
@pytest.mark.parametrize("reason", EARLY_ENDS)
def test_no_xml_step_before_the_origin_is_known(env, monkeypatch, tmp_path, scope, reason):
    stick = env["stick"]
    _engine_sync(env)
    paths = _other_folders(stick)
    _as_rekordbox(stick)
    before = _library(stick) | _audio(stick)

    with monkeypatch.context() as patch:
        patch.setattr(*EARLY_ENDS[reason])
        events = _both_formats(env, scope)
    assert events[-1]["stage"] == "error" and reason in events[-1]["message"]
    assert not [e for e in events if e["message"].startswith("Legacy: ")]
    assert _library(stick) | _audio(stick) == before
    assert _backups(stick) == []

    assert _both_formats(env, scope)[-1]["stage"] == "complete"
    old = _open_backup(stick, ".lms-backup-1", tmp_path / "restored")
    assert sorted(row["path"] for row in old["rows"].values()) == sorted(paths)
    assert all((stick / path.lstrip("/")).is_file() for path in paths)


def test_missing_template_still_writes_the_xml_of_a_stick_without_a_library(env, monkeypatch):
    monkeypatch.setattr(OneLibraryUsbWriter, "TEMPLATE_DB", Path("no-template.db"))
    assert _both_formats(env, "collection")[-1]["stage"] == "complete"
    assert (env["stick"] / "PIONEER" / "rekordbox.xml").is_file()


# ─── back_up alone ───────────────────────────────────────────────────────


def test_half_copy_of_a_killed_sync_goes_numbers_are_not_reused(tmp_path):
    (tmp_path / "rekordbox").mkdir()
    (tmp_path / "rekordbox" / "export.pdb").write_bytes(b"pdb")
    (tmp_path / ".lms-backup-3").mkdir()  # 1 and 2 deleted by the user
    half = tmp_path / ".lms-backup-4.part"
    half.mkdir()
    (half / "rest").write_bytes(b"x")

    assert usb_history.back_up(tmp_path) == ".lms-backup-4"
    assert _files(tmp_path / ".lms-backup-4") == {
        "rekordbox/export.pdb": b"pdb",
        usb_history.AUDIO_LIST_NAME: b'{"files": []}',
    }
    assert not half.exists()
