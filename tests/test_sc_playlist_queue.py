"""A playlist download: limited parallel work, no second import, SoundCloud's order.

Before: 60 tracks started 60 download threads and 60 analyses at once, a track the
library already held came in twice, the local list had the order the downloads ended in,
and a forced second click started a second download beside the running one.
"""

from __future__ import annotations

import os
import random
import sqlite3
import struct
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app import database, download_registry, soundcloud_api, soundcloud_auth
from app import soundcloud_downloader as dl
from app.quality_audit import origins, scanner, store
from app.sc_library_link import LibraryIndex
from app.slot_queue import SlotQueue

ENDS = {"Completed", "Import Failed", "Analysis Failed", "Failed", "Error", "Skipped", "Linked"}


class _Db:
    """One or more playlists; add appends, reorder counts places without the moved track."""

    def __init__(self) -> None:
        self.members: dict[str, list[str]] = {}
        self.moves = 0

    def get_playlist_track_ids(self, pid: str) -> list[str]:
        return list(self.members[pid])

    def get_playlist_tracks(self, pid: str) -> list[dict[str, Any]]:
        return [{"id": t} for t in self.members[pid]]

    def add_track_to_playlist(self, pid: str, tid: str) -> bool:
        self.members[pid].append(tid)
        return True

    def reorder_playlist_track(self, pid: str, tid: str, index: int) -> bool:
        self.moves += 1
        self.members[pid].remove(tid)
        self.members[pid].insert(index, tid)
        return True


@pytest.fixture
def db(monkeypatch, tmp_path) -> _Db:
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    download_registry.init_registry()
    fake = _Db()

    def find_or_create(_engine, name):
        fake.members.setdefault(name, [])
        return name

    monkeypatch.setattr(database, "db", fake)
    monkeypatch.setattr(
        soundcloud_api.SoundCloudSyncEngine, "find_or_create_playlist", find_or_create
    )
    return fake


@pytest.fixture
def downloader(db, monkeypatch) -> dl.SoundCloudDownloader:
    d = dl.SoundCloudDownloader()
    monkeypatch.setattr(d, "_write_companion_anlz", lambda *_a: None)
    return d


def _request(d: dl.SoundCloudDownloader, sc_id: str, **kw: Any) -> str:
    args = {
        "sc_permalink_url": f"https://soundcloud.com/a/{sc_id}",
        "title": f"T{sc_id}",
        "artist": "A",
        "downloadable": False,
        "sc_playlist_title": "List",
        "duration_ms": 200_000,
    }
    return d.download_track(sc_track_id=sc_id, **{**args, **kw})


def _wait_all(d: dl.SoundCloudDownloader, ids: list[str], timeout: float = 20) -> list[str]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        states = [(d.get_task_status(t) or {}).get("status") for t in ids]
        if all(s in ENDS for s in states):
            return states
        time.sleep(0.01)
    raise AssertionError(states)


class _Gauge:
    """How many run at once, and the most there were."""

    def __init__(self) -> None:
        self.lock, self.now, self.peak = threading.Lock(), 0, 0

    def __enter__(self) -> None:
        with self.lock:
            self.now += 1
            self.peak = max(self.peak, self.now)

    def __exit__(self, *_exc: object) -> None:
        with self.lock:
            self.now -= 1


@pytest.fixture
def pipeline(downloader, monkeypatch, tmp_path):
    """Network, analysis and import faked with random run times; the queues are real."""
    loads, analyses = _Gauge(), _Gauge()
    loaded: list[str] = []
    rng = random.Random(7)
    downloader.go = threading.Event()  # a test may clear it to hold every download
    downloader.go.set()

    def do_download(task_id, *, sc_track_id, sc_playlist_title, sc_order=None, **_kw):
        with loads:
            assert downloader.go.wait(10)
            time.sleep(rng.uniform(0.02, 0.15))
            loaded.append(sc_track_id)
            if sc_track_id == "bad":
                raise OSError("connection reset")
        file = tmp_path / f"{sc_track_id}.aiff"
        file.write_bytes(b"FORM")
        downloader._trigger_analysis_async(
            sc_track_id, file, sc_playlist_title, task_id=task_id, sc_order=sc_order
        )

    class Panic(BaseException):  # as pyo3's PanicException
        pass

    def analyse(path, **_kw):
        with analyses:
            time.sleep(0.002)
            if Path(path).stem == "panic":
                raise Panic("rust")
        return {"bpm": 120.0, "key": "1A"}

    from app import analysis_engine

    monkeypatch.setattr(analysis_engine, "run_full_analysis", analyse)
    monkeypatch.setattr(downloader, "_do_download", do_download)
    monkeypatch.setattr(
        downloader, "_auto_import", lambda path, **_kw: (f"9{Path(path).stem}", None)
    )
    return loads, analyses, loaded


