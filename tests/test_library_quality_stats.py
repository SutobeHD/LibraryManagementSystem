"""GET /api/library/quality-stats — lossless/lossy counts (B16; MP4 codecs: test_lossy_by_codec).

Only rows whose file exists count; rows with a known extension and no file are ``missing``.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import httpx
import pytest

from app import main, services
from app.database import RekordboxDB
from app.main import app
from app.quality_audit import origins, scanner, store

LOSSLESS = ["a.flac", "b.AIFF", "c.aif", "d.wav"]
LOSSY = ["e.mp3", "f.m4a", "g.ogg"]
GONE = ["x.flac", "y.mp3", "z.aiff"]  # rows whose file was deleted / moved away


def _get() -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get("/api/library/quality-stats")

    return asyncio.run(_go())


@pytest.fixture
def facade(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RekordboxDB:
    lib = RekordboxDB()
    lib.mode = "xml"
    lib.xml_db.xml_path = tmp_path / "rekordbox.xml"
    for name in LOSSLESS + LOSSY + ["h.wma"]:
        (tmp_path / name).write_bytes(b"audio")
    tracks = {
        str(i): {"id": str(i), "path": str(tmp_path / name)}
        for i, name in enumerate(LOSSLESS + LOSSY + GONE)
    }
    tracks["sc"] = {"id": "sc", "path": "soundcloud:tracks:123"}
    tracks["wma"] = {"id": "wma", "path": str(tmp_path / "h.wma")}
    tracks["empty"] = {"id": "empty", "path": ""}
    lib.xml_db.tracks = tracks
    lib.xml_db.loaded = True
    lib.loaded = True
    monkeypatch.setattr(main, "db", lib)
    monkeypatch.setattr(
        services.SettingsManager, "load", staticmethod(lambda: {"hide_streaming": False})
    )
    return lib


def test_counts_by_extension_without_auth(facade: RekordboxDB) -> None:
    r = _get()
    assert r.status_code == 200, r.text
    assert r.json() == {"lossless": 4, "lossy": 3, "total": 7, "missing": 3}


def test_a_file_made_from_a_lossy_one_counts_as_lossy(
    facade: RekordboxDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "q.db"))
    store.close()
    for name in LOSSLESS + LOSSY:
        (tmp_path / name).write_bytes(b"x" * 4000)
    origins.record(str(tmp_path / "b.AIFF"), "1", origins.Origin("mp3", 320))
    # converted before the app kept records: the original still lies beside it
    (tmp_path / "d.m4a.backup-20260501-100000").write_bytes(b"x" * 900)
    scanner.clear_caches()
    try:
        stats = _get().json()
        assert (stats["lossless"], stats["lossy"], stats["total"]) == (2, 5, 7)
    finally:
        store.close()


def test_records_get_their_digest_without_the_quality_page(
    facade: RekordboxDB, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without one, a purchased file taking over the path would count as the converted one.
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "q.db"))
    store.close()
    wav, backup = tmp_path / "d.wav", tmp_path / "d.m4a.backup-20260501-100000"
    key = store.path_key(str(wav))
    try:
        for ask in (_get, main._dup_lossy_origins):
            wav.write_bytes(b"x" * 4000)
            backup.write_bytes(b"x" * 900)
            store.drop_origin(key)
            scanner.clear_caches()
            ask()
            for t in threading.enumerate():
                if t.name == "origins-pin":
                    t.join(10)
            assert store.get_origin(key)["digest"] == origins.audio_digest(str(wav))
            backup.unlink()
            wav.write_bytes(b"purchased" * 900)
            scanner.clear_caches()
            assert key not in scanner.library_origins(facade.get_all_tracks())
            assert _get().json()["lossless"] == 4
    finally:
        store.close()


def test_no_library_loaded_returns_zeros(facade: RekordboxDB) -> None:
    facade.loaded = False
    r = _get()
    assert r.status_code == 200, r.text
    assert r.json() == {"lossless": 0, "lossy": 0, "total": 0, "missing": 0}
