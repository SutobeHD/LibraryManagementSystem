"""Duplicate merges of an XML library, and the routes that stay refused in live mode.

The live merge (nothing deleted, undoable) has its own rules below the XML tests.

On a copy of a real Rekordbox library (live mode) ``POST /api/duplicates/merge`` answered
``ok, removed 0`` and changed nothing: it read ``TrackID``/``track_id``, keys no library
track dict has, and rbox cannot delete a row anyway. ``/api/tools/duplicates/merge``
answered ``removed: 1``, removed nothing and added the master to the duplicate's
playlists. ``merge-all`` deleted without moving playlist entries, and the title/artist
scan crashed on a row whose Title is None.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import duplicate_live_merge as live_merge
from app import main, services
from app.database import RekordboxDB
from app.live_database import LiveRekordboxDB
from app.metadata_fixer import schema as undo_log

_DELETING_ROUTES: list[tuple[str, dict[str, Any] | None]] = [
    ("/api/tools/duplicates/merge", {"keep_id": "1", "remove_ids": ["2"]}),
    ("/api/tools/duplicates/merge-all", None),
]


def _post(url: str, body: dict[str, Any] | None, headers: dict[str, str]) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            if body is None:
                return await ac.post(url, headers=headers)
            return await ac.post(url, json=body, headers=headers)

    return asyncio.run(_go())


class _LiveDB:
    """Live facade stand-in: any method call is recorded (none may happen)."""

    mode = "live"
    loaded = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        self.calls.append(name)
        return lambda *_a, **_k: True


@pytest.mark.parametrize(("url", "body"), _DELETING_ROUTES, ids=[u for u, _ in _DELETING_ROUTES])
def test_merge_that_deletes_rows_is_refused_for_a_live_library(
    monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str], url: str, body: Any
) -> None:
    fake = _LiveDB()
    monkeypatch.setattr(main, "db", fake)
    monkeypatch.setattr(services, "db", fake)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)

    r = _post(url, body, auth_token)

    assert r.status_code == 409, r.text
    assert "This merge removes tracks" in r.text
    assert fake.calls == []


def _track(tid: str, path: Path, title: str, plays: int, artist: str = "Artist") -> str:
    loc = "file://localhost/" + path.as_posix().lstrip("/").replace(" ", "%20")
    return (
        f'<TRACK TrackID="{tid}" Name="{title}" Artist="{artist}" Location="{loc}" '
        f'PlayCount="{plays}" BitRate="320"/>'
    )


@pytest.fixture
def xml_library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[RekordboxDB, Path]:
    monkeypatch.chdir(tmp_path)
    music = tmp_path / "music"
    music.mkdir()
    paths = {k: music / f"{k} song.mp3" for k in ("a", "b", "c", "d")}
    for p in paths.values():
        p.write_bytes(b"ID3")
    lib = tmp_path / "lib.xml"
    lib.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><DJ_PLAYLISTS Version="1.0.0">'
        '<COLLECTION Entries="4">'
        + _track("1", paths["a"], "Song", 2)
        + _track("2", paths["b"], "Song", 5)
        + _track("3", paths["c"], "Other", 0)
        + _track("4", paths["d"], "Song", 1)
        + "</COLLECTION><PLAYLISTS>"
        '<NODE Type="0" Name="ROOT" Count="2">'
        '<NODE Name="Only dup" Type="1" KeyType="0" Entries="2">'
        '<TRACK Key="3"/><TRACK Key="2"/></NODE>'
        '<NODE Name="Both" Type="1" KeyType="0" Entries="3">'
        '<TRACK Key="1"/><TRACK Key="2"/><TRACK Key="3"/></NODE>'
        "</NODE></PLAYLISTS></DJ_PLAYLISTS>",
        encoding="utf-8",
    )
    db = RekordboxDB()
    db.mode = "xml"
    assert db.xml_db.load_xml(str(lib))
    db.loaded = True
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(services, "db", db)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    return db, lib


def _saved(lib: Path) -> tuple[list[str], dict[str, list[str]]]:
    """Track ids + playlist entries as written to the library file."""
    root = ET.parse(lib).getroot()
    ids = [t.get("TrackID") for t in root.iter("TRACK") if t.get("TrackID")]
    pls = {
        n.get("Name"): [t.get("Key") for t in n.findall("TRACK")]
        for n in root.iter("NODE")
        if n.get("Type") == "1"
    }
    return ids, pls


def test_path_merge_removes_dup_moves_playlist_entries_and_sums_plays(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    db, lib = xml_library
    keep = db.xml_db.tracks["1"]["path"]
    dup = db.xml_db.tracks["2"]["path"]

    r = _post(
        "/api/duplicates/merge",
        {"keep_path": keep, "remove_paths": [dup, dup], "merge_play_counts": True},
        auth_token,
    )

    assert r.status_code == 200, r.text
    assert r.json()["data"] == {
        "removed": 1,
        "merged_play_count": 7,
        "playlist_entries_moved": 1,
    }
    assert "2" not in db.xml_db.tracks
    assert db.xml_db.tracks["1"]["PlayCount"] == 7
    ids, pls = _saved(lib)
    assert ids == ["1", "3", "4"]
    # The master takes the duplicate's place; a playlist holding both keeps one entry.
    assert pls == {"Only dup": ["3", "1"], "Both": ["1", "3"]}
    assert Path(dup).exists(), "merge never deletes files"


def test_path_merge_unknown_master_is_404(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    db, _ = xml_library
    r = _post(
        "/api/duplicates/merge",
        {"keep_path": "C:/nowhere.mp3", "remove_paths": [db.xml_db.tracks["2"]["path"]]},
        auth_token,
    )
    assert r.status_code == 404, r.text
    assert "2" in db.xml_db.tracks


def test_id_merge_counts_real_removals(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    _, lib = xml_library

    r = _post(
        "/api/tools/duplicates/merge", {"keep_id": "1", "remove_ids": ["2", "99"]}, auth_token
    )

    assert r.status_code == 200, r.text
    assert r.json()["removed"] == 1
    ids, pls = _saved(lib)
    assert ids == ["1", "3", "4"]
    assert pls["Only dup"] == ["3", "1"]


def test_merge_all_keeps_playlists_and_skips_blank_or_none_titles(
    xml_library: tuple[RekordboxDB, Path], auth_token: dict[str, str]
) -> None:
    db, lib = xml_library
    db.xml_db.tracks["3"]["Title"] = None  # a live row can hold Title None
    db.xml_db.tracks["3"]["Artist"] = "New Import"
    db.xml_db.add_track(
        {"TrackID": "5", "Title": None, "Artist": "New Import", "path": "C:/m/x.mp3"}
    )

    groups = services.LibraryTools.find_duplicates()
    assert [sorted(g["ids"]) for g in groups] == [["1", "2", "4"]]

    r = _post("/api/tools/duplicates/merge-all", None, auth_token)

    assert r.status_code == 200, r.text
    assert r.json()["groups_merged"] == 1
    ids, pls = _saved(lib)
    assert len(ids) == 3 and {"3", "5"} < set(ids)
    kept = next(i for i in ids if i not in ("3", "5"))
    assert pls == {"Only dup": ["3", kept], "Both": [kept, "3"]}


# ── live library: nothing is deleted, everything can be undone ───────────────


class _FakeMasterDb:
    """rbox 0.1.7 as measured on a library copy (it is not installed on the CI runner).

    Every call commits; an entry goes in at 1..len+1 and moves the rest down; a deleted one
    moves the rest up; ``update_content`` leaves a ``None`` column alone; rows are copies.
    """

    def __init__(self) -> None:
        self.contents: dict[str, dict[str, Any]] = {
            "1": {"title": "Keep", "commnt": "kept note", "dj_play_count": 5},
            "2": {"title": "Dup A", "commnt": "old /* Peak */", "dj_play_count": 3},
            "3": {"title": "Dup B", "commnt": None, "dj_play_count": None},
            "8": {"title": "Other 8", "commnt": "", "dj_play_count": 0},
            "9": {"title": "Other 9", "commnt": "", "dj_play_count": 1},
        }
        orders = {
            "10": ["8", "2", "9"],  # only a duplicate: the kept track takes its place
            "11": ["2", "1", "3", "8"],  # the kept track is in it already
            "12": ["3", "8", "2", "3"],  # two duplicates, one of them twice
            "13": ["8", "9"],  # no duplicate
            "20": ["2", "8"],  # folder
        }
        self._ids = iter(range(100, 1000))
        self.songs = {p: [(str(next(self._ids)), c) for c in o] for p, o in orders.items()}
        self.lists = {"10": 0, "11": 0, "12": 0, "13": 0, "20": 1, "30": 4, "31": 4}
        self.stars = {"30": "4", "31": "3"}  # intelligent lists: "rating is"
        self.history = ["2", "2", "8"]
        self.writes = 0
        self.before_write: Any = None
        self.fail_at: set[int] = set()
        self.fail_after_commit = False

    def state(self) -> tuple[dict[str, list[str]], dict[str, tuple[Any, Any]]]:
        return (
            {p: [c for _, c in rows] for p, rows in self.songs.items()},
            {i: (r["commnt"] or "", r["dj_play_count"] or 0) for i, r in self.contents.items()},
        )

    def _commit(self, change: Any) -> Any:
        if self.before_write:
            self.before_write()
        self.writes += 1
        fails = self.writes in self.fail_at
        if fails and not self.fail_after_commit:
            raise RuntimeError("database is locked")
        result = change()
        if fails:
            raise RuntimeError("lost the connection after the commit")
        return result

    def get_content_by_id(self, cid: str) -> SimpleNamespace | None:
        row = self.contents.get(cid)
        return row and SimpleNamespace(id=cid, folder_path=f"C:/m/{cid}.mp3", **row)

    def update_content(self, row: SimpleNamespace) -> None:
        new = {k: getattr(row, k) for k in ("title", "commnt", "dj_play_count")}
        self._commit(
            lambda: self.contents[row.id].update({k: v for k, v in new.items() if v is not None})
        )

    def get_playlists(self) -> list[SimpleNamespace]:
        rule = '<NODE LogicalOperator="1"><CONDITION PropertyName="rating" Operator="1" '
        rule += 'ValueUnit="" ValueLeft="{}" ValueRight=""/></NODE>'
        return [
            SimpleNamespace(
                id=p,
                name=f"List {p}",
                attribute=a,
                smart_list=rule.format(self.stars[p]) if a == 4 else None,
            )
            for p, a in self.lists.items()
        ]

    def get_playlist_songs(self, pid: str) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(id=i, content_id=c, track_no=n)
            for n, (i, c) in enumerate(self.songs.get(pid, []), 1)
        ]

    def create_playlist_song(self, pid: str, cid: str, seq: int) -> None:
        assert self.lists[pid] == 0 and cid in self.contents
        assert 1 <= seq <= len(self.songs[pid]) + 1
        self._commit(lambda: self.songs[pid].insert(seq - 1, (str(next(self._ids)), cid)))

    def delete_playlist_song(self, row_id: str) -> None:
        pid, at = next(
            (p, i) for p, rows in self.songs.items() for i, r in enumerate(rows) if r[0] == row_id
        )
        self._commit(lambda: self.songs[pid].pop(at))

    def get_colors(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(id="1", commnt="Vocal")]

    def get_histories(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(id="h")]

    def get_history_songs(self, _id: str) -> list[SimpleNamespace]:
        return [SimpleNamespace(content_id=c) for c in self.history]

    def get_samplers(self) -> list[SimpleNamespace]:
        raise RuntimeError("Unexpected null for non-null column")

    def get_song_tag_lists(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(content_id="3")]

    def get_hot_cue_banklists(self) -> list[SimpleNamespace]:
        return []

    get_related_tracks = get_hot_cue_banklists


class _Live(LiveRekordboxDB):
    """The real live backend on the fake rbox handle, in every thread."""

    def __init__(self, fake: _FakeMasterDb) -> None:
        super().__init__("does-not-exist.db")
        self.fake = fake
        cues = [{"Num": 0}, {"Num": 3}, {"Num": -1}]
        extra = {"2": {"Rating": 4, "ColorID": 1, "Cues": cues}}
        self.tracks = {
            cid: {
                "ID": cid,
                "Title": row["title"],
                "Artist": "Artist",
                "path": f"C:/m/{cid}.mp3",
                "Comment": row["commnt"] or "",
                "PlayCount": row["dj_play_count"] or 0,
                **extra.get(cid, {}),
            }
            for cid, row in fake.contents.items()
        }
        self.tag_id_to_name = {"t1": "Peak", "t2": "Dark"}
        self.track_to_tag_ids = {"1": ["t2"], "2": ["t1", "t2"]}
        self.playlists_tracks = {p: [c for _, c in rows] for p, rows in fake.songs.items()}

    @property
    def db(self) -> _FakeMasterDb:
        return self.fake


class _LiveLibrary:
    """The facade parts the merge uses."""

    mode = "live"
    loaded = True

    def __init__(self, live: _Live, path: Path) -> None:
        self.live_db = live
        self.live_db_path = path
        self.version = 0

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.live_db.tracks.values())

    def _bump_tracks_version(self) -> None:
        self.version += 1


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _LiveLibrary:
    monkeypatch.setattr(undo_log, "_db_path", lambda: tmp_path / "log" / "undo.db")
    monkeypatch.setattr(undo_log, "_local", threading.local())
    monkeypatch.setattr(live_merge, "_session_snapshot", {})
    path = tmp_path / "master.db"
    path.write_bytes(b"library before the first merge")
    db = _LiveLibrary(_Live(_FakeMasterDb()), path)
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: False)
    return db


MERGED_ORDERS = {
    "10": ["8", "1", "9"],
    "11": ["1", "8"],
    "12": ["1", "8"],
    "13": ["8", "9"],
    "20": ["2", "8"],  # rbox refuses to write folder entries
}
MERGE_WRITES = 11  # duplicates 2 and 3 into 1: two entries in, three columns, six entries out


def test_live_merge_moves_entries_and_plays_and_marks_the_duplicates(live: _LiveLibrary) -> None:
    fake = live.live_db.fake

    result = live_merge.merge(live, "1", ["2", "3"])

    orders, contents = fake.state()
    assert orders == MERGED_ORDERS
    assert contents["1"] == ("kept note", 8)  # 5 + 3 + no count
    assert contents["2"] == ("[Duplicate] old /* Peak */", 3)  # old comment stays behind it
    assert contents["3"] == ("[Duplicate]", 0)
    assert set(fake.contents) == {"1", "2", "3", "8", "9"}  # no row deleted
    assert (result["entries_moved"], result["entries_dropped"]) == (2, 4)
    assert (result["plays_added"], result["play_count"]) == (3, 8)
    assert {p["id"]: (p["moved"], p["removed"]) for p in result["playlists"]} == {
        "10": (1, 1),
        "11": (0, 2),
        "12": (1, 3),
    }
    # the loaded library shows it without a reload
    assert live.live_db.playlists_tracks["12"] == ["1", "8"]
    assert live.live_db.tracks["1"]["PlayCount"] == 8
    assert live.live_db.tracks["2"]["Comment"] == "[Duplicate] old /* Peak */"
    assert live.version == 1


def test_live_merge_leaves_the_play_count_alone_when_asked_to(live: _LiveLibrary) -> None:
    result = live_merge.merge(live, "1", ["2"], merge_play_counts=False)
    assert live.live_db.fake.state()[1]["1"] == ("kept note", 5)
    assert (result["plays_added"], result["play_count"]) == (0, 5)


def test_live_merge_names_what_stays_on_the_duplicate(live: _LiveLibrary) -> None:
    preview = live_merge.preview(live, "1", ["2", "3"])
    assert live.live_db.fake.writes == 0
    assert not undo_log.db_exists()

    a, b = (d["stays"] for d in preview["duplicates"])
    assert a == {
        "my_tags": ["Peak"],  # "Dark" is on the kept track too
        "hot_cues": 2,
        "memory_cues": 1,
        "rating": 4,
        "color": "Vocal",
        "smart_playlists": ["List 30"],
        "history": 2,
        "samplers": 0,
        "hot_cue_banks": 0,
        "related_tracks": 0,
        "tag_list": 0,
        "playlist_folders": 1,
    }
    assert {k: v for k, v in b.items() if v} == {"tag_list": 1}
    assert preview["unread"] == ["samplers"]  # rbox could not read it: said, not hidden

    result = live_merge.merge(live, "1", ["2", "3"])
    assert {k: result[k] for k in preview} == preview


def test_live_merge_does_not_name_a_smart_list_the_kept_track_is_in_too(
    live: _LiveLibrary,
) -> None:
    tracks = live.live_db.tracks
    tracks["2"]["Rating"] = 4
    tracks["3"]["Rating"] = 3
    for kept, expected in ((0, [["List 30"], ["List 31"]]), (4, [[], ["List 31"]])):
        tracks["1"]["Rating"] = kept
        preview = live_merge.preview(live, "1", ["2", "3"])
        assert [d["stays"]["smart_playlists"] for d in preview["duplicates"]] == expected


def test_undo_restores_every_playlist_the_play_count_and_the_comments(live: _LiveLibrary) -> None:
    fake = live.live_db.fake
    before = fake.state()
    run_id = live_merge.merge(live, "1", ["2", "3"])["run_id"]
    assert [m["run_id"] for m in live_merge.list_merges(live)] == [run_id]

    result = live_merge.undo(live, run_id)

    assert fake.state() == before
    assert result["skipped"] == []
    assert live.live_db.playlists_tracks["12"] == ["3", "8", "2", "3"]
    assert live.live_db.tracks["1"]["PlayCount"] == 5
    assert live.live_db.tracks["2"]["Comment"] == "old /* Peak */"
    assert live_merge.list_merges(live) == []
    with pytest.raises(LookupError):
        live_merge.undo(live, run_id)
    live_merge.merge(live, "1", ["2", "3"])  # and it can be merged again
    assert fake.state()[0] == MERGED_ORDERS


def test_undo_record_and_snapshot_exist_before_the_first_write(live: _LiveLibrary) -> None:
    seen: list[tuple[int, str]] = []

    def look() -> None:
        (run,) = undo_log.list_runs()
        copies = list(live.live_db_path.parent.glob("master.db.dupmergebak-*"))
        assert [c.read_bytes() for c in copies] == [b"library before the first merge"]
        seen.append((int(str(run["mutation_count"])), str(run["status"])))

    live.live_db.fake.before_write = look
    live_merge.merge(live, "1", ["2"])
    assert set(seen) == {(5, undo_log.RUN_IN_PROGRESS)}  # 3 playlists, plays, comment

    # one snapshot per session: the state before the first merge is the one worth keeping
    live.live_db.fake.before_write = None
    live.live_db_path.write_bytes(b"after the first merge")
    live_merge.merge(live, "1", ["3"])
    assert len(list(live.live_db_path.parent.glob("master.db.dupmergebak-*"))) == 1


def test_no_backup_no_merge(live: _LiveLibrary) -> None:
    live.live_db_path.unlink()
    with pytest.raises(live_merge.MergeError, match="Nothing was changed"):
        live_merge.merge(live, "1", ["2"])
    assert live.live_db.fake.writes == 0


@pytest.mark.parametrize("after_commit", [False, True], ids=["refused", "committed-then-raised"])
@pytest.mark.parametrize("at", range(1, MERGE_WRITES + 1))
def test_a_failure_half_way_leaves_the_library_as_it_was(
    live: _LiveLibrary, at: int, after_commit: bool
) -> None:
    fake = live.live_db.fake
    before, memory = fake.state(), dict(live.live_db.playlists_tracks)
    fake.fail_at, fake.fail_after_commit = {at}, after_commit

    with pytest.raises(live_merge.WriteFailed, match="as it was before") as err:
        live_merge.merge(live, "1", ["2", "3"])

    assert err.value.restored
    assert fake.state() == before
    assert live.live_db.playlists_tracks == memory
    assert live_merge.list_merges(live) == []
    assert live_merge.merge(live, "1", ["2", "3"])["entries_moved"] == 2  # nothing in the way


def test_the_failure_tests_cover_every_write_of_a_merge(live: _LiveLibrary) -> None:
    live_merge.merge(live, "1", ["2", "3"])
    assert live.live_db.fake.writes == MERGE_WRITES


def test_a_merge_that_cannot_be_taken_back_says_so_and_can_be_undone_later(
    live: _LiveLibrary,
) -> None:
    fake = live.live_db.fake
    before = fake.state()
    fake.fail_at = set(range(7, 100))  # from the second entry that leaves on: no more writes

    with pytest.raises(live_merge.WriteFailed, match=r"master\.db\.dupmergebak-") as err:
        live_merge.merge(live, "1", ["2", "3"])
    assert not err.value.restored
    (run,) = live_merge.list_merges(live)
    assert run["interrupted"]

    fake.fail_at = set()
    live_merge.undo(live, run["run_id"])
    assert fake.state() == before


@pytest.mark.parametrize("at", range(1, MERGE_WRITES + 1))
def test_a_failed_undo_leaves_the_merge_in_place(live: _LiveLibrary, at: int) -> None:
    fake = live.live_db.fake
    before = fake.state()
    run_id = live_merge.merge(live, "1", ["2", "3"])["run_id"]
    merged = fake.state()
    fake.fail_at = {fake.writes + at}

    with pytest.raises(live_merge.WriteFailed, match="stands as before"):
        live_merge.undo(live, run_id)

    assert fake.state() == merged
    live_merge.undo(live, run_id)
    assert fake.state() == before


def test_undo_refuses_rows_changed_since_and_can_undo_the_rest(live: _LiveLibrary) -> None:
    fake = live.live_db.fake
    run_id = live_merge.merge(live, "1", ["2", "3"])["run_id"]
    fake.songs["10"].pop(1)  # the user took the kept track out
    fake.contents["1"]["dj_play_count"] = 10  # two plays since
    fake.contents["2"]["commnt"] = "[Duplicate] my new text"
    changed = fake.state()

    with pytest.raises(live_merge.UndoConflict) as err:
        live_merge.undo(live, run_id)

    assert err.value.conflicts == [
        'playlist "List 10" was changed',
        '"Keep" has 10 plays now, 8 after the merge',
        'the comment of "Dup A" was changed',
    ]
    assert err.value.can_skip
    assert fake.state() == changed  # refused before any write

    assert live_merge.undo(live, run_id, skip_changed=True)["skipped"] == err.value.conflicts
    orders, contents = fake.state()
    assert orders["10"] == ["8", "9"]  # stays as the user left it
    assert orders["11"] == ["2", "1", "3", "8"]
    assert contents["1"][1] == 7  # the two plays since stay, the merged three go
    assert contents["2"] == ("my new text", 3)  # his text stays, the marker goes


@pytest.mark.parametrize(
    ("before", "today", "undone"),
    [
        pytest.param("8 2 9", "8 1 9 7", "8 2 9 7", id="track-added-at-the-end"),
        pytest.param("8 2 9", "8 7 1 9", "8 7 2 9", id="track-added-in-front"),
        pytest.param("8 2 9", "9 1 8", "9 2 8", id="reordered"),
        pytest.param("8 2 9", "8 1 5", "8 2 5", id="a-later-merge-swapped-a-neighbour"),
        pytest.param("2 1 3 8", "1 7 8", "2 1 3 7 8", id="taken-out-beside-the-kept-track"),
        pytest.param("3 8 2 3", "5 1 8", "5 3 8 2 3", id="one-swapped-two-taken-out"),
        pytest.param("7 2 1", "1 5", "2 1 5", id="one-neighbour-left"),
        pytest.param("7 2 6 1", "1", None, id="both-neighbours-gone"),
        pytest.param("8 2 9", "8 9", None, id="kept-track-taken-out"),
        pytest.param("8 2 9", "8 1 9 1", None, id="kept-track-added-again"),
        pytest.param("8 2 9", "8 2 1 9 7", None, id="duplicate-added-again"),
    ],
)
def test_undo_puts_an_entry_back_whatever_else_changed_in_the_playlist(
    live: _LiveLibrary, before: str, today: str, undone: str | None
) -> None:
    fake = live.live_db.fake
    fake.contents.update({c: dict(fake.contents["8"]) for c in ("5", "6", "7")})
    fake.songs = {"10": [(f"a{i}", c) for i, c in enumerate(before.split())]}
    run_id = live_merge.merge(live, "1", ["2", "3"])["run_id"]
    fake.songs["10"] = [(f"b{i}", c) for i, c in enumerate(today.split())]

    if undone is None:
        with pytest.raises(live_merge.UndoConflict, match='playlist "List 10" was changed'):
            live_merge.undo(live, run_id)
    else:
        live_merge.undo(live, run_id)
    assert fake.state()[0]["10"] == (undone or today).split()


@pytest.mark.parametrize("first", [0, 1])
def test_merges_that_share_playlists_are_undone_in_any_order(
    live: _LiveLibrary, first: int
) -> None:
    fake = live.live_db.fake
    before = fake.state()
    runs = [
        live_merge.merge(live, "1", ["2", "3"])["run_id"],
        live_merge.merge(live, "8", ["9"])["run_id"],  # 10 and 13 hold both
    ]
    assert fake.state()[0]["10"] == ["8", "1"]
    live_merge.undo(live, runs[first])
    live_merge.undo(live, runs[1 - first])
    assert fake.state() == before


@pytest.mark.parametrize("oldest_first", [False, True])
def test_two_merges_into_one_track_give_the_old_play_count_back(
    live: _LiveLibrary, oldest_first: bool
) -> None:
    fake = live.live_db.fake
    fake.contents["3"]["dj_play_count"] = 4
    before = fake.state()
    first = live_merge.merge(live, "1", ["2"])["run_id"]
    later = live_merge.merge(live, "1", ["3"])["run_id"]
    assert fake.contents["1"]["dj_play_count"] == 12
    if oldest_first:
        writes = fake.writes
        with pytest.raises(live_merge.UndoConflict, match='"Dup B" was merged into "Keep"') as err:
            live_merge.undo(live, first, skip_changed=True)
        assert (err.value.can_skip, fake.writes) == (False, writes)
    assert live_merge.undo(live, later)["skipped"] == []
    assert live_merge.undo(live, first)["skipped"] == []
    assert fake.state() == before


@pytest.mark.parametrize("first", [0, 1])
def test_two_merges_into_one_track_without_plays_are_undone_in_any_order(
    live: _LiveLibrary, first: int
) -> None:
    fake = live.live_db.fake
    before = fake.state()
    # Dup B has no plays: only the first merge writes the count
    runs = [live_merge.merge(live, "1", [dup])["run_id"] for dup in ("2", "3")]
    live_merge.undo(live, runs[first])
    live_merge.undo(live, runs[1 - first])
    assert fake.state() == before


def test_a_later_merge_that_is_over_does_not_block_the_undo(live: _LiveLibrary) -> None:
    fake = live.live_db.fake
    fake.contents["3"]["dj_play_count"] = 4
    first = live_merge.merge(live, "1", ["2"])["run_id"]
    live_merge.merge(live, "1", ["3"])
    del fake.contents["3"]  # deleted in Rekordbox, as the dialog says
    with pytest.raises(live_merge.UndoConflict, match='"Keep" has 12 plays now') as err:
        live_merge.undo(live, first)
    assert err.value.can_skip
    live_merge.undo(live, first, skip_changed=True)
    assert fake.contents["1"]["dj_play_count"] == 9  # 5 + the plays of the deleted Dup B


def test_undo_waits_for_the_later_merge_of_the_kept_track(live: _LiveLibrary) -> None:
    fake = live.live_db.fake
    before = fake.state()
    first = live_merge.merge(live, "1", ["2"])["run_id"]
    later = live_merge.merge(live, "8", ["1"])["run_id"]
    writes = fake.writes
    with pytest.raises(live_merge.UndoConflict, match='"Keep" was merged into "Other 8"') as err:
        live_merge.undo(live, first, skip_changed=True)
    assert (err.value.can_skip, fake.writes) == (False, writes)
    live_merge.undo(live, later)
    live_merge.undo(live, first)
    assert fake.state() == before


@pytest.mark.parametrize("done", range(MERGE_WRITES + 1))
def test_a_merge_cut_off_by_a_crash_can_be_undone(
    live: _LiveLibrary, monkeypatch: pytest.MonkeyPatch, done: int
) -> None:
    fake = live.live_db.fake
    before = fake.state()

    def killed(mdb: Any, writes: Any, _what: str) -> None:
        for write in writes[:done]:
            write.apply(mdb)
        raise KeyboardInterrupt  # the process ends here: nothing is taken back

    with monkeypatch.context() as patch:
        patch.setattr(live_merge, "_run_writes", killed)
        with pytest.raises(KeyboardInterrupt):
            live_merge.merge(live, "1", ["2", "3"])

    (run,) = live_merge.list_merges(live)
    assert run["interrupted"]
    live_merge.undo(live, run["run_id"])
    assert fake.state() == before


def test_a_half_written_undo_record_is_no_merge(
    live: _LiveLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = undo_log.record_mutation
    calls: list[int] = []

    def full_disk(*args: Any, **kwargs: Any) -> str:
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("database or disk is full")
        return record(*args, **kwargs)

    monkeypatch.setattr(undo_log, "record_mutation", full_disk)
    with pytest.raises(live_merge.MergeError, match="Nothing was changed"):
        live_merge.merge(live, "1", ["2"])
    assert live.live_db.fake.writes == 0
    assert live_merge.list_merges(live) == []
    live_merge.merge(live, "1", ["2"])


def test_a_merge_without_its_kept_track_is_over(live: _LiveLibrary) -> None:
    live_merge.merge(live, "1", ["2"])
    del live.live_db.fake.contents["1"], live.live_db.tracks["1"]  # the wrong one was deleted
    assert live_merge.list_merges(live) == []
    with pytest.raises(live_merge.MergeError, match="Remove the marker from the comment"):
        live_merge.merge(live, "8", ["2"])
    live.live_db.fake.contents["2"]["commnt"] = "old /* Peak */"
    assert live_merge.merge(live, "8", ["2"])["plays_added"] == 3


def test_undo_refuses_when_a_duplicate_was_deleted_in_rekordbox(live: _LiveLibrary) -> None:
    run_id = live_merge.merge(live, "1", ["2", "3"])["run_id"]
    del live.live_db.fake.contents["2"], live.live_db.tracks["2"]
    assert [m["undoable"] for m in live_merge.list_merges(live)] == [False]
    with pytest.raises(live_merge.UndoConflict, match='"Dup A" is no longer') as err:
        live_merge.undo(live, run_id, skip_changed=True)
    assert not err.value.can_skip

    del live.live_db.tracks["3"]  # all duplicates gone: that merge is done
    assert live_merge.list_merges(live) == []


def test_a_merged_duplicate_is_not_merged_twice(live: _LiveLibrary) -> None:
    run_id = live_merge.merge(live, "1", ["2"])["run_id"]
    writes = live.live_db.fake.writes
    for keep, remove in (("1", ["2"]), ("1", ["3", "2"]), ("2", ["1"])):
        with pytest.raises(live_merge.MergeError, match='"Dup A" is already merged into "Keep"'):
            live_merge.merge(live, keep, remove)

    undo_log.set_run_status(run_id, undo_log.RUN_REVERTED)  # marker, but no undo record
    with pytest.raises(live_merge.MergeError, match="cannot be undone here"):
        live_merge.merge(live, "1", ["2"])
    assert live.live_db.fake.writes == writes


def test_merges_of_another_library_are_not_listed(live: _LiveLibrary, tmp_path: Path) -> None:
    live_merge.merge(live, "1", ["2"])
    live.live_db_path = tmp_path / "other" / "master.db"
    assert live_merge.list_merges(live) == []


def test_unknown_tracks_are_refused(live: _LiveLibrary) -> None:
    for keep, remove in (("404", ["2"]), ("1", ["404"]), ("1", ["1"]), ("1", [])):
        with pytest.raises(LookupError):
            live_merge.merge(live, keep, remove)
    assert live.live_db.fake.writes == 0


def _paths(*ids: str) -> dict[str, Any]:
    return {"keep_path": f"C:/m/{ids[0]}.mp3", "remove_paths": [f"C:/m/{i}.mp3" for i in ids[1:]]}


def test_live_routes_merge_list_and_undo(live: _LiveLibrary, auth_token: dict[str, str]) -> None:
    fake = live.live_db.fake
    before = fake.state()
    preview = _post("/api/duplicates/merge/preview", _paths("1", "2", "3"), auth_token)
    assert preview.status_code == 200, preview.text
    assert fake.state() == before

    r = _post("/api/duplicates/merge", _paths("1", "2", "3"), auth_token)

    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert {k: data[k] for k in ("removed", "marked", "merged_play_count")} == {
        "removed": 0,
        "marked": 2,
        "merged_play_count": 8,
    }
    assert data["playlist_entries_moved"] == 2
    again = _post("/api/duplicates/merge", _paths("1", "2"), auth_token)
    assert (again.status_code, "already merged" in again.json()["detail"]) == (409, True)

    listed = main.duplicates_merges()["data"]
    assert listed["mode"] == "live"
    assert [t["path"] for t in listed["merges"][0]["merged"]] == ["C:/m/2.mp3", "C:/m/3.mp3"]

    entry = fake.songs["10"].pop(1)
    body = {"run_id": data["run_id"]}
    refused = _post("/api/duplicates/merge/undo", body, auth_token)
    assert refused.status_code == 409
    assert refused.json()["detail"]["conflicts"] == ['playlist "List 10" was changed']
    assert refused.json()["detail"]["can_skip"] is True
    fake.songs["10"].insert(1, entry)
    assert _post("/api/duplicates/merge/undo", body, auth_token).status_code == 200
    assert fake.state() == before
    assert _post("/api/duplicates/merge/undo", body, auth_token).status_code == 404


def test_live_routes_refuse_while_rekordbox_runs(
    live: _LiveLibrary, auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = live_merge.merge(live, "1", ["2"])["run_id"]
    writes = live.live_db.fake.writes
    monkeypatch.setattr(main, "_is_rekordbox_running", lambda: True)
    for url, body in (
        ("/api/duplicates/merge", _paths("1", "3")),
        ("/api/duplicates/merge/undo", {"run_id": run_id}),
    ):
        r = _post(url, body, auth_token)
        assert r.status_code == 409
        assert r.json()["detail"].startswith("Rekordbox is running. Close it before ")
    assert live.live_db.fake.writes == writes


@pytest.mark.parametrize("url", ["merge", "merge/preview", "merge/undo"])
def test_live_routes_need_the_session_token(live: _LiveLibrary, url: str) -> None:
    r = _post(f"/api/duplicates/{url}", {**_paths("1", "2"), "run_id": "x"}, {})
    assert r.status_code == 401
    assert live.live_db.fake.writes == 0


def test_a_failed_live_merge_answers_500_in_plain_words(
    live: _LiveLibrary, auth_token: dict[str, str]
) -> None:
    live.live_db.fake.fail_at = {3}
    r = _post("/api/duplicates/merge", _paths("1", "2", "3"), auth_token)
    assert r.status_code == 500
    assert r.json()["detail"].endswith("The library is as it was before.")
