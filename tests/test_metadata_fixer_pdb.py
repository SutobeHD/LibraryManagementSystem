"""T8 (M1 gate): export.pdb stays structurally valid after a metadata-fixer mass fix.

A 100-track library carrying every active malformation class goes through the real
scan -> plan -> apply path (undo log in a temp file), then the fixed rows are written
as a USB ``export.pdb`` and checked against the same invariants as
``test_pdb_structure.py``. The fixes shrink titles, swap ASCII for typographic
characters and back, and move text into the artist field, so row lengths and the
short-ASCII / long-UTF-16 string encodings change on many rows at once.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.metadata_fixer import applier, schema, service
from app.usb_pdb import write_export_pdb
from tests.test_pdb_structure import pdb_invariants


class _Library:
    def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
        self.tracks = rows

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.tracks.values())

    def get_track_details(self, tid: str) -> dict[str, Any] | None:
        return self.tracks.get(tid)

    def update_tracks_metadata(self, ids: list[str], updates: dict[str, Any]) -> bool:
        for tid in ids:
            self.tracks[tid].update(updates)
        return True


PER_SHAPE = 13


def _corpus() -> dict[str, dict[str, Any]]:
    """100 tracks: 13 per malformation shape (7 shapes, one with two classes), 9 clean."""
    shapes = [
        lambda i: ("", f"Track {i} (DJ {chr(65 + i % 26)})"),  # 1
        lambda i: (f"Artist {i}", f"0{i % 9 + 1} - Track {i}"),  # 4
        lambda i: (f"Artist {i} &amp; Friend", f"Rock {i} &amp; Roll"),  # 5
        lambda i: (f"Artist {i}", f"Don’t Stop {i} – Edit"),  # 6  # noqa: RUF001
        lambda i: (f"Artist {i}", f"Artist {i} - Long Title Number {i} (Original Mix)"),  # 7
        lambda i: (f"Label {i}", f"Track {i} [CAT{1000 + i}]"),  # 8
        lambda i: (f"Artist {i}", f"0{i % 9 + 1} - Ünïcödé “Title” {i}"),  # 4 + 6
    ]
    rows: dict[str, dict[str, Any]] = {}
    tid = 1000
    for shape in shapes:
        for _ in range(PER_SHAPE):
            artist, title = shape(tid)
            rows[str(tid)] = {"ID": str(tid), "Title": title, "Artist": artist, "path": None}
            tid += 1
    while len(rows) < 100:
        rows[str(tid)] = {"ID": str(tid), "Title": f"Clean {tid}", "Artist": "Clean", "path": None}
        tid += 1
    return rows


@pytest.fixture
def undo_log(tmp_path, monkeypatch):
    monkeypatch.setattr(schema, "_db_path", lambda: tmp_path / "metadata_fixer_log.db")
    conn = getattr(schema._local, "conn", None)
    if conn is not None:
        conn.close()
        del schema._local.conn
    schema.init_db()
    yield
    conn = getattr(schema._local, "conn", None)
    if conn is not None:
        conn.close()
        del schema._local.conn


def _contents(lib: _Library) -> tuple[list[dict[str, Any]], dict[int, str]]:
    names: dict[str, int] = {}
    contents = []
    for n, track in enumerate(lib.tracks.values()):
        artist_id = names.setdefault(track["Artist"], len(names) + 1)
        contents.append(
            {
                "id": 100 + n,
                "title": track["Title"],
                "artist_id": artist_id,
                "album_id": 1,
                "genre_id": 1,
                "key_id": 1,
                "label_id": 1,
                "color_id": 0,
                "artwork_id": 0,
                "bpm": 128.0,
                "length_seconds": 300,
                "bitrate": 320,
                "year": 2024,
                "rating": 0,
                "sample_rate": 44100,
                "sample_depth": 16,
                "file_size": 9_000_000,
                "file_path": f"/Contents/Fix/track_{n:03d}.mp3",
                "file_name": f"track_{n:03d}.mp3",
                "comment": "",
                "isrc": "",
                "date_added": "2026-12-01",
                "analyze_path": f"/PIONEER/USBANLZ/P000/{n + 1:08X}/ANLZ0000.DAT",
                "analyze_date": "2026-12-01",
                "file_type": 1,
                "play_count": 0,
                "master_db_id": 0,
                "master_content_id": 0,
            }
        )
    return contents, {i: name for name, i in names.items()}


def _encoded(text: str) -> bytes:
    return text.encode("ascii") if text.isascii() else text.encode("utf-16-le")


def test_pdb_structure_green_after_mass_fix(tmp_path: Path, undo_log) -> None:
    lib = _Library(_corpus())
    report = service.scan_report(lib.get_all_tracks())
    items = [
        {"track_id": m["track_id"], "rule_id": m["rule_id"], "before": m["before"]}
        for m in report["matches"]
        if m["applicable"]
    ]
    plan = service.plan_fixes(lib, items)
    assert plan.skipped == []
    run_id, applied = applier.apply_fixes(lib, plan.fixes, rule_ids=plan.rule_ids, write_tags=False)
    assert applied == len(plan.fixes)
    assert plan.tracks_to_change == 7 * PER_SHAPE  # every malformed track, no clean one
    # nothing malformed is left for the active classes
    left = [m for m in service.scan_report(lib.get_all_tracks())["matches"] if m["applicable"]]
    assert left == []

    contents, artists = _contents(lib)
    usb = tmp_path / "stick"
    write_export_pdb(
        usb,
        contents=contents,
        artists=artists,
        albums={1: ("Album", 1)},
        keys={1: "8A"},
        genres={1: "Techno"},
        labels={1: "Label"},
        playlists=[{"id": 1, "name": "Fixed", "parent_id": 0, "is_folder": False}],
        playlist_entries=[(n, 100 + n, 1) for n in range(len(contents))],
    )
    data = (usb / "PIONEER" / "rekordbox" / "export.pdb").read_bytes()
    results, _descriptors = pdb_invariants(data)
    failed = [name for name, ok in results if not ok]
    assert failed == []

    # the fixed strings are what the stick carries, the malformed ones are gone
    assert _encoded("Don't Stop 1039 - Edit") in data
    assert _encoded("Rock 1026 & Roll") in data
    assert _encoded('Ünïcödé "Title" 1078') in data
    assert _encoded("Long Title Number 1052 (Original Mix)") in data
    assert b"&amp;" not in data
    assert _encoded("Don’t Stop 1039 – Edit") not in data  # noqa: RUF001
    assert _encoded("Artist 1052 - Long Title Number 1052 (Original Mix)") not in data

    # and the run reverts to the exact original rows
    original = _corpus()
    assert applier.revert_run(lib, run_id) == applied
    assert lib.tracks == original