def test_thirty_tracks_never_pass_the_limits_and_a_crash_frees_its_slot(
    downloader, db, pipeline
) -> None:
    loads, analyses, _loaded = pipeline
    order = [str(i) for i in range(30)]
    order[4], order[9] = "bad", "panic"

    started = time.monotonic()
    ids = [_request(downloader, sc_id, sc_order=order) for sc_id in order]
    assert time.monotonic() - started < 5
    waiting = [downloader.get_task_status(t)["stage_history"][0]["stage"] for t in ids]
    assert waiting == ["Queued"] * 30

    states = _wait_all(downloader, ids)
    assert states.count("Completed") == 28
    assert states[4] in ENDS - {"Completed"} and states[9] == "Analysis Failed"
    assert loads.peak == dl.MAX_PARALLEL_DOWNLOADS
    assert analyses.peak == dl.MAX_PARALLEL_ANALYSES
    # SoundCloud's order, whatever finished first.
    assert db.members["List"] == [f"9{i}" for i in order if i not in ("bad", "panic")]


def test_a_single_track_goes_before_the_waiting_playlist() -> None:
    queue, gate, ran = SlotQueue("t", 1), threading.Event(), []
    queue.submit(gate.wait)
    for n in range(3):
        queue.submit(lambda n=n: ran.append(n))
    done = threading.Event()
    queue.submit(lambda: ran.append("single"), first=True)
    queue.submit(done.set)
    gate.set()
    assert done.wait(5)
    assert ran == ["single", 0, 1, 2]


def test_a_second_click_starts_nothing_twice_and_adds_nothing(downloader, db, pipeline) -> None:
    _loads, _analyses, loaded = pipeline
    order = [str(i) for i in range(12)]
    downloader.go.clear()
    ids = [_request(downloader, i, sc_order=order) for i in order]
    # A forced second click while all of them wait or run.
    assert not any(download_registry.delete_finished(i) for i in order)
    ids += [_request(downloader, i, sc_order=order) for i in order]
    assert all(downloader.get_task_status(t)["already_running"] for t in ids[12:])
    downloader.go.set()
    assert len(set(ids)) == len(ids)  # the running card is not overwritten
    _wait_all(downloader, ids)
    assert sorted(loaded) == sorted(order)
    assert db.members["List"] == [f"9{i}" for i in order]

    again = [_request(downloader, i, sc_order=order) for i in order]
    assert _wait_all(downloader, again) == ["Linked"] * 12
    assert db.members["List"] == [f"9{i}" for i in order]
    assert len(loaded) == 12


