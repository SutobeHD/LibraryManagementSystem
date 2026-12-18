"""An imported track's analysis must reach master.db (B4, 0.1 core-loop test).

``add_track`` used to write only title / artist / album / genre / comment. After a
library reload the track showed BPM 0 and no key, the USB export wrote bpmx100 = 0 and
length = 0, and analyze-full refused the track (no AnalysisDataPath).

No real master.db: it is SQLCipher-encrypted. The rbox handle is a stand-in whose
integer columns reject C-long overflow like rbox does.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app import services
from app.live_database import LiveRekordboxDB

_UUID = "44d00cc2-7321-4a2e-88d7-fbcc7074c1b3"
_REL = "/PIONEER/USBANLZ/44d/00cc2-7321-4a2e-88d7-fbcc7074c1b3/ANLZ0000.DAT"


class _Row:
    def __init__(self, cid: str) -> None:
        self.id = cid
        self.uuid = _UUID
        self.title = ""
        self.commnt = ""
        self.folder_path = "C:/music/a.wav"
        self.bpm: int | None = None
        self.length: int | None = None
        self.analysed = 0
        self.analysis_data_path: str | None = None
        self.file_type = 0  # what rbox create_content leaves for an mp3
        self.bit_rate: int | None = None  # create_content leaves these three empty
        self.sample_rate: int | None = None
        self.bit_depth: int | None = None
        self.file_size: int | None = None


class _MasterDb:
    """rbox.MasterDb stand-in: one row, records every write."""

    def __init__(self, share: Path) -> None:
        self.share = share
        self.row = _Row("1")
        self.writes: list[tuple[str, Any]] = []
        self.refuse_update = False
        #: One ``djmdKey`` name per track already in the library (None = no key).
        self.library_keys: list[str | None] = []
        self.scans = 0

    def get_keys(self) -> list[SimpleNamespace]:
        names = sorted({k for k in self.library_keys if k})
        return [SimpleNamespace(id=f"k-{name}", name=name) for name in names]

    def get_contents(self) -> list[SimpleNamespace]:
        self.scans += 1
        return [SimpleNamespace(key_id=f"k-{k}" if k else None) for k in self.library_keys]

    def create_content(self, path: str) -> _Row:
        self.row.folder_path = path
        return self.row

    def get_content_by_id(self, tid: str) -> _Row | None:
        return self.row if str(tid) == "1" else None

    def update_content(self, item: _Row) -> None:
        if self.refuse_update:
            raise RuntimeError("database is locked")
        self.writes.append(
            (
                "update_content",
                (item.bpm, item.length, item.analysed, item.analysis_data_path, item.file_type),
            )
        )

    def update_content_key(self, tid: str, name: str) -> None:
        self.writes.append(("update_content_key", name))

    def update_content_artist(self, tid: str, name: str) -> None:
        self.writes.append(("update_content_artist", name))

    def share_directory(self) -> str:
        return str(self.share)


@pytest.fixture
def master(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _MasterDb:
    handle = _MasterDb(tmp_path / "share")
    monkeypatch.setattr(LiveRekordboxDB, "db", property(lambda self: handle))
    return handle


@pytest.fixture
def live(master: _MasterDb) -> LiveRekordboxDB:
    db = LiveRekordboxDB("does-not-exist.db")
    db.tracks = {}
    return db


_TRACK = {
    "path": "C:/music/a.wav",
    "Title": "T",
    "BPM": 127.66,
    "TotalTime": 185.6,
    "Key": "Am",
    "KeyID": 22,
}


def test_add_track_writes_bpm_length_and_key(live: LiveRekordboxDB, master: _MasterDb) -> None:
    tid = live.add_track(dict(_TRACK))

    assert tid == "1"
    assert master.row.bpm == 12766  # centi-BPM, as Rekordbox stores it
    assert master.row.length == 186  # whole seconds
    assert ("update_content_key", "Am") in master.writes
    assert live.tracks["1"]["BPM"] == 127.66
    assert live.tracks["1"]["TotalTime"] == 186.0
    assert live.tracks["1"]["Key"] == "Am"
    # analysed / AnalysisDataPath belong to the ANLZ files, not to this step
    assert master.row.analysed == 0
    assert master.row.analysis_data_path is None


@pytest.mark.parametrize(
    ("key", "key_id", "expected"),
    [
        ("C#m", 0, "Dbm"),  # engine spells sharps, Rekordbox flats
        ("F#", 0, "F#"),
        ("A#m", 0, "Bbm"),
        ("Unknown", 0, None),
        ("Am", 14, "Dbm"),  # the id wins over the text
    ],
)
def test_import_key_is_stored_in_rekordbox_spelling(
    live: LiveRekordboxDB, master: _MasterDb, key: str, key_id: int, expected: str | None
) -> None:
    live.add_track({**_TRACK, "Key": key, "KeyID": key_id})
    keys = [v for name, v in master.writes if name == "update_content_key"]
    assert keys == ([expected] if expected else [])


# A real library stored its keys in Camelot ("8A": 4900 of 5000 tracks); the import
# wrote the classic name of the same key next to them, and Rekordbox sorts and filters
# the key column by that text.
_CAMELOT_LIBRARY: list[str | None] = ["8A"] * 8 + ["7A", "Am", None]


def _key_writes(master: _MasterDb) -> list[str]:
    return [v for name, v in master.writes if name == "update_content_key"]


def test_import_into_a_camelot_library_stores_the_camelot_code(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    master.library_keys = list(_CAMELOT_LIBRARY)

    live.add_track({**_TRACK, "Camelot": "8A"})

    assert _key_writes(master) == ["8A"]
    assert live.tracks["1"]["Key"] == "8A"


def test_import_into_a_classic_library_keeps_the_classic_name(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    master.library_keys = ["Am", "Dm", "F#", "8A", None]

    live.add_track({**_TRACK, "Camelot": "8A"})

    assert _key_writes(master) == ["Am"]
    assert live.tracks["1"]["Key"] == "Am"


@pytest.mark.parametrize("camelot", [None, "", "8", "8a", "7A"])
def test_import_without_a_usable_camelot_code_stores_the_classic_name(
    live: LiveRekordboxDB, master: _MasterDb, camelot: str | None
) -> None:
    master.library_keys = list(_CAMELOT_LIBRARY)

    live.add_track({**_TRACK, "Camelot": camelot})  # key id 22 = A minor = "8A"

    assert _key_writes(master) == ["Am"]


def test_import_key_read_from_the_text_follows_the_notation_too(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    master.library_keys = list(_CAMELOT_LIBRARY)

    live.add_track({**_TRACK, "Key": "C#m", "KeyID": 0, "Camelot": "12A"})

    assert _key_writes(master) == ["12A"]


def test_imports_and_a_reanalysis_read_the_library_notation_once(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    master.library_keys = list(_CAMELOT_LIBRARY)

    live.add_track({**_TRACK, "Camelot": "8A"})
    live.add_track({**_TRACK, "Camelot": "8A"})
    live.get_analysis_writer()._update_db("1", {"bpm": 126.0, "key_id": 15, "camelot": "7A"})

    assert _key_writes(master) == ["8A", "8A", "7A"]
    assert master.scans == 1  # not one 5000-row read per track


def test_library_reload_reads_the_notation_again(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    for step in (
        "_load_metadata_maps",
        "_load_mytags",
        "_load_tracks",
        "_load_playlists",
        "_load_playlist_tracks",
        "_load_cues",
        "_finalize_ui_metadata",
        "_start_beatgrid_background_load",
    ):
        monkeypatch.setattr(LiveRekordboxDB, step, lambda self: None)
    master.library_keys = list(_CAMELOT_LIBRARY)
    live.add_track({**_TRACK, "Camelot": "8A"})

    master.library_keys = ["Am", "Dm"]  # re-analysed in Rekordbox under the other notation
    assert live.load() is True
    live.add_track({**_TRACK, "Camelot": "8A"})

    assert _key_writes(master) == ["8A", "Am"]
    assert master.scans == 2


def test_refused_analysis_write_leaves_the_cache_at_what_master_db_holds(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    master.refuse_update = True
    # update_track_metadata refuses too (same handle) - that path already raises,
    # so only the analysis columns are exercised here.
    track = {k: v for k, v in _TRACK.items() if k != "Title"}

    tid = live.add_track(track)

    assert tid == "1"
    assert live.tracks["1"]["BPM"] == 0.0  # not 127.66: master.db never got it
    assert live.tracks["1"]["TotalTime"] == 0.0


def _content_writes(master: _MasterDb) -> list[tuple[Any, ...]]:
    return [v for name, v in master.writes if name == "update_content"]


@pytest.mark.parametrize(
    ("name", "code"),
    [
        ("a.mp3", 1),  # create_content left 0, Rekordbox writes 1
        ("a.MP3", 1),
        ("a.m4a", 4),
        ("a.flac", 5),
        ("a.wav", 11),
        ("a.aiff", 12),
        ("a.aif", 12),
    ],
)
def test_import_sets_file_type_in_the_same_write_as_bpm_and_length(
    live: LiveRekordboxDB, master: _MasterDb, name: str, code: int
) -> None:
    track = {k: v for k, v in _TRACK.items() if k != "Title"}  # no text-metadata write
    live.add_track({**track, "path": f"C:/music/{name}"})

    assert master.row.file_type == code
    assert _content_writes(master) == [(12766, 186, 0, None, code)]  # one update_content


def test_import_without_analysis_still_writes_the_file_type(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    live.add_track({"path": "C:/music/a.mp3"})

    assert _content_writes(master) == [(None, None, 0, None, 1)]
    assert live.tracks["1"]["BPM"] == 0.0


@pytest.mark.parametrize("suffix", [".ogg", ".opus", ".wma", ".aac", ".alac", ""])
def test_import_of_a_file_type_rbox_does_not_know_is_refused_before_rbox(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    # rbox 0.1.7 create_content panics on these and takes the whole backend down.
    def _aborts(path: str) -> None:
        raise AssertionError(f"real rbox aborts the process here: {path}")

    monkeypatch.setattr(master, "create_content", _aborts)
    with pytest.raises(ValueError, match="cannot hold"):
        live.add_track({"path": f"C:/music/a{suffix}"})

    assert master.writes == [] and live.tracks == {}


@pytest.mark.parametrize("name", ["a.mp3", "a.M4A", "a.mp4", "a.flac", "a.wav", "a.aif", "a.AIFF"])
def test_file_types_rbox_knows_are_not_refused(name: str) -> None:
    assert LiveRekordboxDB.import_refusal(f"C:/music/{name}") is None


def test_import_writes_bitrate_sample_rate_and_bit_depth_of_the_file(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    track = {k: v for k, v in _TRACK.items() if k != "Title"}
    live.add_track({**track, "Bitrate": 2116, "SampleRate": 44100, "BitDepth": 24})

    row = master.row
    assert (row.bit_rate, row.sample_rate, row.bit_depth) == (2116, 44100, 24)
    assert (live.tracks["1"]["Bitrate"], live.tracks["1"]["SampleRate"]) == (2116, 44100)
    assert len(_content_writes(master)) == 1  # the same write as BPM and length


def test_import_without_audio_values_leaves_the_columns_empty(
    live: LiveRekordboxDB, master: _MasterDb
) -> None:
    live.add_track({**_TRACK, "Bitrate": 0, "SampleRate": "", "BitDepth": None})

    row = master.row
    assert (row.bit_rate, row.sample_rate, row.bit_depth) == (None, None, None)


def test_import_file_type_never_follows_old_library_rows(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Older builds wrote AIFF = 6 into existing rows; the import must not copy it.
    old_rows = [SimpleNamespace(key_id=None, file_type=6, folder_path="C:/x.aiff")] * 5
    monkeypatch.setattr(master, "get_contents", lambda: old_rows)

    live.add_track({**_TRACK, "path": "C:/music/a.aiff"})

    assert master.row.file_type == 12


def test_file_size_follows_the_tags_the_import_writes(
    live: LiveRekordboxDB, master: _MasterDb, tmp_path: Path
) -> None:
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"x" * 1000)
    master.row.file_size = 900  # what create_content read before the tags went in
    live.refresh_file_size("1", audio)
    assert master.row.file_size == 1000 and len(_content_writes(master)) == 1
    live.refresh_file_size("1", audio)  # already right: no second write
    assert len(_content_writes(master)) == 1
    live.refresh_file_size("1", tmp_path / "gone.mp3")  # logged, the import goes on
    assert master.row.file_size == 1000


def _fake_anlz_writer(written: list[dict[str, Any]], with_dat: bool = True):
    def _write(**kw: Any) -> dict[str, str]:
        written.append(kw)
        out = {}
        if with_dat:
            dat = Path(kw["anlz_dir"]) / f"{kw['filename_base']}.DAT"
            dat.write_bytes(b"PMAI")
            out["dat"] = str(dat)
        return out

    return _write


def test_attach_import_anlz_uses_rekordbox_share_layout(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[dict[str, Any]] = []
    monkeypatch.setattr("app.anlz_writer.write_anlz_files", _fake_anlz_writer(written))

    rel = live.attach_import_anlz("1", {"status": "ok", "bpm": 128.0})

    expected_dir = master.share / "PIONEER" / "USBANLZ" / "44d" / _UUID[3:]
    assert rel == _REL
    assert Path(written[0]["anlz_dir"]) == expected_dir.resolve()
    assert (expected_dir / "ANLZ0000.DAT").is_file()
    assert master.row.analysis_data_path == _REL
    assert master.row.analysed == 105


def test_attach_import_anlz_records_nothing_without_a_dat(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "app.anlz_writer.write_anlz_files", _fake_anlz_writer(written, with_dat=False)
    )

    assert live.attach_import_anlz("1", {"status": "ok"}) is None
    assert master.row.analysis_data_path is None
    assert master.row.analysed == 0
    assert master.writes == []


def test_attach_import_anlz_removes_its_files_when_master_db_refuses(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[dict[str, Any]] = []
    monkeypatch.setattr("app.anlz_writer.write_anlz_files", _fake_anlz_writer(written))
    master.refuse_update = True

    assert live.attach_import_anlz("1", {"status": "ok"}) is None
    assert master.writes == []  # nothing landed in master.db
    assert not (master.share / "PIONEER" / "USBANLZ" / "44d").exists()  # no orphan trio


def test_attach_import_anlz_never_replaces_a_recorded_path(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    master.row.analysis_data_path = "/PIONEER/USBANLZ/abc/rekordbox-own/ANLZ0000.DAT"
    written: list[dict[str, Any]] = []
    monkeypatch.setattr("app.anlz_writer.write_anlz_files", _fake_anlz_writer(written))

    assert live.attach_import_anlz("1", {"status": "ok"}) is None
    assert written == []
    assert master.writes == []


def test_attach_import_anlz_refuses_a_uuid_that_escapes_the_share(
    live: LiveRekordboxDB, master: _MasterDb, monkeypatch: pytest.MonkeyPatch
) -> None:
    master.row.uuid = "../../evil"
    written: list[dict[str, Any]] = []
    monkeypatch.setattr("app.anlz_writer.write_anlz_files", _fake_anlz_writer(written))

    assert live.attach_import_anlz("1", {"status": "ok"}) is None
    assert written == []


# --- import pipeline --------------------------------------------------------------


class _Facade:
    """The ``db`` facade as ``ImportManager.process_import`` sees it in live mode."""

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.playlists: list[dict[str, Any]] = [{"ID": "p1", "Name": "Import"}]
        self.added: list[dict[str, Any]] = []
        self.attached: list[tuple[str, dict[str, Any]]] = []
        self.sizes: list[tuple[str, int]] = []

    def add_track(self, track_data: dict[str, Any]) -> str:
        self.added.append(track_data)
        return "1"

    def attach_import_anlz(self, tid: str, result: dict[str, Any]) -> str:
        self.attached.append((tid, result))
        return _REL

    def refresh_file_size(self, tid: str, path: Path) -> None:
        self.sizes.append((tid, path.stat().st_size))

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return [{"ID": "1"}]  # already in "Import": no XML auto-export side effect


_FULL = {
    "status": "ok",
    "bpm": 128.0,
    "key": "Am",
    "camelot": "8A",
    "key_id": 22,
    "duration": 60.0,
    "beats": [{"time_ms": 500, "tempo": 12800, "beat_number": 1}],
}


@pytest.mark.parametrize("mode", ["live", "xml"])
def test_import_puts_anlz_in_the_share_in_live_mode_never_next_to_the_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    audio = tmp_path / "music" / "a.wav"
    audio.parent.mkdir()
    audio.write_bytes(b"RIFF")
    facade = _Facade(mode)
    companion: list[Path] = []
    monkeypatch.setattr(services, "db", facade)
    monkeypatch.setattr(services, "REKORDBOX_ROOT", tmp_path / "rb" / "rekordbox")
    monkeypatch.setattr("app.audio_tags.read_tags", lambda p: {"title": "T"})
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": False})
    monkeypatch.setattr(
        "app.anlz_sidecar.write_companion_anlz",
        lambda p, r=None, depth="rekordbox": companion.append(p),
    )

    monkeypatch.setattr(
        "app.library_format_swap._probe_row_audio",
        lambda p: {"bit_rate": 1411, "sample_rate": 44100, "bit_depth": 16},
    )

    tid, _ = services.ImportManager.process_import(audio, analysis_result=dict(_FULL))

    assert tid == "1"
    sent = facade.added[0]
    assert (sent["BPM"], sent["TotalTime"], sent["KeyID"]) == (128.0, 60.0, 22)
    assert (sent["Bitrate"], sent["SampleRate"], sent["BitDepth"]) == (1411, 44100, 16)
    if mode == "live":
        assert facade.attached == [("1", _FULL)]
        assert companion == []
    else:
        assert facade.attached == []
        assert companion == [audio]
    assert not (audio.parent / ".lms_anlz").exists()


@pytest.mark.parametrize(
    "result",
    [
        {**_FULL, "beats": []},  # analysis ran but found nothing
        {**_FULL, "status": "error"},
        {k: v for k, v in _FULL.items() if k != "status"},
    ],
)
def test_import_never_attaches_anlz_from_an_unusable_analysis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: dict[str, Any]
) -> None:
    # analysed=105 makes Rekordbox trust the files and never re-analyse the track.
    audio = tmp_path / "music" / "a.wav"
    audio.parent.mkdir()
    audio.write_bytes(b"RIFF")
    facade = _Facade("live")
    monkeypatch.setattr(services, "db", facade)
    monkeypatch.setattr(services, "REKORDBOX_ROOT", tmp_path / "rb" / "rekordbox")
    monkeypatch.setattr("app.audio_tags.read_tags", lambda p: {"title": "T"})
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": False})

    services.ImportManager.process_import(audio, analysis_result=result)

    assert facade.attached == []


@pytest.mark.parametrize(("tags_on", "written"), [(True, True), (True, False), (False, True)])
def test_import_updates_the_file_size_only_after_a_tag_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tags_on: bool, written: bool
) -> None:
    """PC proof 2026-12-19: row 9479431 B, file 9489955 B with "write tags to files" on."""
    audio = tmp_path / "music" / "a.wav"
    audio.parent.mkdir()
    audio.write_bytes(b"RIFF")
    facade = _Facade("live")

    def _write_tags(p: Path, updates: dict[str, Any], **kw: Any) -> bool:
        if written:
            p.write_bytes(p.read_bytes() + b"tags")
        return written

    monkeypatch.setattr(services, "db", facade)
    monkeypatch.setattr(services, "REKORDBOX_ROOT", tmp_path / "rb" / "rekordbox")
    monkeypatch.setattr("app.audio_tags.read_tags", lambda p: {"title": "T"})
    monkeypatch.setattr("app.audio_tags.write_tags", _write_tags)
    monkeypatch.setattr(services.SettingsManager, "load", lambda: {"write_tags_to_files": tags_on})

    services.ImportManager.process_import(audio, analysis_result=dict(_FULL))

    assert facade.sizes == ([("1", 8)] if tags_on and written else [])
