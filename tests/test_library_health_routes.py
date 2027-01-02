"""Library-Health lists (/api/insights/low_quality|lost|no_artwork) answer light rows.

They returned the cached full track dicts. Once the beat grids were loaded, "Lost" on a
5042-track library (4403 rows) was 130 MB, serialised by FastAPI on the event loop:
19 s in which no other request was answered. Now light rows, encoded in the threadpool.
"""

from __future__ import annotations

import asyncio
import inspect
import random
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main

GRID = [{"time": i * 0.5, "bpm": 128.0, "beat": i % 4 + 1} for i in range(2000)]


def _track(tid: str, bitrate: int, plays: int, artwork: str) -> dict[str, Any]:
    return {
        "ID": tid,
        "Title": f"T{tid}",
        "Artist": "A",
        "Bitrate": bitrate,
        "PlayCount": plays,
        "Artwork": artwork,
        "path": f"C:/Music/{tid}.mp3",
        "beatGrid": GRID,
        "Cues": [{"start": 1.0}],
        "positionMarks": [{"Start": 1.0}],
        "phrases": [{"beat": 1}],
    }


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, dict[str, Any]]:
    monkeypatch.chdir(tmp_path)  # default settings: bitrate 320, playcount 0
    tracks = {
        "1": _track("1", 128, 0, ""),
        "2": _track("2", 320, 3, "/PIONEER/Artwork/a.jpg"),
        "3": _track("3", 0, 0, "/PIONEER/Artwork/b.jpg"),
        "4": _track("4", 256, 1, ""),
    }
    fake = SimpleNamespace(
        tracks=tracks,
        get_tracks_missing_artwork=lambda: [t for t in tracks.values() if not t["Artwork"]],
    )
    monkeypatch.setattr(main, "db", fake)
    return tracks


def _get(url: str) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get(url)

    return asyncio.run(_go())


@pytest.mark.parametrize(
    ("mode", "ids"),
    [("low_quality", ["1", "4"]), ("lost", ["1", "3"]), ("no_artwork", ["1", "4"])],
)
def test_health_list_is_light_and_complete(
    library: dict[str, dict[str, Any]], mode: str, ids: list[str]
) -> None:
    r = _get(f"/api/insights/{mode}")

    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    rows = r.json()
    assert [t["ID"] for t in rows] == ids
    for t in rows:
        assert not {"beatGrid", "Cues", "positionMarks", "phrases"} & set(t)
        assert t["Title"] == f"T{t['ID']}" and t["path"].endswith(".mp3")
    # The cached dicts keep their grids: the USB export and XML writer read them.
    assert all(len(t["beatGrid"]) == len(GRID) for t in library.values())


@pytest.mark.parametrize(
    "route", ["get_low_quality_tracks", "get_lost_tracks", "get_no_artwork_tracks"]
)
def test_health_routes_run_in_the_threadpool(route: str) -> None:
    assert not inspect.iscoroutinefunction(getattr(main, route))


# ── AAC: master.db says 1411/1536 (the PCM rate) for every .m4a ──────────────