def test_a_waiting_track_gets_its_token_when_it_starts(downloader, db, monkeypatch) -> None:
    """A token lives about an hour; the last tracks of a long list wait longer."""
    current = {"token": "old"}
    gate, used = threading.Event(), {}

    def do_download(*, task_id, sc_track_id, auth_token, **_kw):
        used[sc_track_id] = auth_token
        assert gate.wait(10)
        downloader._update_task(task_id, status="Completed")

    monkeypatch.setattr(downloader, "_do_download", do_download)
    order = [str(i) for i in range(dl.MAX_PARALLEL_DOWNLOADS + 1)]
    ids = [
        _request(downloader, i, sc_order=order, get_token=lambda: current["token"]) for i in order
    ]
    deadline = time.monotonic() + 10
    while len(used) < dl.MAX_PARALLEL_DOWNLOADS and time.monotonic() < deadline:
        time.sleep(0.01)
    current["token"] = "new"
    gate.set()
    _wait_all(downloader, ids)
    assert used == {**dict.fromkeys(order[:-1], "old"), order[-1]: "new"}


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (soundcloud_api.AuthExpiredError("gone"), "neu anmelden"),
        (soundcloud_auth.TransientRefreshError("offline"), "Später"),
    ],
)
def test_without_a_token_nothing_is_downloaded(downloader, db, pipeline, error, says) -> None:
    """Going on without it took the lossy stream for an offered original."""
    _loads, _analyses, loaded = pipeline

    def no_token() -> str:
        raise error

    ended: list[tuple] = []
    task_id = _request(
        downloader,
        "1",
        downloadable=True,
        get_token=no_token,
        on_complete=lambda *a: ended.append(a),
    )
    assert _wait_all(downloader, [task_id]) == ["Failed"]
    assert says in downloader.get_task_status(task_id)["error"]
    assert loaded == [] and download_registry.get_record("1")["status"] == "failed"
    # Signed in again: a second click downloads it.
    again = _request(downloader, "1", downloadable=True, get_token=lambda: "tok")
    assert _wait_all(downloader, [again]) == ["Completed"]
    assert ended == [(task_id, False, None)]


def test_a_track_in_flight_for_one_list_lands_in_the_other_one_too(
    downloader, db, pipeline
) -> None:
    first = _request(downloader, "7", sc_playlist_title="One", sc_order=["7"])
    second = _request(downloader, "7", sc_playlist_title="Two", sc_order=["7"])
    _wait_all(downloader, [first, second])
    assert db.members == {"One": ["97"], "Two": ["97"]}


@pytest.mark.parametrize("status", ["downloading", "downloaded", "analyzing"])
def test_force_leaves_a_row_in_flight(db, status) -> None:
    download_registry.register_download(sc_track_id="1", title="t", artist="a", status=status)
    assert download_registry.delete_finished("1") is False
    assert download_registry.get_record("1")["status"] == status


@pytest.mark.parametrize("status", ["analyzed", "failed", "import_failed"])
def test_force_drops_a_finished_row(db, status) -> None:
    download_registry.register_download(sc_track_id="1", title="t", artist="a", status=status)
    assert download_registry.delete_finished("1") is True
    assert download_registry.get_record("1") is None
    assert download_registry.delete_finished("1") is False  # nothing there: nothing reset


# ── Library link ────────────────────────────────────────────────────────────


def _library(tmp_path: Path, **over: Any) -> LibraryIndex:
    file = tmp_path / over.pop("name", "local.mp3")
    file.write_bytes(b"x")
    row = {
        "Title": "Night  Drive",
        "Artist": "Lena K",
        "path": str(file),
        "TotalTime": 200.0,
        "Bitrate": 320,
        "BPM": 124.0,
        "Key": "8A",
    }
    return LibraryIndex({"77": {**row, **over}})


_SC = {"title": "night drive", "artist": "LENA K", "duration_ms": 201_500}


def _again(index: LibraryIndex) -> LibraryIndex:
    """The same library at the next playlist request."""
    scanner.clear_caches()
    fresh = LibraryIndex({})
    fresh._by_key = index._by_key
    return fresh


def _pcm(path: Path, seed: int = 0, tag: bytes = b"") -> Path:
    """An AIFF with its own audio per ``seed``; ``tag`` is a text chunk in front of it."""
    audio = random.Random(seed).randbytes(200_000)
    chunks = b"".join(
        name + struct.pack(">I", len(data)) + data
        for name, data in ((b"COMM", bytes(18)), (b"NAME", tag), (b"SSND", bytes(8) + audio))
        if data
    )
    path.write_bytes(b"FORM" + struct.pack(">I", len(chunks) + 4) + b"AIFF" + chunks)
    return path


