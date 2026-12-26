"""A new track must look in memory exactly as it does after the next library load.

``add_track`` cached only the fields it had just written. Until the next load the track
had no genre, no date added and no rating: a smart playlist on one of them missed it,
"Date added" sorted it last and a stick got it without a genre. The year and ISRC from
the file's tags and the stars of an XML import never reached master.db at all
(measured 2026-12-25, rbox 0.1.7 on a synthetic library).
"""

from __future__ import annotations

import copy
import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest

from app.library_source import LiveLibrarySource
from app.live_database import LiveRekordboxDB

_CREATED = dt.datetime(2026, 12, 25, 12, 0)


class _MasterDb:
    """rbox.MasterDb stand-in. Like rbox it hands out copies: only ``update_content`` stores."""

    def __init__(self) -> None:
        self.rows: dict[str, SimpleNamespace] = {}
        self.names: dict[str, dict[str, str]] = {"artist": {}, "album": {}, "genre": {}, "key": {}}
        self.refused_column: str | None = None

    def _named(self, table: str) -> list[SimpleNamespace]:
        return [SimpleNamespace(id=i, name=n) for n, i in self.names[table].items()]

    def get_artists(self) -> list[SimpleNamespace]:
        return self._named("artist")

    def get_albums(self) -> list[SimpleNamespace]:
        return self._named("album")

    def get_genres(self) -> list[SimpleNamespace]:
        return self._named("genre")

    def get_keys(self) -> list[SimpleNamespace]:
        return self._named("key")

    def get_labels(self) -> list[SimpleNamespace]:
        return []

    get_composers = get_remixers = get_lyricists = get_labels

    def get_contents(self) -> list[SimpleNamespace]:
        return [copy.copy(r) for r in self.rows.values()]

    def get_content_by_id(self, tid: str) -> SimpleNamespace | None:
        row = self.rows.get(str(tid))
        return copy.copy(row) if row else None

    def create_content(self, path: str) -> SimpleNamespace:
        ids = dict.fromkeys(("artist_id", "album_id", "genre_id", "label_id", "key_id"))
        cid = str(len(self.rows) + 1)
        self.rows[cid] = SimpleNamespace(
            id=cid, title="", commnt="", folder_path=path, bpm=0, length=0, file_type=0,
            rating=0, color_id=None, bit_rate=0, sample_rate=0, dj_play_count=0, subtitle=None,
            release_year=0, isrc=None, stock_date=None, created_at=_CREATED, image_path=None, **ids,
        )  # fmt: skip
        return copy.copy(self.rows[cid])

    def update_content(self, item: SimpleNamespace) -> None:
        column = self.refused_column
        if column and getattr(item, column) != getattr(self.rows[item.id], column):
            raise RuntimeError("database is locked")
        self.rows[item.id] = copy.copy(item)

    def _link(self, tid: str, table: str, name: str) -> None:
        ids = self.names[table]
        setattr(self.rows[tid], f"{table}_id", ids.setdefault(name, f"{table}-{len(ids) + 1}"))

    def update_content_artist(self, tid: str, name: str) -> None:
        self._link(tid, "artist", name)

    def update_content_album(self, tid: str, name: str) -> None:
        self._link(tid, "album", name)

    def update_content_genre(self, tid: str, name: str) -> None:
        self._link(tid, "genre", name)

    def update_content_key(self, tid: str, name: str) -> None:
        self._link(tid, "key", name)


@pytest.fixture
def master(monkeypatch: pytest.MonkeyPatch) -> _MasterDb:
    handle = _MasterDb()
    monkeypatch.setattr(LiveRekordboxDB, "db", property(lambda self: handle))
    return handle


def _load(live: LiveRekordboxDB) -> dict[str, dict[str, Any]]:
    live.track_to_tags, live.track_to_tag_ids = {}, {}
    live._load_metadata_maps()
    live._load_tracks()
    return live.tracks


@pytest.fixture
def live(master: _MasterDb) -> LiveRekordboxDB:
    db = LiveRekordboxDB("does-not-exist.db")
    _load(db)
    return db


# What ``ImportManager.process_import`` passes for a tagged file.
_IMPORT = {
    "path": "C:/music/new.mp3",
    "Title": "New One",
    "Artist": "Somebody New",
    "Album": "An Album",
    "Genre": "Hard Techno",
    "Comment": "abc",
    "ReleaseYear": 2024,
    "ISRC": "DEA012400001",
    "BPM": 150.0,
    "Key": "Am",
    "KeyID": 22,
    "TotalTime": 200.0,
}


def test_new_track_is_cached_the_way_a_load_reads_it(live: LiveRekordboxDB) -> None:
    tid = live.add_track(dict(_IMPORT))
    cached = dict(live.tracks[tid])

    loaded = _load(live)[tid]

    # beatGrid: a load fills it later. Artwork: "" or None, both mean no picture.
    assert {k: v for k, v in cached.items() if k not in ("beatGrid", "Artwork")} == {
        k: v for k, v in loaded.items() if k != "Artwork"
    }
    assert loaded["Genre"] == "Hard Techno"
    assert loaded["StockDate"] == "2026-12-25"
    assert (loaded["ReleaseYear"], loaded["ISRC"]) == (2024, "DEA012400001")


@pytest.mark.parametrize(
    ("prop", "operator", "value"),
    [("genre", "1", "Hard Techno"), ("stockDate", "1", "2026-12-25"), ("year", "1", "2024")],
)
def test_smart_playlists_see_a_new_track_at_once(
    live: LiveRekordboxDB, prop: str, operator: str, value: str
) -> None:
    tid = live.add_track(dict(_IMPORT))
    xml = (
        '<NODE Id="1" LogicalOperator="1" AutomaticUpdate="1">'
        f'<CONDITION PropertyName="{prop}" Operator="{operator}" ValueUnit="" '
        f'ValueLeft="{value}" ValueRight=""/></NODE>'
    )
    hits = [t["ID"] for t in live._get_smart_playlist_tracks(xml)]
    assert hits == [tid]


def test_a_stick_gets_genre_and_year_of_a_new_track(live: LiveRekordboxDB) -> None:
    tid = live.add_track(dict(_IMPORT))
    row = LiveLibrarySource(live).get_track(tid)
    assert row is not None
    assert (row["genre"], row["release_year"]) == ("Hard Techno", 2024)


def test_stars_of_an_xml_import_reach_the_library(live: LiveRekordboxDB, master: _MasterDb) -> None:
    tid = live.add_track({"path": "C:/music/new.mp3", "Title": "New One", "Rating": 4})
    assert master.rows[tid].rating == 4
    assert live.tracks[tid]["Rating"] == 4


def test_a_refused_year_does_not_fail_the_import(live: LiveRekordboxDB, master: _MasterDb) -> None:
    master.refused_column = "release_year"
    tid = live.add_track(dict(_IMPORT))
    assert live.tracks[tid]["ReleaseYear"] == 0  # what master.db holds, not what was asked for
    assert live.tracks[tid]["Genre"] == "Hard Techno"


@pytest.mark.parametrize("year", [None, "", "abcd", 0, -5])
def test_a_missing_or_broken_year_is_left_out(
    live: LiveRekordboxDB, master: _MasterDb, year: Any
) -> None:
    tid = live.add_track({**_IMPORT, "ReleaseYear": year, "ISRC": ""})
    assert master.rows[tid].release_year == 0
    assert master.rows[tid].isrc is None
