"""``GET /api/recommend/local``: auth, errors, parameters, answer, library modes, event log."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import auth, recommender, recommender_routes, services
from app.database import LiveRekordboxDB, RekordboxDB
from app.main import app

URL = "/api/recommend/local"


def get(headers: dict[str, str] | None = None, **params: Any) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            token = {"Authorization": f"Bearer {auth.SESSION_TOKEN}"}
            return await ac.get(URL, params=params, headers=token if headers is None else headers)

    return asyncio.run(_go())


def row(tid: str, **kw: Any) -> dict[str, Any]:
    base = {"id": tid, "Title": f"T{tid}", "Artist": "A", "BPM": 128.0, "Key": "8A", "path": ""}
    return {**base, **kw}


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    values: dict[str, Any] = {"hide_streaming": False}
    monkeypatch.setattr(services.SettingsManager, "load", staticmethod(lambda: dict(values)))
    return values


@pytest.fixture
def log_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "log" / "recommendations.log.jsonl"
    monkeypatch.setattr(recommender, "log_path", lambda: path)
    return path


@pytest.fixture
def lib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: dict[str, Any], log_file: Path
) -> RekordboxDB:
    facade = RekordboxDB()
    facade.mode = "xml"
    facade.xml_db.xml_path = tmp_path / "rekordbox.xml"
    facade.xml_db.tracks = {
        t["id"]: t
        for t in (
            row("1", Genre="Techno"),
            row("2", Genre="techno", Key="Am"),
            row("3", Key="Em", BPM=130.0),
            row("4", Key="3A", BPM=90.0),
            row("nobpm", BPM=0.0),
            row("nokey", Key=None),
            row("sc", Key="8B", path="soundcloud:tracks:12"),
        )
    }
    facade.xml_db.loaded = facade.loaded = True
    monkeypatch.setattr(recommender_routes, "db", facade)
    return facade


def result_ids(r: httpx.Response) -> list[str]:
    assert r.status_code == 200, r.text
    return [x["track_id"] for x in r.json()["results"]]


def test_requires_session(lib: RekordboxDB) -> None:
    assert get(headers={}, track_id="1").status_code == 401


def test_answer(lib: RekordboxDB) -> None:
    body = get(track_id="1").json()
    assert body["seed"] == {
        "id": "1",
        "title": "T1",
        "artist": "A",
        "bpm": 128.0,
        "camelot": "8A",
    }
    assert (body["mode"], body["weights_preset"], body["note"]) == ("local", "key_first", None)
    assert body["latency_ms"] >= 0
    assert body["results"][0] == {
        "track_id": "2",
        "title": "T2",
        "artist": "A",
        "bpm": 128.0,
        "camelot": "8A",
        "streaming": False,
        "score": 0.8,
        "reasons": ["key 8A→8A (same key)", "bpm Δ0.0%", "genre: techno"],
    }
    assert [r["track_id"] for r in body["results"]] == ["2", "sc", "3"]
    assert [r["streaming"] for r in body["results"]] == [False, True, False]


def test_parameters(lib: RekordboxDB) -> None:
    assert result_ids(get(track_id="1", limit=1)) == ["2"]
    assert result_ids(get(track_id="1", key_strict=True)) == ["2"]
    assert get(track_id="1", weights_preset="bpm_first").json()["weights_preset"] == "bpm_first"


@pytest.mark.parametrize(
    "bad",
    [
        {"limit": 0},
        {"limit": 51},
        {"bpm_tol": 0.001},
        {"bpm_tol": 0.5},
        {"bpm_tol": "nan"},
        {"weights_preset": "x"},
        {"track_id": ""},
    ],
)
def test_bad_parameters(lib: RekordboxDB, bad: dict[str, Any]) -> None:
    assert get(**{"track_id": "1", **bad}).status_code == 422


def test_unknown_id_and_empty_library(lib: RekordboxDB, log_file: Path) -> None:
    assert get(track_id="nope").status_code == 404
    lib.xml_db.tracks = {}
    assert get(track_id="1").status_code == 404
    assert not log_file.exists()


@pytest.mark.parametrize("tid", ["nobpm", "nokey"])
def test_seed_without_analysis(lib: RekordboxDB, tid: str) -> None:
    r = get(track_id=tid)
    assert r.status_code == 422
    assert r.json()["detail"] == "Seed track has no BPM/key analysis. Run analysis first."


def test_nothing_fits(lib: RekordboxDB) -> None:
    lib.xml_db.tracks = {"1": row("1")}
    body = get(track_id="1", key_strict=True).json()
    assert body["results"] == []
    assert body["note"] == "No track of the library fits. Try bpm_tol=0.09 and key_strict=false."
    assert get(track_id="1", bpm_tol=0.15).json()["note"] == "No track of the library fits."


def test_streaming_tracks_follow_the_hide_setting(
    lib: RekordboxDB, settings: dict[str, Any]
) -> None:
    assert get(track_id="sc").status_code == 200
    settings["hide_streaming"] = True
    lib._hide_streaming_cache = None
    assert "sc" not in result_ids(get(track_id="1"))
    assert get(track_id="sc").status_code == 404


def test_edits_count_at_once(lib: RekordboxDB) -> None:
    assert "4" not in result_ids(get(track_id="1"))
    lib.xml_db.tracks["4"].update(BPM=128.0, Key="8A", Genre="Techno")
    assert "4" in result_ids(get(track_id="1", limit=2))


def test_mytags_of_an_xml_library(lib: RekordboxDB) -> None:
    lib.xml_db._mytags = {"m1": "dark"}
    lib.xml_db._track_mytags = {"1": {"m1"}, "3": {"m1"}}
    rows = {r["track_id"]: r["reasons"] for r in get(track_id="1").json()["results"]}
    assert "tags: dark" in rows["3"]


def test_mytags_of_a_live_library(lib: RekordboxDB) -> None:
    live = LiveRekordboxDB.__new__(LiveRekordboxDB)
    live.tag_id_to_name = {"5": "peak"}
    live.tracks = {t: {**row(t), "ID": t, "TagIDs": ["5"]} for t in ("1", "2")}
    lib.live_db, lib.mode = live, "live"
    assert get(track_id="1").json()["results"][0]["reasons"][-1] == "tags: peak"


# --- event log ------------------------------------------------------------------------


def test_log_one_line_per_answer(lib: RekordboxDB, log_file: Path) -> None:
    get(track_id="1")
    get(track_id="3", weights_preset="bpm_first", limit=1)
    first, second = map(json.loads, log_file.read_text(encoding="utf-8").splitlines())
    assert first["seed_id"] == "1"
    assert first["returned_track_ids"] == ["2", "sc", "3"]
    assert (first["mode"], first["result_count"]) == ("local", 3)
    assert set(first) == {
        "ts",
        "seed_id",
        "mode",
        "weights_preset",
        "returned_track_ids",
        "latency_ms",
        "result_count",
    }
    assert (second["weights_preset"], second["result_count"]) == ("bpm_first", 1)


def test_log_can_be_switched_off(lib: RekordboxDB, log_file: Path) -> None:
    assert get(track_id="1", log_events=False).status_code == 200
    assert not log_file.exists()


def test_log_rotates_once(
    lib: RekordboxDB, log_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = log_file.with_name(log_file.name + ".1")
    log_file.parent.mkdir()
    old.write_text("oldest\n", encoding="utf-8")
    log_file.write_text("x" * 50, encoding="utf-8")
    monkeypatch.setattr(recommender, "LOG_MAX_BYTES", 50)
    get(track_id="1")  # exactly at the limit: still appended
    assert old.read_text(encoding="utf-8") == "oldest\n"
    get(track_id="1")
    assert old.read_text(encoding="utf-8").startswith("x" * 50)
    assert len(log_file.read_text(encoding="utf-8").splitlines()) == 1
    assert len(list(log_file.parent.iterdir())) == 2


def test_log_failure_does_not_fail_the_answer(lib: RekordboxDB, log_file: Path) -> None:
    log_file.parent.write_text("a file where the folder should be", encoding="utf-8")
    assert result_ids(get(track_id="1")) == ["2", "sc", "3"]