@pytest.mark.parametrize(
    ("over", "asked", "hit"),
    [
        ({}, {}, True),
        ({}, {"title": "Lena K \u2013 Night Drive"}, True),  # the uploader in the title
        ({"name": "a.flac", "Bitrate": 0}, {}, True),
        ({}, {"artist": "Lena"}, False),
        ({}, {"title": "Night Drive (Remix)"}, False),
        ({}, {"title": "Other - Night Drive"}, False),
        ({}, {"duration_ms": 203_000}, False),
        ({}, {"duration_ms": 0}, False),
        ({"TotalTime": 0}, {}, False),
        ({"Bitrate": 192}, {}, False),
        ({"Bitrate": 0}, {}, False),
        ({"path": "/gone/x.mp3"}, {}, False),
        ({"Artist": ""}, {"artist": ""}, False),
    ],
)
def test_only_a_certain_match_in_good_quality_counts(tmp_path, over, asked, hit) -> None:
    found = _library(tmp_path, **over).find(**{**_SC, **asked})
    assert (found is not None) is hit


@pytest.mark.parametrize(
    ("name", "kbps", "hit"),
    [
        ("weak.m4a", 96, False),
        ("cover.M4A", 205, False),  # AAC 160 with a large cover
        ("good.m4a", 250, True),  # AAC 256 averages a little below or above it
        ("alac.m4a", 900, True),
        ("weak.aac", 128, False),
        ("gone.m4a", None, False),
    ],
)
def test_an_aac_file_counts_with_its_real_rate(tmp_path, name, kbps, hit) -> None:
    """Rekordbox stores 1411 for every .m4a, also for one of 96 kbps."""
    index = _library(tmp_path, name=name, Bitrate=1411, TotalTime=2.0)
    file = tmp_path / name
    if kbps is None:
        file.unlink()
    else:
        file.write_bytes(bytes(kbps * 1000 * 2 // 8))
    found = index.find(**{**_SC, "duration_ms": 2_000})
    assert (found.bitrate if found else None) == (kbps if hit else None)


def _wav_bytes(tag: int, kbps: int, seconds: float, data_size: int | None = None) -> bytes:
    """``data_size``: what the header says instead of the real amount of audio."""
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, tag, 2, 44100, kbps * 125, 1, 0)
    data = bytes(int(kbps * 125 * seconds))
    size = len(data) if data_size is None else data_size
    body = b"WAVE" + fmt + struct.pack("<4sI", b"data", size) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


@pytest.mark.parametrize(
    ("tag", "kbps", "hit"), [(0x55, 128, False), (0x55, 320, True), (0x01, 1411, True)]
)
def test_an_mp3_inside_a_wav_counts_with_its_real_rate(tmp_path, tag, kbps, hit) -> None:
    """The row says 1411 and the extension lossless; the format tag says MP3."""
    index = _library(tmp_path, name="a.wav", Bitrate=1411, TotalTime=2.0)
    (tmp_path / "a.wav").write_bytes(_wav_bytes(tag, kbps, 2.0))
    found = index.find(**{**_SC, "duration_ms": 2_000})
    assert (found is not None) is hit
    if found is not None:
        assert found.lossless is (tag == 0x01)
        assert found.bitrate == kbps


def _mp3_bytes(kbps: int, seconds: float, cover: int = 0) -> bytes:
    """MP3 frames behind an ID3v2 tag that holds ``cover`` bytes."""
    tag = b""
    if cover:
        tag = b"ID3\x03\x00\x00" + bytes(cover >> n & 0x7F for n in (21, 14, 7, 0)) + bytes(cover)
    return tag + b"\xff\xfb\x90\x00" + bytes(int(kbps * 125 * seconds))


@pytest.mark.parametrize(("kbps", "rate"), [(128, None), (320, 320)])
def test_the_cover_of_an_mp3_named_wav_is_no_audio(tmp_path, kbps, rate) -> None:
    index = _library(tmp_path, name="a.wav", Bitrate=1411, TotalTime=20.0)
    (tmp_path / "a.wav").write_bytes(_mp3_bytes(kbps, 20.0, cover=400_000))
    found = index.find(**{**_SC, "duration_ms": 20_000})
    assert (found.bitrate if found else None) == rate


def test_a_wav_named_file_that_is_only_a_tag_is_a_miss(tmp_path) -> None:
    index = _library(tmp_path, name="a.wav", Bitrate=1411, TotalTime=10.0)
    (tmp_path / "a.wav").write_bytes(_mp3_bytes(0, 0, cover=400_000)[:-4])
    assert index.find(**{**_SC, "duration_ms": 10_000}) is None


@pytest.mark.parametrize("data_size", [0, 0xFFFFFFFF])
@pytest.mark.parametrize(("seconds", "hit"), [(20.0, True), (10.0, False)])
def test_a_wav_whose_writer_left_the_size_open_counts_by_its_audio(
    tmp_path, data_size, seconds, hit
) -> None:
    index = _library(tmp_path, name="a.wav", Bitrate=1411, TotalTime=20.0)
    (tmp_path / "a.wav").write_bytes(_wav_bytes(0x01, 1411, seconds, data_size))
    found = index.find(**{**_SC, "duration_ms": 20_000})
    assert (found is not None and found.lossless) is hit


@pytest.mark.parametrize(("part", "hit"), [(0.8, False), (0.98, True), (1.0, True)])
def test_an_mp3_inside_a_wav_that_breaks_off_is_a_miss(tmp_path, part, hit) -> None:
    """80 % of an MP3 320 is as large as a whole MP3 256; an average rate may be a bit off."""
    index = _library(tmp_path, name="a.wav", Bitrate=1411, TotalTime=200.0)
    (tmp_path / "a.wav").write_bytes(_wav_bytes(0x55, 320, 200.0 * part))
    assert (index.find(**_SC) is not None) is hit


@pytest.fixture
def origin_store(tmp_path, monkeypatch):
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality.db"))
    store.close()
    scanner.clear_caches()
    yield
    store.close()


def test_an_mp3_of_256_kbps_inside_a_wav_survives_the_whole_second_of_its_row(tmp_path) -> None:
    """200.6 s stored as 201: size / length says 255."""
    index = _library(tmp_path, name="a.wav", Bitrate=1411, TotalTime=201.0)
    (tmp_path / "a.wav").write_bytes(_wav_bytes(0x55, 256, 200.6))
    assert index.find(**_SC) is not None
    (tmp_path / "a.wav").write_bytes(_wav_bytes(0x55, 224, 200.6))
    assert _again(index).find(**_SC) is None


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"garbage" * 1_000_000,
        b"RIFF\x00\x00\x00\x00WAVE",
        _wav_bytes(0x01, 1411, 0),  # a header and no audio
        _wav_bytes(0x01, 1411, 2.0),  # 2 of 200 s
        None,
    ],
    ids=["empty", "garbage", "no-format", "no-audio", "cut-off", "gone"],
)
def test_a_wav_that_holds_no_audio_is_a_miss(tmp_path, content) -> None:
    index = _library(tmp_path, name="a.wav", Bitrate=1411)
    if content is None:
        (tmp_path / "a.wav").unlink()
    else:
        (tmp_path / "a.wav").write_bytes(content)
    assert index.find(**_SC) is None


