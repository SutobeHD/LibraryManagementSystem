"""POST /api/library/mode says whether a library is open afterwards.

The route answers 200 when the file cannot be read; without ``loaded`` the app showed its
loading screen for good.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import main
from app.database import RekordboxDB


def _switch(mode: str, headers: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    async def _run() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            answer = await ac.post("/api/library/mode", json={"mode": mode}, headers=headers)
            return answer, await ac.get("/api/library/status", headers=headers)

    answer, status = asyncio.run(_run())
    assert answer.status_code == 200, answer.text
    return answer.json(), status.json()


def test_unreadable_master_db_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    db = RekordboxDB()
    db.live_db_path = tmp_path / "master.db"
    db.live_db_path.write_bytes(b"this is not a database " * 200)
    db.live_db = None
    monkeypatch.setattr(main, "db", db)

    answer, status = _switch("live", auth_token)

    assert answer == {"status": "success", "mode": "live", "loaded": False}
    assert status["loaded"] is False


def test_readable_library_is_reported_as_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    monkeypatch.chdir(tmp_path)  # XML mode opens rekordbox.xml of the working directory
    Path("rekordbox.xml").write_text(
        '<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="0"/>'
        '<PLAYLISTS><NODE Type="0" Name="ROOT" Count="0"/></PLAYLISTS></DJ_PLAYLISTS>',
        encoding="utf-8",
    )
    monkeypatch.setattr(main, "db", RekordboxDB())

    answer, status = _switch("xml", auth_token)

    assert answer == {"status": "success", "mode": "xml", "loaded": True}
    assert status["loaded"] is True
