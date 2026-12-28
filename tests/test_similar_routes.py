"""``GET /api/similar/local`` and ``/api/track-vectors/backfill``: auth, errors, answers."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from app import auth, services, similar_routes, track_vector_backfill
from app import track_vector_store as tvs
from app.database import RekordboxDB
from app.main import app
from app.track_vector_builder import SLICE_DIMS

SIMILAR = "/api/similar/local"
BACKFILL = "/api/track-vectors/backfill"
HANG_S = 120


def call(method: str, url: str, *, token: bool = True, **kw: Any) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            headers = {"Authorization": f"Bearer {auth.SESSION_TOKEN}"} if token else {}
            return await ac.request(method, url, headers=headers, **kw)

    return asyncio.run(_go())


def similar(**params: Any) -> httpx.Response:
    return call("GET", SIMILAR, params=params)


def ids(r: httpx.Response) -> list[str]:
    assert r.status_code == 200, r.text
    return [x["track_id"] for x in r.json()["results"]]


@pytest.fixture
def lib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RekordboxDB:
    """``s`` with three close tracks among 60 others; ``new`` has no vector yet."""
    monkeypatch.setenv(tvs.ENV_DB_PATH, str(tmp_path / "vectors.db"))
    monkeypatch.setattr(
        services.SettingsManager, "load", staticmethod(lambda: {"hide_streaming": False})
    )
    rng = np.random.default_rng(4)
    seed = {n: rng.standard_normal(d) for n, d in SLICE_DIMS.items()}
    tracks = {}
    for tid in ("s", "mate", "artist", "free", *(f"x{i}" for i in range(60)), "new"):
        path = tmp_path / f"{tid}.wav"
        path.write_bytes(b"x")
        tracks[tid] = {
            **{"id": tid, "Title": f"T{tid}", "Artist": f"A{tid}", "BPM": 128.0, "Key": "8A"},
            **{"TotalTime": 300, "path": str(path)},
        }
        if tid != "new":
            far = 1.0 if tid.startswith("x") else 0.05
            near = 0.0 if tid.startswith("x") else 1.0
            tvs.put(
                path, {n: near * v + far * rng.standard_normal(len(v)) for n, v in seed.items()}
            )
    tracks["artist"]["Artist"] = "As"
    tracks["sc"] = {"id": "sc", "Title": "S", "Artist": "S", "path": "soundcloud:tracks:12"}
    facade = RekordboxDB()
    facade.mode = "xml"
    facade.xml_db.xml_path = tmp_path / "rekordbox.xml"
    facade.xml_db.tracks = tracks
    facade.xml_db.playlists = [
        {"ID": "p1", "Name": "Set", "ParentID": "ROOT", "Type": "1"},
        {"ID": "folder", "Name": "All", "ParentID": "ROOT", "Type": "0"},
    ]
    members = {"p1": ["s", "mate"], "folder": ["s", "mate", "free"]}
    facade.xml_db.playlists_tracks = {p: [tracks[i] for i in m] for p, m in members.items()}
    facade.xml_db.loaded = facade.loaded = True
    monkeypatch.setattr(similar_routes, "db", facade)
    return facade


@pytest.mark.parametrize(
    ("method", "url"), [("GET", SIMILAR), ("GET", BACKFILL), ("POST", BACKFILL)]
)
def test_session_token_is_needed(lib, method: str, url: str):
    assert call(method, url, token=False).status_code == 401
    assert call("POST", f"{BACKFILL}/cancel", token=False).status_code == 401


def test_answer_with_reasons(lib):
    r = similar(seed_track_id="s", limit=5)
    body = r.json()
    assert ids(r)[0] == "free" and not {"s", "mate", "artist"} & set(ids(r))
    top = body["results"][0]
    assert top["title"] == "Tfree" and top["bpm"] == 128 and top["camelot"] == "8A"
    assert top["score"] > 0.9 and len(top["reasons"]) >= 2
    assert "very similar sound (instruments and voices)" in [x["text"] for x in top["reasons"]]
    assert (body["seed_track_id"], body["unanalysed_count"], body["vector_version"]) == ("s", 1, 1)
    assert body["note"] is None


def test_filters_can_be_switched_off(lib):
    r = similar(seed_track_id="s", limit=3, exclude_same_artist=False, exclude_same_playlist=False)
    assert set(ids(r)) == {"free", "mate", "artist"}
    lib.tracks["free"].update(BPM=100.0, TotalTime=3000)
    assert "free" not in ids(similar(seed_track_id="s", limit=100, bpm_window=1))
    assert ids(similar(seed_track_id="s", bpm_window=1, duration_window_pct=1))[0] == "free"


def test_playlist_mates_from_track_ids(lib, monkeypatch):
    """Live mode keeps ids in memory; no query per playlist, that took 0.4 s on 226 lists."""

    def no_query(_self, pid):
        raise AssertionError("asked the database once per playlist")

    monkeypatch.setattr(type(lib), "get_playlist_track_ids", no_query)
    assert similar_routes._playlist_mates("s") == {"s", "mate"}
    lib.xml_db.playlists_tracks = {"p1": ["s", "free"], "folder": ["s", "mate"]}
    assert similar_routes._playlist_mates("s") == {"s", "free"}
    assert similar_routes._playlist_mates("mate") == set()


def test_errors_name_the_reason(lib):
    assert similar(seed_track_id="nope").status_code == 404
    for seed, words in (("new", "no sound data yet"), ("sc", "no local file")):
        r = similar(seed_track_id=seed)
        assert r.status_code == 422 and words in r.json()["detail"]
    r = similar(seed_track_id="s", weights="volume=1")
    assert r.status_code == 422 and "unknown weight 'volume'" in r.json()["detail"]
    for bad in ({"limit": 0}, {"limit": 101}, {"bpm_window": -1}, {"duration_window_pct": 2}):
        assert similar(seed_track_id="s", **bad).status_code == 422
    assert similar().status_code == 422


def test_weights_reach_the_ranking(lib):
    r = similar(seed_track_id="s", limit=1, weights="tempo=0,key=0,tags=0,genre=0")
    assert {x["feature"] for x in r.json()["results"][0]["reasons"]} <= {
        *("timbre", "harmony", "brightness", "dynamics")
    }


def test_backfill_start_status_cancel(lib, monkeypatch):
    begun, go = threading.Event(), threading.Event()

    def compute(path: str) -> None:
        begun.set()
        assert go.wait(HANG_S)
        tvs.put(path, {n: np.ones(d) for n, d in SLICE_DIMS.items()})

    run = track_vector_backfill.Backfill(compute, ThreadPoolExecutor)
    monkeypatch.setattr(track_vector_backfill, "backfill", run)
    try:
        assert call("GET", BACKFILL).json()["state"] == "idle"
        assert call("POST", f"{BACKFILL}/cancel").status_code == 409
        assert call("POST", BACKFILL, json={"workers": 3}).status_code == 422
        assert call("POST", BACKFILL, json={"track_ids": ["s", "nope"]}).status_code == 404
        r = call("POST", BACKFILL)
        assert r.status_code == 202, r.text
        assert (r.json()["total"], r.json()["up_to_date"], r.json()["streaming"]) == (1, 64, 1)
        assert begun.wait(HANG_S)
        assert call("POST", BACKFILL).status_code == 409
        s = call("GET", BACKFILL).json()
        assert (s["state"], s["current"], s["job_id"]) == ("running", ["Tnew"], r.json()["job_id"])
        assert call("POST", f"{BACKFILL}/cancel").json()["state"] == "stopping"
    finally:
        go.set()
        assert run.join(HANG_S)
    s = call("GET", BACKFILL).json()
    assert (s["state"], s["stored"]) == ("finished", 1)  # the track in work was the last one
    assert similar(seed_track_id="new").status_code == 200


def test_backfill_without_a_library(lib):
    lib.xml_db.tracks = {}
    r = call("POST", BACKFILL)
    assert r.status_code == 422 and r.json()["detail"] == "No library is loaded."