@pytest.mark.parametrize(
    ("name", "origin", "rate"),
    [
        ("a.aiff", ("mp3", 128), None),
        ("a.aiff", ("mp3", 224), None),
        ("a.aiff", ("mp3", 255), 255),  # 256, estimated from size and whole seconds
        ("a.aiff", ("mp3", 320), 320),
        ("a.aiff", ("mp3", None), None),
        ("a.aiff", ("aac", 192), None),  # tier B, but below the stream
        ("a.aiff", ("aac", 230), None),
        ("a.aiff", ("aac", 248), 248),
        ("a.aiff", ("aac", None), None),
        ("a.aiff", ("opus", 128), None),
        ("a.aiff", ("aac", 256), 256),  # no gain in the stream: as good as it gets
        ("a.m4a", ("mp3", 245), None),  # the MP3 decides by the limit for MP3
        ("a.aiff", None, 1411),
        ("a.m4a", ("mp3", 128), None),  # Apple Lossless made from an MP3
        ("a.mp3", ("mp3", 128), None),  # encoded up to 320
    ],
)
def test_a_file_made_from_a_lossy_one_counts_with_the_rate_of_its_original(
    tmp_path, origin_store, name, origin, rate
) -> None:
    index = _library(tmp_path, name=name, Bitrate=320 if name == "a.mp3" else 1411)
    file = tmp_path / name
    if name == "a.m4a":
        with file.open("wb") as f:
            f.truncate(900 * 125 * 200)
    if origin is not None:
        origins.record(str(file), "77", origins.Origin(*origin, "old.mp3"))
    found = index.find(**_SC)
    assert (found.bitrate if found else None) == rate


