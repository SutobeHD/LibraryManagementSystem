"""/api/variants/* routes (analysis-remix-detector T-4, T-VD-08, T-VD-16).

The library is a stub whose write methods raise: the routes read
``db.get_all_tracks()`` / ``db.tracks`` and write only the variants.db sidecar
(a per-test temp file). Nothing opens a real master.db.
"""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import main, variant_detector
from app.main import app


def _call(method: str, url: str, headers: dict[str, str], body: Any = None) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.request(method, url, json=body, headers=headers)

    return asyncio.run(_go())


class _ReadOnlyLibrary:
    """The slice of the ``db`` facade the routes use; any write is a test failure."""

    def __init__(self, tracks: list[dict[str, Any]], loaded: bool = True) -> None:
        self.loaded = loaded
        self.tracks = {t["ID"]: t for t in tracks}

    def get_all_tracks(self) -> list[dict[str, Any]]:
        return list(self.tracks.values())

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"variant routes touched db.{name}")


_TRACKS = [
    {"ID": "11", "Title": "Strobe", "Artist": "Deadmau5", "BPM": 128.0, "TotalTime": 634},
    {"ID": "12", "Title": "Strobe (Radio Mix)", "Artist": "Deadmau5", "BPM": 128.0},
    {"ID": "13", "Title": "Strobe (Kiro Remix)", "Artist": "Kiro", "BPM": 126.0},
    {"ID": "14", "Title": "AC/DC Tribute (Club Mix)", "Artist": "Band"},
    {"ID": "15", "Title": "AC/DC Tribute", "Artist": "Band"},
    {"ID": "16", "Title": "Lonely", "Artist": "Solo"},
]


@pytest.fixture
def sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "variants.db"
    monkeypatch.setattr(variant_detector, "_DB_PATH", path)
    return path


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, sidecar: Path) -> _ReadOnlyLibrary:
    lib = _ReadOnlyLibrary(copy.deepcopy(_TRACKS))
    monkeypatch.setattr(main, "db", lib)
    return lib


def _scan(auth: dict[str, str], body: dict[str, Any] | None = None) -> dict[str, Any]:
    r = _call("POST", "/api/variants/scan", auth, body or {"full": True})
    assert r.status_code == 200, r.text
    job = r.json()["data"]["job_id"]
    status = _call("GET", f"/api/variants/scan/{job}", auth)
    assert status.status_code == 200
    return status.json()["data"]


def test_full_scan_job_then_track_cluster(library: _ReadOnlyLibrary, auth_token):
    job = _scan(auth_token)
    assert job["status"] == "done"
    assert job["result"]["classified"] == 6
    assert job["result"]["clusters"] == 2

    r = _call("GET", "/api/variants/12", auth_token)
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["variants"][0]["parent_track_id"] == "11"
    cluster = data["cluster"]
    assert cluster["canonical_track_id"] == "11"
    first = cluster["members"][0]
    assert (first["track_id"], first["canonical"], first["title"]) == ("11", True, "Strobe")
    assert first["length"] == 634 and first["in_library"] is True
    tiers = {m["track_id"]: m["confidence"] for m in cluster["members"]}
    assert tiers["12"] == variant_detector.CONFIDENCE_SAME_ARTIST
    assert tiers["13"] == variant_detector.CONFIDENCE_ROOT_ONLY


def test_stats_after_scan(library: _ReadOnlyLibrary, auth_token):
    _scan(auth_token)
    s = _call("GET", "/api/variants/stats", auth_token).json()["data"]
    assert (s["total_classified"], s["total_clusters"], s["clustered_tracks"]) == (6, 2, 5)
    assert s["last_scan_tracks"] == 6


def test_cluster_route_takes_a_root_with_a_slash(library: _ReadOnlyLibrary, auth_token):
    _scan(auth_token)
    r = _call("GET", "/api/variants/cluster/ac%2Fdc%20tribute", auth_token)
    assert r.status_code == 200, r.text
    assert r.json()["data"]["canonical_track_id"] == "15"
    assert _call("GET", "/api/variants/cluster/nothing-here", auth_token).status_code == 404


def test_unscanned_track_has_no_cluster(library: _ReadOnlyLibrary, auth_token):
    data = _call("GET", "/api/variants/16", auth_token).json()["data"]
    assert data == {"track_id": "16", "variants": [], "cluster": None}


def test_pin_canonical_route(library: _ReadOnlyLibrary, auth_token):
    _scan(auth_token)
    r = _call("POST", "/api/variants/13/pin-canonical", auth_token, {"is_canonical": True})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["canonical_track_id"] == "13"
    cluster = _call("GET", "/api/variants/11", auth_token).json()["data"]["cluster"]
    assert cluster["canonical_track_id"] == "13"
    assert cluster["members"][0]["pinned"] is True
    r = _call("POST", "/api/variants/13/pin-canonical", auth_token, {"is_canonical": False})
    assert r.json()["data"]["canonical_track_id"] == "11"
    assert _call("POST", "/api/variants/99/pin-canonical", auth_token, {}).status_code == 404


def test_incremental_scan_by_track_ids(library: _ReadOnlyLibrary, auth_token):
    _scan(auth_token)
    library.tracks["17"] = {"ID": "17", "Title": "Lonely (Extended Mix)", "Artist": "Solo"}
    job = _scan(auth_token, {"full": False, "track_ids": ["17"]})
    assert job["status"] == "done"
    assert job["result"]["cluster_size"] == 2
    cluster = _call("GET", "/api/variants/17", auth_token).json()["data"]["cluster"]
    assert cluster["canonical_track_id"] == "16"


def test_scan_input_errors(library: _ReadOnlyLibrary, auth_token):
    assert _call("POST", "/api/variants/scan", auth_token, {"full": False}).status_code == 400
    assert _call("GET", "/api/variants/scan/nope", auth_token).status_code == 404
    library.loaded = False
    assert _call("POST", "/api/variants/scan", auth_token, {"full": True}).status_code == 400


def test_routes_never_write_the_library(library: _ReadOnlyLibrary, auth_token):
    """T-VD-16: scan + pin leave the library rows exactly as they were."""
    before = copy.deepcopy(library.tracks)
    _scan(auth_token)
    _call("POST", "/api/variants/12/pin-canonical", auth_token, {"is_canonical": True})
    _call("GET", "/api/variants/stats", auth_token)
    assert library.tracks == before


@pytest.mark.no_auth
@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("POST", "/api/variants/scan"),
        ("GET", "/api/variants/scan/x"),
        ("GET", "/api/variants/stats"),
        ("GET", "/api/variants/cluster/strobe"),
        ("GET", "/api/variants/11"),
        ("POST", "/api/variants/11/pin-canonical"),
    ],
)
def test_every_variant_route_needs_a_session(
    library: _ReadOnlyLibrary, method: str, url: str
) -> None:
    """T-VD-08."""
    assert _call(method, url, {}, {"full": True}).status_code == 401
    assert _call(method, url, {"Authorization": "Bearer wrong"}, {}).status_code == 401
