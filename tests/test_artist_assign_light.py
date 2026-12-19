"""POST /api/artists/{id}/local-tracks/{track} answers with a light track row (app/main.py).

The route hands back the one track it changed. With the beat grids loaded that row carried
the whole grid (~30 kB per track on the real library); the UI reads only its
``artist_role``. The contracts:

* default: the row has no beatGrid / Cues / positionMarks / phrases, every other field and
  ``artist_role`` stay;
* ``light=false`` keeps the full row;
* the cached library dict keeps its grid and cues (USB export and rekordbox.xml read them);
* an excluded track still answers ``track: null``.

Library and sidecar setup follow ``tests/test_artist_local_tracks_routes.py``.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
import requests

pytest.importorskip("rbox", reason="pyrekordbox not installed on this platform")

from app import auth, main
from app.artist_store import registry, schema
from app.live_database import LiveRekordboxDB
from app.main import app

ARTIST = "Boys Noize"
HEAVY = ("beatGrid", "Cues", "positionMarks", "phrases")
_WIPE = (
    "DELETE FROM track_assignments; DELETE FROM favourites; DELETE FROM links; "
    "DELETE FROM aliases; DELETE FROM collections;"
)


def _grid(n: int) -> list[dict[str, Any]]:
    return [{"time": round(i * 0.46875, 5), "bpm": 128.0, "beat": (i % 4) + 1} for i in range(n)]


def _heavy_row(title: str, artist: str) -> dict[str, Any]:
    return {
        "Title": title,
        "Artist": artist,
        "Remixer": "",
        "BPM": 128.0,
        "Key": "8A",
        "beatGrid": _grid(600),
        "Cues": [{"Name": "Drop", "Start": 60.0, "Num": 0}],
        "positionMarks": [{"Name": "Drop", "Start": 60.0, "Num": 0, "Type": "0"}],
        "phrases": [{"start": 0.0, "kind": "intro"}],
    }


def _close_thread_conn() -> None:
    conn = getattr(schema._local, "conn", None)
    if conn is not None:
        conn.close()
        del schema._local.conn


@pytest.fixture(scope="module", autouse=True)
def _store_file(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    db_file = tmp_path_factory.mktemp("artist_assign_light") / "artists.db"
    mp.setattr(schema, "_db_path", lambda: db_file)
    mp.setattr(schema, "_initialised", False)
    _close_thread_conn()
    schema.init_db()
    yield
    _close_thread_conn()
    mp.undo()


@pytest.fixture(autouse=True)
def _clean_store() -> None:
    conn = schema._ensure_schema()
    with schema._write_lock:
        conn.executescript(_WIPE)
        conn.commit()


@pytest.fixture(autouse=True)
def _sealed(monkeypatch: pytest.MonkeyPatch) -> None:
    """No user settings / name mappings, no network, no device-token lookup."""
    import app.services as services

    def _no_http(url: Any, *_a: Any, **_kw: Any) -> Any:
        raise AssertionError(f"a test made a real HTTP call: {url}")

    monkeypatch.setattr(services.SettingsManager, "load", staticmethod(lambda: {}))
    monkeypatch.setattr(
        services.MetadataManager,
        "get_mapped_name",
        classmethod(lambda cls, category, name: name),
    )
    monkeypatch.setattr(requests, "get", _no_http)
    monkeypatch.setattr(auth, "paired_token_valid", lambda _token: False)
    monkeypatch.setattr(registry, "_legacy_migration_done", True)


@pytest.fixture(autouse=True)
def library(monkeypatch: pytest.MonkeyPatch) -> LiveRekordboxDB:
    lib = LiveRekordboxDB("does-not-exist.db")
    lib.tracks = {}
    rows = (_heavy_row("Overdrive", ARTIST), _heavy_row("White Label Tool", "Unknown Artist"))
    for i, row in enumerate(rows, start=1):
        lib.tracks[str(i)] = {"ID": str(i), **row}
    lib._finalize_ui_metadata()
    lib.loaded = True
    monkeypatch.setattr(main, "db", lib)
    return lib


def _write(track: str, headers: dict[str, str], params: dict[str, str] | None = None, **body):
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(
                f"/api/artists/{schema.collection_id_for(ARTIST)}/local-tracks/{track}",
                json=body,
                headers=headers,
                params=params,
            )

    return asyncio.run(_go())


def test_assign_answers_a_light_row(auth_token: dict[str, str]) -> None:
    res = _write("2", auth_token, action="assign", role="remixer", name=ARTIST)

    assert res.status_code == 200
    row = res.json()["track"]
    assert [k for k in HEAVY if k in row] == []
    assert row["Title"] == "White Label Tool"
    assert row["BPM"] == 128.0
    assert row["artist_role"]["role"] == "remixer"
    assert row["artist_role"]["source"] == "manual"


def test_clear_answers_a_light_row(auth_token: dict[str, str]) -> None:
    _write("1", auth_token, action="assign", role="remixer", name=ARTIST)

    res = _write("1", auth_token, action="clear")

    assert res.status_code == 200
    row = res.json()["track"]
    assert [k for k in HEAVY if k in row] == []
    assert row["artist_role"]["source"] == "artist_field"


def test_light_false_keeps_the_full_row(auth_token: dict[str, str]) -> None:
    res = _write(
        "2", auth_token, params={"light": "false"}, action="assign", role="primary", name=ARTIST
    )

    assert res.status_code == 200
    row = res.json()["track"]
    assert all(k in row for k in HEAVY)
    assert len(row["beatGrid"]) == 600


def test_the_cached_track_keeps_its_grid(
    auth_token: dict[str, str], library: LiveRekordboxDB
) -> None:
    _write("2", auth_token, action="assign", role="primary", name=ARTIST)

    cached = library.tracks["2"]
    assert len(cached["beatGrid"]) == 600
    assert cached["Cues"] and cached["positionMarks"] and cached["phrases"]


def test_exclude_answers_no_row(auth_token: dict[str, str]) -> None:
    res = _write("1", auth_token, action="exclude", name=ARTIST)

    assert res.status_code == 200
    assert res.json()["track"] is None