def _aiff_library(path: Path, tid: str = "77") -> LibraryIndex:
    row = {"Title": "Night Drive", "Artist": "Lena K", "TotalTime": 200.0, "Bitrate": 1411}
    return LibraryIndex({tid: {**row, "path": str(path)}})


def test_a_purchased_file_in_the_place_of_a_converted_one_counts(tmp_path, origin_store) -> None:
    file = _pcm(tmp_path / "a.aiff", seed=1)
    origins.record(str(file), "77", origins.Origin("mp3", 128, "a.mp3"))
    assert _aiff_library(file).find(**_SC) is None
    _pcm(file, seed=2)
    scanner.clear_caches()
    assert _aiff_library(file).find(**_SC) is not None


def test_a_converted_file_stays_one_after_a_tag_write_or_a_rename(tmp_path, origin_store) -> None:
    file = _pcm(tmp_path / "a.aiff", seed=1)
    origins.record(str(file), "77", origins.Origin("mp3", 128, "a.mp3"))
    _pcm(file, seed=1, tag=b"a longer title")
    scanner.clear_caches()
    assert _aiff_library(file).find(**_SC) is None
    new = file.rename(tmp_path / "b.aiff")
    assert _aiff_library(new).find(**_SC) is None


def test_an_original_beside_the_file_counts_without_a_record(tmp_path, origin_store) -> None:
    """Converted before the app kept records: only the ``.backup-`` file tells."""
    file = _pcm(tmp_path / "a.aiff")
    with (tmp_path / "a.mp3.backup-20260501-100000").open("wb") as f:
        f.truncate(128 * 125 * 200)
    assert _aiff_library(file).find(**_SC) is None


def test_the_cover_of_an_original_beside_the_file_is_no_audio(tmp_path, origin_store) -> None:
    file = _pcm(tmp_path / "a.aiff")
    original = _mp3_bytes(128, 200.0, cover=4_000_000)
    (tmp_path / "a.mp3.backup-20260501-100000").write_bytes(original)
    assert _aiff_library(file).find(**_SC) is None
    assert [r["kbps"] for r in store.all_origins().values()] == [128]


def test_a_report_out_of_time_does_not_open_the_originals(
    tmp_path, origin_store, monkeypatch
) -> None:
    """Thousands of them at the first report: then the rate goes by the whole size."""
    file = _pcm(tmp_path / "a.aiff")
    (tmp_path / "a.mp3.backup-20260501-100000").write_bytes(_mp3_bytes(128, 200.0, 4_000_000))
    monkeypatch.setattr(origins, "DIGEST_BUDGET_S", -1.0)
    known = scanner.library_origins([{"ID": "77", "path": str(file), "TotalTime": 200.0}])
    assert [o.kbps for o in known.values()] == [288]


def test_a_converted_file_that_was_away_a_moment_ago_stays_one(tmp_path, origin_store) -> None:
    """The drive was off when the Low quality list asked, and is back for the download."""
    file = _pcm(tmp_path / "a.aiff", seed=1)
    origins.record(str(file), "77", origins.Origin("mp3", 128, "a.mp3"))
    away = file.rename(tmp_path / "away.aiff")
    track = {"ID": "77", "path": str(file), "TotalTime": 200.0}
    scanner.library_origins([track])
    scanner.build_report([track])
    early = _aiff_library(file)
    early.prepare([{"title": "Night Drive", "artist": "Lena K", "duration": 200_000}])
    away.rename(file)
    assert _aiff_library(file).find(**_SC) is None
    assert early.find(**_SC) is None  # looked at while it was away


