"""The writer of smart playlists (app/smart_list_store.py), against a stand-in for rbox.

T15-T24 of docs/research/implement/inprogress_smart-playlists-rekordbox-format.md. The
stand-in does what rbox 0.1.7 did in measurements on a copy of a real library: insert at a
number shifts the rest, a delete renumbers without gaps, each write also changes
``masterPlaylists6.xml``. All names and rules are made up.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import IO

import pytest

from app import phrase_db_writer, smart_list_store, usb_manager
from app.live_database import LiveRekordboxDB
from app.smart_list_rules import SmartRule, make_condition, parse, serialize
from app.usb_manager import UsbProfileManager

RULE = SmartRule(conditions=(make_condition("genre", 1, "Testgenre"),))
NEW_RULE = SmartRule(
    conditions=(make_condition("bpm", 5, "120", "130"), make_condition("name", 8, "Geheimwort"))
)
WRITES = ("create_playlist_node", "delete_playlist", "move_playlist", "update_smart_list")


class FakeRbox:
    """Rows in memory, written to ``master.db`` as JSON, nodes in the XML."""

    def __init__(self, folder: Path) -> None:
        self.db_file = folder / "master.db"
        self.xml_file = folder / "masterPlaylists6.xml"
        self.rows: dict[str, SimpleNamespace] = {}
        self.calls: list[tuple] = []
        self.next_id = 900
        self.xml_path: str | None = str(self.xml_file)
        #: op -> "before" (nothing done) or "after" (done, then an error)
        self.fail: dict[str, str] = {}
        #: run in front of a write: (op, id)
        self.hook: Callable[[str, str], None] = lambda op, pid: None

    def add(self, pid: str, name: str, attribute: int, seq: int, parent: str = "root") -> None:
        self.rows[pid] = SimpleNamespace(
            id=pid,
            name=name,
            attribute=SimpleNamespace(value=attribute),
            parent_id=parent,
            seq=seq,
            image_path=f"/img/{pid}" if attribute == 4 else None,
            smart_list=serialize(RULE, pid) if attribute == 4 else None,
            uuid=f"u-{pid}",
        )
        self._save()

    def _save(self) -> None:
        rows = [{**vars(r), "attribute": r.attribute.value} for r in self.rows.values()]
        self.db_file.write_text(json.dumps(rows), encoding="utf-8")
        root = ET.Element("MASTER_PLAYLIST")
        nodes = ET.SubElement(root, "PLAYLISTS")
        for r in self.rows.values():
            parent = "0" if r.parent_id == "root" else f"{int(r.parent_id):X}"
            ET.SubElement(
                nodes,
                "NODE",
                Id=f"{int(r.id):X}",
                ParentId=parent,
                Attribute=str(r.attribute.value),
            )
        ET.ElementTree(root).write(self.xml_file)

    def _write(self, op: str, pid: str, do: Callable[[], object]) -> object:
        self.hook(op, pid)
        if self.fail.get(op) == "before":
            raise RuntimeError("database is locked")
        result = do()
        self._save()
        if self.fail.get(op) == "after":
            raise RuntimeError("disk I/O error")
        return result

    def _siblings(self, parent: str, but: str = "") -> list[SimpleNamespace]:
        rows = [r for r in self.rows.values() if r.parent_id == parent and r.id != but]
        return sorted(rows, key=lambda r: r.seq)

    @staticmethod
    def _copy(row: SimpleNamespace | None) -> SimpleNamespace | None:
        """rbox hands out copies: a row read earlier does not follow later writes."""
        return SimpleNamespace(**vars(row)) if row else None

    def create_playlist_node(self, *args: object) -> object:
        self.calls.append(("create_playlist_node", *args))
        name, attribute, parent, seq, image, text = args
        pid = str(self.next_id)

        def do() -> object:
            self.next_id += 1
            siblings = self._siblings(parent)
            number = seq if seq is not None else len(siblings) + 1
            if not 1 <= number <= len(siblings) + 1:
                raise RuntimeError("Invalid sequence number")
            for row in siblings:
                if row.seq >= number:
                    row.seq += 1
            self.add(pid, name, attribute, number, parent)
            self.rows[pid].image_path = image
            self.rows[pid].smart_list = text
            return self._copy(self.rows[pid])

        return self._write("create_playlist_node", pid, do)

    def delete_playlist(self, pid: str) -> None:
        self.calls.append(("delete_playlist", pid))

        def do() -> None:
            row = self.rows.pop(pid)
            for number, other in enumerate(self._siblings(row.parent_id), 1):
                other.seq = number

        self._write("delete_playlist", pid, do)

    def move_playlist(self, pid: str, seq: int) -> None:
        self.calls.append(("move_playlist", pid, seq))

        def do() -> None:
            row = self.rows[pid]
            order = self._siblings(row.parent_id, but=pid)
            order.insert(seq - 1, row)
            for number, other in enumerate(order, 1):
                other.seq = number

        self._write("move_playlist", pid, do)

    def get_playlist_by_id(self, pid: str) -> object:
        return self._copy(self.rows.get(pid))

    def get_playlist_children(self, parent: str) -> list:
        return [self._copy(r) for r in self._siblings(parent)]

    def get_playlists(self) -> list:
        return [self._copy(r) for r in self.rows.values()]

    def playlist_xml_path(self) -> str | None:
        return self.xml_path

    @property
    def written(self) -> list[str]:
        return [call[0] for call in self.calls if call[0] in WRITES]

    def order(self, parent: str = "root") -> list[str]:
        return [r.name for r in self._siblings(parent)]


@pytest.fixture
def rekordbox(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """``running`` answers the one check the store asks."""
    state = {"running": False}
    monkeypatch.setattr(phrase_db_writer, "_rekordbox_running", lambda: state["running"])
    return state


@pytest.fixture
def live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rekordbox: dict[str, bool]
) -> LiveRekordboxDB:
    """Three lists and a folder on the top level, two smart lists in the folder."""
    monkeypatch.setattr(usb_manager, "PROFILES_FILE", tmp_path / "usb_profiles.json")
    monkeypatch.setattr(smart_list_store, "_session_backups", {})
    folder = tmp_path / "rekordbox"
    folder.mkdir()
    fake = FakeRbox(folder)
    fake.add("11", "Liste A", 0, 1)
    fake.add("12", "Klug B", 4, 2)
    fake.add("13", "Liste C", 0, 3)
    fake.add("20", "Ordner", 1, 4)
    fake.add("21", "Klug X", 4, 1, "20")
    fake.add("22", "Klug Y", 4, 2, "20")
    db = LiveRekordboxDB(str(folder / "master.db"))
    db._local.conn = fake
    db._refresh_playlist_nodes()
    return db


def _files(live: LiveRekordboxDB) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in live.db_path.parent.iterdir()}


def _backup_names(live: LiveRekordboxDB) -> list[str]:
    return sorted(p.name for p in live.db_path.parent.glob("*.smartbak-*"))


def _state(live: LiveRekordboxDB) -> tuple[str, list[str]]:
    """Rows and XML nodes, without the order a rewrite may change."""
    rows = sorted(json.loads(live.db_path.read_text(encoding="utf-8")), key=lambda r: r["id"])
    nodes = ET.parse(live.db.xml_file).iter("NODE")
    return json.dumps(rows), sorted(str(n.attrib) for n in nodes)


# T15


@pytest.mark.parametrize(("parent", "stored"), [(None, "root"), ("ROOT", "root"), ("20", "20")])
def test_create_writes_attribute_4(live, parent, stored) -> None:
    node = smart_list_store.create(live, "Neu", parent, RULE)

    text = serialize(RULE, 0)
    assert live.db.calls == [("create_playlist_node", "Neu", 4, stored, None, None, text)]
    assert node["ID"] == "900" and node["Name"] == "Neu" and node["Type"] == "4"
    assert parse(node["smart_list"]) == RULE
    assert live.db.order(stored)[-1] == "Neu"
    assert "900" in {n["ID"] for n in live.playlists}
    # A smart list has no track rows.
    assert not hasattr(live.db, "create_playlist_song")


@pytest.mark.parametrize("parent", ["777", "11", "12"])
def test_create_refuses_a_parent_that_is_no_folder(live, parent) -> None:
    before = _files(live)
    with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
        smart_list_store.create(live, "Neu", parent, RULE)
    assert err.value.reason == "bad_parent"
    assert live.db.calls == [] and _files(live) == before


@pytest.mark.parametrize("when", ["before", "after"])
def test_create_failure_leaves_nothing_behind(live, when) -> None:
    before = _state(live)
    live.db.fail["create_playlist_node"] = when
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.create(live, "Neu", None, RULE)
    assert err.value.outcome == "unchanged" and err.value.new_id is None
    assert _state(live) == before


# T16


@pytest.mark.parametrize(
    ("pid", "parent", "order"),
    [
        ("12", "root", ["Liste A", "Klug B", "Liste C", "Ordner"]),
        ("21", "20", ["Klug X", "Klug Y"]),
        ("22", "20", ["Klug X", "Klug Y"]),
    ],
)
def test_replace_order(live, pid, parent, order) -> None:
    old = live.db.get_playlist_by_id(pid)
    live.playlists_tracks[pid] = ["t"]
    result = smart_list_store.replace(live, pid, NEW_RULE)

    text = serialize(NEW_RULE, 0)
    # The new list is written and read back before the old one goes.
    assert live.db.calls == [
        ("create_playlist_node", old.name, 4, parent, old.seq, f"/img/{pid}", text),
        ("delete_playlist", pid),
    ]
    assert result == smart_list_store.ReplaceResult("900", pid, True, 0)
    assert live.db.order(parent) == order
    assert pid not in live.db.rows and pid not in live.playlists_tracks
    assert parse(live.db.rows["900"].smart_list) == NEW_RULE
    ids = {n["ID"] for n in live.playlists}
    assert "900" in ids and pid not in ids


@pytest.mark.parametrize(
    ("numbers", "moves"), [((1, 4, 6, 9), 0), ((6, 9, 10, 11), 1), ((0, 1, 2, 3), 0)]
)
def test_replace_keeps_the_place_among_numbers_with_gaps(live, numbers, moves) -> None:
    for pid, number in zip(("11", "12", "13", "20"), numbers, strict=True):
        live.db.rows[pid].seq = number
    smart_list_store.replace(live, "12", NEW_RULE)
    assert live.db.order() == ["Liste A", "Klug B", "Liste C", "Ordner"]
    assert live.db.written.count("move_playlist") == moves


# T17


@pytest.mark.parametrize(
    ("op", "when"),
    [
        ("create_playlist_node", "before"),
        ("create_playlist_node", "after"),
        ("delete_playlist", "before"),
    ],
)
def test_replace_rollback(live, op, when) -> None:
    before = _state(live)
    live.db.fail[op] = when

    def only_the_old_list(name: str, pid: str) -> None:
        if name == "delete_playlist" and pid == "900":
            live.db.fail.clear()

    live.db.hook = only_the_old_list
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "unchanged" and err.value.new_id is None
    assert Path(err.value.backups[0]).name in str(err.value)
    assert _state(live) == before
    assert "12" in {n["ID"] for n in live.playlists}


@pytest.mark.parametrize("field", [0, 5])
def test_replace_reads_the_new_list_back_before_the_delete(live, monkeypatch, field) -> None:
    """A row that differs from what was sent counts as a failed write."""
    before = _state(live)
    real = live.db.create_playlist_node

    def altered(*args: object) -> object:
        return real(*args[:field], "Anders", *args[field + 1 :])

    monkeypatch.setattr(live.db, "create_playlist_node", altered)
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "unchanged"
    assert ("delete_playlist", "12") not in live.db.calls
    assert _state(live) == before


def test_replace_says_when_the_new_list_could_not_be_removed(live) -> None:
    live.db.fail["delete_playlist"] = "before"
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "duplicate" and err.value.new_id == "900"
    assert "900" in str(err.value)
    assert {"12", "900"} <= set(live.db.rows)


def test_replace_delete_that_reports_an_error_but_happened(live) -> None:
    """The old row is gone: the new list is the only one left and must stay."""
    live.db.fail["delete_playlist"] = "after"
    result = smart_list_store.replace(live, "12", NEW_RULE)
    assert result.new_id == "900" and "12" not in live.db.rows
    assert live.db.order() == ["Liste A", "Klug B", "Liste C", "Ordner"]
    assert live.db.calls[-1] == ("delete_playlist", "12")


def test_replace_never_deletes_the_new_list_when_the_old_one_is_gone(live, monkeypatch) -> None:
    """The database stops answering for one list right after the delete."""
    real = live.db.get_playlist_by_id

    def silent(pid: str) -> object:
        if pid == "12" and ("delete_playlist", "12") in live.db.calls:
            raise RuntimeError("database is locked")
        return real(pid)

    monkeypatch.setattr(live.db, "get_playlist_by_id", silent)
    live.db.fail["delete_playlist"] = "after"
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "unknown" and err.value.new_id == "900"
    assert "900" in live.db.rows and "900" in str(err.value)


def test_replace_failed_create_while_the_old_list_disappears(live) -> None:
    """There is no new list to go on with, so the answer is an error the caller knows."""
    live.db.hook = lambda op, pid: live.db.rows.pop("12", None)
    live.db.fail["create_playlist_node"] = "before"
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "unknown" and err.value.new_id is None
    assert live.db.written == ["create_playlist_node"]


def test_replace_failed_move_keeps_the_saved_list(live) -> None:
    for pid, number in zip(("11", "12", "13", "20"), (6, 9, 10, 11), strict=True):
        live.db.rows[pid].seq = number
    UsbProfileManager._save_all({"profiles": {"d": {"sync_playlists": ["12"]}}})
    live.db.fail["move_playlist"] = "before"
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "replaced" and err.value.new_id == "900"
    assert parse(live.db.rows["900"].smart_list) == NEW_RULE and "12" not in live.db.rows
    assert UsbProfileManager._load_all()["profiles"]["d"]["sync_playlists"] == ["900"]


# T18


@pytest.mark.parametrize("answers", [[True], [False, True]])
def test_rekordbox_started_mid_request(live, monkeypatch, answers) -> None:
    """Refused at the first check, and at the one after the backup."""
    for action in (
        lambda: smart_list_store.create(live, "Neu", None, RULE),
        lambda: smart_list_store.replace(live, "12", NEW_RULE),
    ):
        left = iter(answers)
        monkeypatch.setattr(phrase_db_writer, "_rekordbox_running", lambda left=left: next(left))
        with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
            action()
        assert err.value.reason == "rekordbox_running"
    assert live.db.calls == []


# T19


@pytest.mark.parametrize("case", ["none", "gone", "broken", "read_only"])
def test_missing_playlist_xml_refused(live, monkeypatch, case) -> None:
    xml = live.db.xml_file
    if case == "none":
        live.db.xml_path = None
    elif case == "gone":
        xml.unlink()
    elif case == "broken":
        xml.write_text("<MASTER_PLAYLIST>", encoding="utf-8")
    else:
        # No chmod: root may write to a read-only file.
        real = Path.open

        def deny(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
            if self == xml and "+" in mode:
                raise PermissionError(13, "Permission denied")
            return real(self, mode, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny)
    for action in (
        lambda: smart_list_store.create(live, "Neu", None, RULE),
        lambda: smart_list_store.replace(live, "12", NEW_RULE),
    ):
        with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
            action()
        assert err.value.reason == ("xml_missing" if case in ("none", "gone") else "xml_unusable")
    assert live.db.calls == [] and _backup_names(live) == []


# T20


def test_backup_once_per_session(live, monkeypatch) -> None:
    before = {name: data for name, data in _files(live).items() if "smartbak" not in name}
    for number in range(6):
        for name in before:
            old = live.db_path.parent / f"{name}.smartbak-2020010{number + 1}-000000"
            old.write_text("old", encoding="utf-8")

    smart_list_store.create(live, "Neu", None, RULE)
    first = _backup_names(live)
    assert len(first) == 5 * len(before)
    smart_list_store.replace(live, "12", NEW_RULE)
    assert _backup_names(live) == first

    changed = _files(live)
    assert all(changed[name] != data for name, data in before.items())
    phrase_db_writer.restore_master_db(str(live.db_path), marker=smart_list_store.BACKUP_MARKER)
    after = _files(live)
    assert {name: after[name] for name in before} == before


def test_backup_is_made_again_when_the_set_was_deleted(live) -> None:
    smart_list_store.create(live, "Neu", None, RULE)
    for name in _backup_names(live):
        (live.db_path.parent / name).unlink()
    smart_list_store.create(live, "Neu 2", None, RULE)
    assert len(_backup_names(live)) == 2


def test_old_backups_that_cannot_be_removed_do_not_stop_the_write(live, monkeypatch) -> None:
    tried = []

    def held(*_args: object, **_kwargs: object) -> None:
        tried.append(1)
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(phrase_db_writer, "prune_backup_sets", held)
    assert smart_list_store.replace(live, "12", NEW_RULE).new_id == "900"
    first = _backup_names(live)
    smart_list_store.create(live, "Neu", None, RULE)
    assert len(first) == 2 and _backup_names(live) == first and tried == [1]


@pytest.mark.parametrize("read", ["get_playlist_by_id", "get_playlist_children"])
@pytest.mark.parametrize("write", ["create", "replace"])
def test_read_error_before_the_write_is_a_refusal(live, monkeypatch, write, read) -> None:
    def locked(*_args: object) -> object:
        raise RuntimeError("database is locked")

    before = _files(live)
    monkeypatch.setattr(live.db, read, locked)
    with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
        if write == "create":
            smart_list_store.create(live, "Neu", "20", RULE)
        else:
            smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.reason == "library_unreadable" and "nothing was changed" in str(err.value)
    after = _files(live)
    assert live.db.written == [] and {name: after[name] for name in before} == before


def test_backup_failure_writes_nothing(live, monkeypatch) -> None:
    def full(*_args: object, **_kwargs: object) -> list[str]:
        raise OSError(28, "No space left on device")

    before = _files(live)
    monkeypatch.setattr(phrase_db_writer, "backup_master_db", full)
    with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.reason == "backup_failed"
    assert live.db.calls == [] and _files(live) == before


# T21


@pytest.mark.parametrize(
    ("pid", "reason"), [("11", "not_smart"), ("20", "not_smart"), ("777", "unknown_list")]
)
def test_replace_refuses_non_smart_and_unknown(live, pid, reason) -> None:
    before = _files(live)
    with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
        smart_list_store.replace(live, pid, NEW_RULE)
    assert err.value.reason == reason
    assert live.db.calls == [] and _files(live) == before


def test_rule_that_cannot_be_written_is_refused(live) -> None:
    unknown = SmartRule(logical=9, conditions=RULE.conditions)
    with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
        smart_list_store.replace(live, "12", unknown)
    assert err.value.reason == "invalid_rule"
    assert live.db.calls == [] and _backup_names(live) == []


# T22


def test_replace_remaps_usb_profiles(live) -> None:
    profiles = {
        "a": {"label": "A", "sync_playlists": ["11", "12", "13"]},
        "b": {"label": "B", "sync_playlists": [12, "120"]},
        "c": {"label": "C", "sync_playlists": ["13"]},
        "d": {"label": "D", "sync_playlists": None},
        "e": {"label": "E"},
    }
    UsbProfileManager._save_all({"profiles": profiles})
    assert smart_list_store.replace(live, "12", NEW_RULE).profiles_remapped == 2
    stored = UsbProfileManager._load_all()["profiles"]
    assert stored["a"] == {"label": "A", "sync_playlists": ["11", "900", "13"]}
    assert stored["b"] == {"label": "B", "sync_playlists": ["900", "120"]}
    assert {k: stored[k] for k in "cde"} == {k: profiles[k] for k in "cde"}


def test_remap_without_a_match_does_not_write(live) -> None:
    assert UsbProfileManager.remap_playlist_id("12", "900") == 0
    assert not usb_manager.PROFILES_FILE.exists()


def test_replace_reports_profiles_that_could_not_be_saved(live, monkeypatch) -> None:
    def denied(old_id: str, new_id: str) -> int:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(UsbProfileManager, "remap_playlist_id", denied)
    result = smart_list_store.replace(live, "12", NEW_RULE)
    assert result.profiles_remapped is None and "900" in live.db.rows


@pytest.mark.parametrize("error", ["held", "torn"])
def test_replace_reports_profiles_that_could_not_be_read(live, monkeypatch, error) -> None:
    """An unreadable file is not "no profile names the list" (0)."""
    file = usb_manager.PROFILES_FILE
    UsbProfileManager._save_all({"profiles": {"a": {"sync_playlists": ["12"]}}})
    if error == "torn":
        file.write_text(file.read_text(encoding="utf-8")[:20], encoding="utf-8")
    else:
        read_text = Path.read_text

        def held(self: Path, *args: object, **kwargs: object) -> str:
            if self == file:
                raise PermissionError(13, "Permission denied")
            return read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", held)
    before = file.read_bytes()
    result = smart_list_store.replace(live, "12", NEW_RULE)
    assert result.replaced and result.profiles_remapped is None
    assert file.read_bytes() == before


def _four_profiles() -> bytes:
    UsbProfileManager._save_all(
        {"profiles": {f"stick{n}": {"sync_playlists": [str(n)]} for n in range(11, 15)}}
    )
    return usb_manager.PROFILES_FILE.read_bytes()


def _profile_files() -> list[str]:
    return [p.name for p in usb_manager.PROFILES_FILE.parent.glob("usb_profiles*")]


class HalfWritten:
    """An open file whose ``write`` breaks off half way: the disk is full."""

    def __init__(self, handle: IO[str]) -> None:
        self._handle = handle

    def write(self, text: str) -> int:
        self._handle.write(text[: len(text) // 2])
        raise OSError(28, "No space left on device")

    def __enter__(self) -> HalfWritten:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._handle.close()


def test_profile_save_that_breaks_off_keeps_the_old_file(live, monkeypatch) -> None:
    before = _four_profiles()
    real_open = Path.open

    def full(self: Path, mode: str = "r", *args: object, **kwargs: object) -> object:
        handle = real_open(self, mode, *args, **kwargs)
        profiles = self.name.startswith("usb_profiles")
        return HalfWritten(handle) if profiles and "w" in mode else handle

    monkeypatch.setattr(Path, "open", full)
    assert smart_list_store.replace(live, "12", NEW_RULE).profiles_remapped is None
    assert usb_manager.PROFILES_FILE.read_bytes() == before
    assert _profile_files() == ["usb_profiles.json"]


@pytest.mark.parametrize(("refused", "remapped"), [(2, 1), (99, None)])
def test_profile_file_held_during_the_swap(live, monkeypatch, refused, remapped) -> None:
    """Windows refuses the swap while a scanner holds the file: tried again, then an error."""
    before = _four_profiles()
    tries: list[Path] = []
    real_replace = os.replace

    def replace(src: Path, dst: Path) -> None:
        tries.append(src)
        if len(tries) <= refused:
            raise PermissionError(13, "Access is denied")
        real_replace(src, dst)

    monkeypatch.setattr(usb_manager.os, "replace", replace)
    monkeypatch.setattr(usb_manager, "_PROFILES_REPLACE_BACKOFF_S", 0)
    assert smart_list_store.replace(live, "12", NEW_RULE).profiles_remapped == remapped
    stored = UsbProfileManager._load_all()["profiles"]
    assert len(stored) == 4
    assert stored["stick12"]["sync_playlists"] == ["900" if remapped else "12"]
    assert (usb_manager.PROFILES_FILE.read_bytes() == before) is (remapped is None)
    assert _profile_files() == ["usb_profiles.json"]


@pytest.mark.parametrize("saved", [True, False])
def test_failed_check_also_says_when_the_profiles_are_stale(live, monkeypatch, saved) -> None:
    def denied(old_id: str, new_id: str) -> int:
        raise PermissionError(13, "Permission denied")

    UsbProfileManager._save_all({"profiles": {"a": {"sync_playlists": ["12"]}}})
    if not saved:
        monkeypatch.setattr(UsbProfileManager, "remap_playlist_id", denied)
    monkeypatch.setattr(smart_list_store, "_swap", lambda *_args: ("900", "it is misplaced"))
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert (err.value.outcome, err.value.new_id) == ("replaced", "900")
    assert err.value.profiles_remapped == (1 if saved else None)
    assert ("still asks for the old id 12" in str(err.value)) is not saved
    assert "it is misplaced" in str(err.value)


# T23


@pytest.fixture
def own_layer(live, monkeypatch) -> FakeRbox:
    """The own database layer: same handle plus one call that changes a rule."""
    fake = live.db

    def update_smart_list(pid: str, text: str) -> None:
        fake.calls.append(("update_smart_list", pid, text))
        fake._write("update_smart_list", pid, lambda: setattr(fake.rows[pid], "smart_list", text))

    fake.update_smart_list = update_smart_list
    module = SimpleNamespace(active_backend=lambda: "own")
    monkeypatch.setitem(sys.modules, "app.rekordbox_backend", module)
    return fake


def test_own_backend_updates_in_place(live, own_layer, monkeypatch) -> None:
    assert smart_list_store.edit_mode(live) == "in_place"
    result = smart_list_store.replace(live, "12", NEW_RULE)
    assert result == smart_list_store.ReplaceResult("12", "12", False, 0)
    text = serialize(NEW_RULE, "12")
    assert own_layer.calls == [("update_smart_list", "12", text)] and 'Id="12"' in text
    assert len(_backup_names(live)) == 2

    sys.modules["app.rekordbox_backend"].active_backend = lambda: "rbox"
    assert smart_list_store.edit_mode(live) == "replace"


def test_edit_mode_without_the_own_layer(live) -> None:
    assert smart_list_store.edit_mode(live) == "replace"


def test_own_backend_failure_keeps_the_old_rule(live, own_layer) -> None:
    before = _state(live)
    own_layer.fail["update_smart_list"] = "after"
    own_layer.hook = lambda op, pid: own_layer.fail.clear() if len(own_layer.calls) == 2 else None
    with pytest.raises(smart_list_store.SmartListWriteFailed) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.outcome == "unchanged"
    assert _state(live) == before


def test_own_backend_read_error_is_a_refusal(live, own_layer, monkeypatch) -> None:
    def locked(pid: str) -> object:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(own_layer, "get_playlist_by_id", locked)
    with pytest.raises(smart_list_store.SmartListWriteRefused) as err:
        smart_list_store.replace(live, "12", NEW_RULE)
    assert err.value.reason == "library_unreadable"
    assert own_layer.calls == [] and _backup_names(live) == []


# T24


def test_logs_ids_and_counts_only(live, rekordbox, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    UsbProfileManager._save_all({"profiles": {"Mein Stick": {"sync_playlists": ["12"]}}})
    smart_list_store.create(live, "Privater Name", None, NEW_RULE)
    smart_list_store.replace(live, "12", NEW_RULE)
    live.db.fail["create_playlist_node"] = "after"
    with pytest.raises(smart_list_store.SmartListWriteFailed):
        smart_list_store.replace(live, "21", NEW_RULE)
    rekordbox["running"] = True
    with pytest.raises(smart_list_store.SmartListWriteRefused):
        smart_list_store.replace(live, "22", NEW_RULE)

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "op=smart_list_create id=900 parent=root conditions=2 backend=rbox ms=" in text
    assert "op=smart_list_replace old=12 new=901 seq=2 profiles_remapped=1 ms=" in text
    assert "op=smart_list_refused reason=rekordbox_running" in text
    assert "op=smart_list_backup files=2 ms=" in text
    for private in ("Privater Name", "Klug", "Geheimwort", "Testgenre", "Mein Stick", "<NODE"):
        assert private not in text
