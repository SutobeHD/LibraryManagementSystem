"""Smart-rename: the library row follows the file, names match the preview.

On a copy of a real library (live mode) the old rename moved 7 of 9 files and left
every master.db row on the old, now missing name (reported "success"); the preview
said [129] where the file got [128]; the second collision failed; an empty title gave
a file named ".mp3".
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import database, smart_rename
from app.live_database import LiveRekordboxDB

# Same cases as frontend/src/utils/renamePattern.test.js.
CASES: list[tuple[dict[str, Any], str, str]] = [
    (
        {"Artist": "Ärzte Øystein", "Title": "Straße 日本 Mix", "BPM": 128.5},
        "%Artist% - %Title% [%BPM%]",
        "Ärzte Øystein - Straße 日本 Mix [129]",
    ),
    (
        {"Artist": "AC/DC", "Title": 'Bad <>:"/\\|?* chars', "BPM": 140},
        "%Artist% - %Title% [%BPM%]",
        "AC-DC - Bad  chars [140]",
    ),
    ({"Artist": "", "Title": ""}, "%Title%", ""),
    ({"Title": "Trailing. "}, "%Title%", "Trailing"),
    ({"Artist": "CON"}, "%Artist%", "_CON"),
    (
        {"Artist": None, "Title": None, "BPM": None, "Key": None},
        "%Artist% - %Title% %Key% %BPM%",
        "",
    ),
    ({"Artist": "", "Title": "Arkade Free DL"}, "%Artist% - %Title%", ""),
    ({"Artist": "A", "Title": " "}, "%Artist% - %Title%", ""),
    ({"Artist": "", "Title": "x"}, "%Title% [%Key%]", "x []"),
    ({"Title": "Tab\there\x07bell", "BPM": "127.49"}, "%Title% %BPM%", "Tabherebell 127"),
    ({"Title": "x", "BPM": 127.5, "Key": "8A"}, "%Title% (%Key%) %BPM%", "x (8A) 128"),
    (
        {"Artist": "Volker Rosin/Noiseflow", "Title": "Slash Test"},
        "%Title% - %Artist%",
        "Slash Test - Volker Rosin-Noiseflow",
    ),
    (
        {"Artist": "A / B", "Title": "x"},
        "%Artist% - %Title%",
        "A - B - x",
    ),
    (
        {"Artist": "A", "Title": "Left/Right", "Key": "8A/9A"},
        "%Artist%/%Title% %Key%",
        "ALeftRight 8A9A",
    ),
    (
        {"Artist": "A$$AP", "Title": "$& $1"},
        "%Artist% - %Title%",
        "A$$AP - $& $1",
    ),
    # A slash at the edge of the artist joins nothing: dropped with the spaces around it.
    (
        {"Artist": "Nicolas Julian /", "Title": "Bad Girls"},
        "%Artist% - %Title%",
        "Nicolas Julian - Bad Girls",
    ),
    ({"Artist": "X /", "Title": "x"}, "[%Artist%] %Title%", "[X] x"),
    ({"Artist": "X/", "Title": "x"}, "[%Artist%] %Title%", "[X] x"),
    ({"Artist": "/ X", "Title": "x"}, "[%Artist%] %Title%", "[X] x"),
    ({"Artist": "/ X // ", "Title": "x"}, "[%Artist%] %Title%", "[X] x"),
    ({"Artist": "A/B", "Title": "x"}, "[%Artist%] %Title%", "[A-B] x"),
    ({"Artist": "A / B", "Title": "x"}, "[%Artist%] %Title%", "[A - B] x"),
    ({"Artist": "A/B/", "Title": "x"}, "[%Artist%] %Title%", "[A-B] x"),
    ({"Artist": " A ", "Title": "x"}, "[%Artist%] %Title%", "[ A ] x"),
    ({"Artist": "/", "Title": "x"}, "[%Artist%] %Title%", ""),
    ({"Artist": " / ", "Title": "x"}, "[%Artist%] %Title%", ""),
]


@pytest.mark.parametrize(("track", "pattern", "expected"), CASES)
def test_build_name_matches_the_preview(track: dict[str, Any], pattern: str, expected: str) -> None:
    assert smart_rename.build_name(track, pattern) == expected


class _Library:
    """Facade stand-in: tracks by id, ``update_track_path`` answers ``ok``."""

    def __init__(self, tracks: dict[str, dict[str, Any]], ok: bool = True) -> None:
        self.tracks = tracks
        self.ok = ok
        self.updates: list[tuple[str, str]] = []

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.tracks.get(tid)

    def update_track_path(self, tid: str, new_path: str) -> bool:
        self.updates.append((tid, new_path))
        if self.ok:
            self.tracks[tid]["path"] = new_path
        return self.ok


def _song(folder: Path, name: str, **meta: Any) -> dict[str, Any]:
    p = folder / name
    p.write_bytes(name.encode())
    return {"path": str(p), **meta}


def test_row_follows_file_and_collisions_get_free_suffixes(tmp_path: Path) -> None:
    (tmp_path / "Same - Twin.mp3").write_bytes(b"not in the library")
    lib = _Library(
        {
            "1": _song(tmp_path, "a.mp3", Artist="Same", Title="Twin"),
            "2": _song(tmp_path, "b.mp3", Artist="Same", Title="Twin"),
            "3": _song(tmp_path, "c.aiff", Artist="Ärzte", Title="Straße 日本"),
        }
    )

    res = smart_rename.rename_tracks(lib, ["1", "2", "3"], "%Artist% - %Title%")

    assert res["errors"] == []
    assert [(s["id"], s["from"], s["to"]) for s in res["success"]] == [
        ("1", "a.mp3", "Same - Twin_1.mp3"),
        ("2", "b.mp3", "Same - Twin_2.mp3"),
        ("3", "c.aiff", "Ärzte - Straße 日本.aiff"),
    ]
    assert [(s["id"], s["path"]) for s in res["success"]] == lib.updates
    for tid, new_path in lib.updates:
        assert Path(new_path).is_file() and lib.tracks[tid]["path"] == new_path
    assert (tmp_path / "Same - Twin.mp3").read_bytes() == b"not in the library"
    assert not (tmp_path / "a.mp3").exists()


def test_slash_in_the_artist_is_a_hyphen_on_disk(tmp_path: Path) -> None:
    lib = _Library({"1": _song(tmp_path, "a.flac", Artist="Volker Rosin/Noiseflow", Title="T/1")})

    res = smart_rename.rename_tracks(lib, ["1"], "%Artist% - %Title%")

    assert res["errors"] == []
    assert res["success"][0]["to"] == "Volker Rosin-Noiseflow - T1.flac"
    assert [p.name for p in tmp_path.iterdir()] == ["Volker Rosin-Noiseflow - T1.flac"]
    # A second run finds the file already named like that.
    assert smart_rename.rename_tracks(lib, ["1"], "%Artist% - %Title%")["success"] == []


def test_refused_library_update_restores_the_file_name(tmp_path: Path) -> None:
    lib = _Library({"1": _song(tmp_path, "a.mp3", Title="New")}, ok=False)

    res = smart_rename.rename_tracks(lib, ["1"], "%Title%")

    assert res["success"] == []
    assert res["errors"] == ["1: library not updated, file name restored"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp3"]


def test_unusable_names_are_errors_and_touch_nothing(tmp_path: Path) -> None:
    lib = _Library(
        {
            "1": _song(tmp_path, "a.mp3", Title=""),
            "2": _song(tmp_path, "b.mp3", Title="T" * 262),
            "3": _song(tmp_path, "c.mp3", Title="L" * (smart_rename.MAX_PATH_CHARS)),
            "4": {"path": str(tmp_path / "gone.mp3"), "Title": "X"},
        }
    )

    res = smart_rename.rename_tracks(lib, ["1", "2", "3", "4", "99"], "%Title%")

    assert res["success"] == [] and lib.updates == []
    assert [e.split(":")[0] for e in res["errors"]] == ["1", "2", "3", "4", "99"]
    assert "empty file name" in res["errors"][0]
    assert "too long" in res["errors"][1] and "too long" in res["errors"][2]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.mp3", "b.mp3", "c.mp3"]


def test_path_limit_boundary_matches_the_preview(tmp_path: Path) -> None:
    """A new path of exactly MAX_PATH_CHARS renames, one more is refused.

    renamePattern.test.js pins the same boundary for the preview's ``too_long`` rows.
    """
    room = smart_rename.MAX_PATH_CHARS - len(str(tmp_path / "x.mp3")) + 1  # stem chars
    lib = _Library(
        {
            "1": _song(tmp_path, "a.mp3", Title="F" * room),
            "2": _song(tmp_path, "b.mp3", Title="G" * (room + 1)),
        }
    )

    res = smart_rename.rename_tracks(lib, ["1", "2"], "%Title%")

    assert [s["id"] for s in res["success"]] == ["1"]
    assert len(str(tmp_path / res["success"][0]["to"])) == smart_rename.MAX_PATH_CHARS
    assert len(res["errors"]) == 1 and res["errors"][0].startswith("2: new name too long")


def test_unchanged_name_is_left_alone(tmp_path: Path) -> None:
    lib = _Library({"1": _song(tmp_path, "Same.mp3", Title="Same")})

    res = smart_rename.rename_tracks(lib, ["1"], "%Title%")

    assert res == {"success": [], "errors": []} and lib.updates == []


class _Content(SimpleNamespace):
    pass


def _live(conn: Any) -> LiveRekordboxDB:
    """LiveRekordboxDB whose per-thread rbox connection is ``conn`` (no master.db)."""
    live = LiveRekordboxDB.__new__(LiveRekordboxDB)
    live._local = threading.local()
    live._local.conn = conn
    return live


def test_live_update_track_path_writes_folder_path_and_file_name(tmp_path: Path) -> None:
    row = _Content(id="7", folder_path="C:/Music/old.mp3", file_name_l="old.mp3")
    seen: dict[str, Any] = {}

    def _update(item: Any) -> None:
        seen["locked"] = database._db_write_lock._is_owned()  # type: ignore[attr-defined]
        seen["row"] = (item.folder_path, item.file_name_l)

    live = _live(
        SimpleNamespace(
            get_content_by_id=lambda tid: row if tid == "7" else None, update_content=_update
        )
    )
    live.tracks = {"7": {"ID": "7", "path": "C:/Music/old.mp3"}}
    new = str(tmp_path / "Artist - New.mp3")

    stored = Path(new).as_posix()  # Rekordbox stores "C:/...", never backslashes
    assert live.update_track_path("7", new) is True
    assert seen == {"locked": True, "row": (stored, "Artist - New.mp3")}
    assert live.tracks["7"]["path"] == stored
    assert live.update_track_path("8", new) is False


def test_live_update_track_path_write_failure_is_false(tmp_path: Path) -> None:
    def _boom(_item: Any) -> None:
        raise RuntimeError("Rekordbox is running")

    row = _Content(id="7", folder_path="C:/Music/old.mp3", file_name_l="old.mp3")
    live = _live(SimpleNamespace(get_content_by_id=lambda _tid: row, update_content=_boom))
    live.tracks = {"7": {"ID": "7", "path": "C:/Music/old.mp3"}}

    assert live.update_track_path("7", str(tmp_path / "x.mp3")) is False
    assert live.tracks["7"]["path"] == "C:/Music/old.mp3"


def test_facade_live_mode_delegates_to_the_live_backend() -> None:
    facade = database.RekordboxDB()
    facade.mode = "live"
    calls: list[tuple[str, str]] = []
    facade.live_db = SimpleNamespace(  # type: ignore[assignment]
        update_track_path=lambda tid, p: calls.append((tid, p)) or True
    )
    assert facade.update_track_path("5", os.path.join("x", "y.mp3")) is True
    assert calls == [("5", os.path.join("x", "y.mp3"))]