def test_a_prepared_index_answers_without_reading_the_store_again(
    tmp_path, origin_store, monkeypatch
) -> None:
    """``find`` runs on the event loop, ``prepare`` in a thread before it."""
    file = _pcm(tmp_path / "a.aiff")
    origins.record(str(file), "77", origins.Origin("mp3", 320, "a.mp3"))
    index = _aiff_library(file)
    reads, read = [], store.all_origins
    monkeypatch.setattr(store, "all_origins", lambda: reads.append(1) or read())
    other = {"title": "Other", "artist": "Nobody", "duration_ms": 1000}
    wanted = {"title": _SC["title"], "artist": _SC["artist"], "duration": _SC["duration_ms"]}
    index.prepare([{"id": 1}, wanted, {**wanted, "duration": None}, wanted])
    assert len(reads) == 1
    found = index.find(**_SC)
    assert found is not None and found.bitrate == 320 and not found.lossless
    assert index.find(**other) is None
    assert len(reads) == 1


@pytest.mark.parametrize(
    "error",
    [RuntimeError("no answer"), sqlite3.OperationalError("database is locked"), OSError("gone")],
    ids=["other", "locked", "unreadable"],
)
def test_files_that_cannot_be_checked_are_downloaded(
    tmp_path, origin_store, monkeypatch, error
) -> None:
    def broken() -> None:
        raise error

    monkeypatch.setattr(store, "all_origins", broken)
    index = _aiff_library(_pcm(tmp_path / "a.aiff"))
    index.prepare([{"title": "Night Drive", "artist": "Lena K", "duration": 200_000}])
    assert index.find(**_SC) is None


@pytest.mark.parametrize("prepared", [False, True], ids=["before-prepare", "before-find"])
def test_a_file_on_a_locked_drive_costs_no_other_track_its_hit(
    tmp_path, origin_store, monkeypatch, prepared
) -> None:
    """``Path.is_file`` raises for what it does not know as "not there" (BitLocker)."""
    row = {"Artist": "Lena K", "TotalTime": 200.0, "Bitrate": 1411}
    names = ("a", "locked", "z")
    files = {n: _pcm(tmp_path / f"{n}.aiff", seed) for seed, n in enumerate(names)}
    index = LibraryIndex({n: {**row, "Title": n, "path": str(f)} for n, f in files.items()})
    wanted = [{"title": n, "artist": "Lena K", "duration": 200_000} for n in names]
    if prepared:
        index.prepare(wanted)
    stat = os.stat

    def locked(path: Any, *args: Any, **kw: Any) -> os.stat_result:
        if path in (files["locked"], str(files["locked"])):
            raise OSError(22, "locked", str(path), -2144272384)
        return stat(path, *args, **kw)

    monkeypatch.setattr(os, "stat", locked)
    index.prepare(wanted)
    hits = [index.find(title=n, artist="Lena K", duration_ms=200_000) is not None for n in names]
    assert hits == [True, False, True]


def test_a_better_copy_wins_over_a_lossless_file_made_from_an_mp3(tmp_path, origin_store) -> None:
    row = {"Title": "Night Drive", "Artist": "Lena K", "TotalTime": 200.0, "Bitrate": 1411}
    for name in ("a.aiff", "b.flac"):
        (tmp_path / name).write_bytes(b"x")
    origins.record(str(tmp_path / "a.aiff"), "1", origins.Origin("mp3", 320, "a.mp3"))
    index = LibraryIndex(
        {
            "1": {**row, "path": str(tmp_path / "a.aiff")},
            "2": {**row, "path": str(tmp_path / "b.flac"), "Bitrate": 0},
        }
    )
    found = index.find(**_SC)
    assert found is not None and found.track_id == "2"