def _aac_row(tid: str, file: Path, kbps: int | None, length_s: float = 2.0) -> dict[str, Any]:
    """A row with Rekordbox's PCM rate; its file gets the size of ``kbps`` over 2 s."""
    if kbps is not None:
        file.write_bytes(bytes(kbps * 1000 * 2 // 8))
    return {**_track(tid, 1536, 0, ""), "path": file.as_posix(), "TotalTime": length_s}


def _listed(monkeypatch: pytest.MonkeyPatch, *rows: dict[str, Any]) -> dict[str, int]:
    monkeypatch.setattr(main, "db", SimpleNamespace(tracks={r["ID"]: r for r in rows}))
    r = _get("/api/insights/low_quality")
    assert r.status_code == 200, r.text
    return {t["ID"]: t["Bitrate"] for t in r.json()}


@pytest.fixture
def limits(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The rates by origin, empty unless a test fills them."""
    from app.quality_audit import origins

    out: dict[str, int] = {}
    monkeypatch.setattr(origins, "limiting_kbps", lambda _known: out)
    return out


@pytest.fixture
def threshold(monkeypatch: pytest.MonkeyPatch, limits: dict[str, int]) -> dict[str, int]:
    from app.services import SettingsManager

    settings = {"insights_bitrate_threshold": 320}
    monkeypatch.setattr(SettingsManager, "load", lambda: settings)
    return settings


def test_low_quality_lists_weak_aac_with_its_real_rate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, threshold: dict[str, int]
) -> None:
    rows = [
        _aac_row("d", tmp_path / "d.m4a", 96),
        _aac_row("c", tmp_path / "c.M4A", 128),
        _aac_row("mp4", tmp_path / "c.mp4", 128),
        _aac_row("adts", tmp_path / "c.aac", 128),
        _aac_row("edge", tmp_path / "edge.m4a", 185),
        _aac_row("b", tmp_path / "b.m4a", 186),
        _aac_row("aac256", tmp_path / "aac256.m4a", 256),
        _aac_row("alac", tmp_path / "alac.m4a", 900),
    ]

    assert _listed(monkeypatch, *rows) == {"d": 96, "c": 128, "mp4": 128, "adts": 128, "edge": 185}
    # Smart lists, the XML export and the format swap read the cached value.
    assert all(r["Bitrate"] == 1536 and len(r["beatGrid"]) == len(GRID) for r in rows)


def test_low_quality_keeps_aac_256_out_whatever_its_row_says(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, threshold: dict[str, int]
) -> None:
    row = _aac_row("1", tmp_path / "a.m4a", 256) | {"Bitrate": 256}
    assert _listed(monkeypatch, row) == {}


def test_low_quality_leaves_aac_it_cannot_measure_to_the_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, threshold: dict[str, int]
) -> None:
    rows = [
        _aac_row("gone", tmp_path / "gone.m4a", None),
        _aac_row("length_0", tmp_path / "n.m4a", 128, length_s=0),
        _aac_row("no_length", tmp_path / "n.m4a", 128),
        _aac_row("empty", tmp_path / "e.m4a", 0),
        _aac_row("gone_128", tmp_path / "gone2.m4a", None) | {"Bitrate": 128},
    ]
    del rows[2]["TotalTime"]
    assert _listed(monkeypatch, *rows) == {"gone_128": 128}


def test_low_quality_aac_follows_the_users_threshold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, threshold: dict[str, int]
) -> None:
    rows = [_aac_row("96", tmp_path / "a.m4a", 96), _aac_row("128", tmp_path / "b.m4a", 128)]
    threshold["insights_bitrate_threshold"] = 100
    assert _listed(monkeypatch, *rows) == {"96": 96}


def test_low_quality_origin_limit_still_lists_a_good_m4a(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    threshold: dict[str, int],
    limits: dict[str, int],
) -> None:
    from app.quality_audit import store

    rows = [_aac_row("alac", tmp_path / "a.m4a", 900), _aac_row("aac", tmp_path / "b.m4a", 256)]
    limits.update({store.path_key(r["path"]): 128 for r in rows})
    # The rows show what the files have, not the PCM rate.
    assert _listed(monkeypatch, *rows) == {"alac": 900, "aac": 256}


def test_low_quality_goes_by_the_file_that_is_there_now(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A purchased file in the place of a converted one is none, a renamed one still is."""
    from app.quality_audit import origins, scanner, store
    from app.services import SettingsManager

    monkeypatch.setattr(SettingsManager, "load", lambda: {"insights_bitrate_threshold": 320})
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality.db"))
    store.close()
    scanner.clear_caches()
    try:
        rows = []
        for tid in ("replaced", "renamed", "kept"):
            file = tmp_path / f"{tid}.aiff"
            _aiff(file, seed=len(rows))
            origins.record(str(file), tid, origins.Origin("mp3", 128, f"{tid}.mp3"))
            rows.append({**_track(tid, 1411, 0, ""), "path": file.as_posix(), "TotalTime": 2.0})
        assert set(_listed(monkeypatch, *rows)) == {"replaced", "renamed", "kept"}

        _aiff(tmp_path / "replaced.aiff", seed=9)
        (tmp_path / "renamed.aiff").rename(tmp_path / "new name.aiff")
        rows[1]["path"] = (tmp_path / "new name.aiff").as_posix()
        scanner.clear_caches()
        assert set(_listed(monkeypatch, *rows)) == {"renamed", "kept"}
    finally:
        store.close()
        scanner.clear_caches()


def test_low_quality_keeps_a_converted_file_that_cannot_be_reached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An external drive that is off: the record of the path still tells."""
    from app.quality_audit import origins, scanner, store
    from app.services import SettingsManager

    monkeypatch.setattr(SettingsManager, "load", lambda: {"insights_bitrate_threshold": 320})
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality.db"))
    store.close()
    scanner.clear_caches()
    drive = tmp_path / "drive"
    drive.mkdir()
    try:
        rows = []
        for seed, tid in enumerate(("converted", "purchased", "unknown")):
            file = drive / f"{tid}.aiff"
            _aiff(file, seed=seed)
            rows.append({**_track(tid, 1411, 0, ""), "path": file.as_posix(), "TotalTime": 2.0})
            if tid != "unknown":
                origins.record(str(file), tid, origins.Origin("mp3", 128, f"{tid}.mp3"))
        _aiff(drive / "purchased.aiff", seed=9)
        assert set(_listed(monkeypatch, *rows)) == {"converted"}

        drive.rename(tmp_path / "off")
        scanner.clear_caches()
        assert set(_listed(monkeypatch, *rows)) == {"converted"}
        assert set(_listed(monkeypatch, *rows)) == {"converted"}  # "gone" from the cache
    finally:
        store.close()
        scanner.clear_caches()


def _aiff(path: Path, seed: int) -> None:
    audio = random.Random(seed).randbytes(200_000)
    chunks = b"".join(
        name + struct.pack(">I", len(data)) + data
        for name, data in ((b"COMM", bytes(18)), (b"SSND", bytes(8) + audio))
    )
    path.write_bytes(b"FORM" + struct.pack(">I", len(chunks) + 4) + b"AIFF" + chunks)