def test_a_library_track_is_linked_and_not_downloaded(downloader, db, pipeline, tmp_path) -> None:
    _loads, _analyses, loaded = pipeline
    library = _library(tmp_path)
    task_id = _request(downloader, "5", sc_order=["5"], library=library, **_SC)
    _wait_all(downloader, [task_id])
    task = downloader.get_task_status(task_id)
    assert (task["status"], task["duplicate"], task["local_track_id"]) == ("Linked", True, "77")
    row = download_registry.get_record("5")
    assert (row["status"], row["local_track_id"]) == ("analyzed", "77")
    assert db.members["List"] == ["77"] and loaded == []

    # A downloadable original may be better than the local file: downloaded as before.
    other = _request(
        downloader, "6", sc_order=["6"], library=library, **{**_SC, "downloadable": True}
    )
    assert _wait_all(downloader, [other]) == ["Completed"]
    assert loaded == ["6"]


def test_linking_never_holds_up_the_request(
    downloader, db, pipeline, tmp_path, monkeypatch
) -> None:
    """60 links in the request took about 10 s, the UI's request timeout."""
    add, gate = db.add_track_to_playlist, threading.Event()
    monkeypatch.setattr(db, "add_track_to_playlist", lambda *a: gate.wait(10) and add(*a))
    library = _library(tmp_path)
    ids = [_request(downloader, n, sc_order=["5", "6"], library=library, **_SC) for n in ("5", "6")]
    tasks = [downloader.get_task_status(t) for t in ids]
    assert all(t["duplicate"] and t["status"] in ("Queued", "Sorting") for t in tasks)
    gate.set()
    assert _wait_all(downloader, ids) == ["Linked"] * 2
    assert db.members["List"] == ["77"]


@pytest.mark.parametrize("panics", [False, True])
def test_a_failed_link_is_not_shown_as_linked(
    downloader, db, pipeline, tmp_path, monkeypatch, panics
) -> None:
    class Panic(BaseException):  # as pyo3's PanicException
        pass

    def add(*_a: str) -> bool:
        if panics:
            raise Panic("rust")
        return False

    monkeypatch.setattr(db, "add_track_to_playlist", add)
    task_id = _request(downloader, "5", library=_library(tmp_path), **_SC)
    assert _wait_all(downloader, [task_id]) == ["Skipped"]
    assert "SC_List" in downloader.get_task_status(task_id)["note"]


# ── Order ───────────────────────────────────────────────────────────────────


def test_the_users_own_entries_and_moves_keep_their_order(downloader, db) -> None:
    order = ["s0", "s1", "s2", "s3"]
    for n, sc_id in enumerate(order):
        download_registry.register_download(sc_track_id=sc_id, title="t", artist="a")
        download_registry.update_analysis(
            sc_track_id=sc_id, bpm=1.0, key_str="", local_track_id=str(n)
        )
    # The user put "x" and "y" in and moved 3 to the front.
    db.members["List"] = ["3", "x", "0", "y"]
    downloader._auto_add_to_playlist("1", "List", order)
    assert db.members["List"] == ["3", "x", "0", "1", "y"]
    downloader._auto_add_to_playlist("2", "List", order)
    assert db.members["List"] == ["3", "x", "0", "1", "2", "y"]
    moves = db.moves
    downloader._auto_add_to_playlist("2", "List", order)  # already in: no copy, no move
    assert db.members["List"] == ["3", "x", "0", "1", "2", "y"] and db.moves == moves


def test_an_import_retry_card_names_the_format_of_the_file(
    downloader, db, pipeline, tmp_path
) -> None:
    file = tmp_path / "9.aif"
    file.write_bytes(b"FORM")
    download_registry.register_download(
        sc_track_id="9", title="t", artist="a", file_path=file, status="import_failed"
    )
    task_id = _request(downloader, "9")
    assert _wait_all(downloader, [task_id]) == ["Completed"]
    task = downloader.get_task_status(task_id)
    assert task["import_retry"] is True and task["format_result"] == "AIFF"
    assert "format_source" not in task and "format_target" not in task
