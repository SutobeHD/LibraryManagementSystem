"""What ``GET /api/soundcloud/tasks`` tells the UI about a download.

The task rows (SoundCloud view, Import Manager, sync widget) show and open the track's
link. The downloader rewrite dropped ``url`` from the task: the row label stayed empty and
the row's right-click menu had nothing to offer, while the node tests passed on fixtures
that invented the field. Here the tasks come from the real ``download_track`` gates
(new download, registry hit, import retry) through the real route; only network, analysis
and import are off.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest

from app import download_registry
from app.main import app, sc_downloader

SC_ID = "4242"
URL = "https://soundcloud.com/artist/track"

# What the menu builders in frontend/src/components/shared/viewMenus.js read off a task;
# contextMenus.test.js uses the same shape.
MENU_FIELDS = {"id", "sc_track_id", "url", "title", "artist", "status", "error", "file_path"}


@pytest.fixture
def audio(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(download_registry, "_REGISTRY_DB", tmp_path / "download_registry.db")
    download_registry.init_registry()
    monkeypatch.setattr(sc_downloader, "tasks", {})
    monkeypatch.setattr(sc_downloader, "_do_download", lambda **_kw: None)
    monkeypatch.setattr(sc_downloader, "_trigger_analysis_async", lambda *_a, **_kw: None)
    file = tmp_path / "Track.aiff"
    file.write_bytes(b"FORM" + b"\0" * 64)
    return file


def _row(status: str, *, audio: Path, local_id: str | None, url: str = URL) -> None:
    download_registry.register_download(
        sc_track_id=SC_ID,
        title="Track",
        artist="Artist",
        sc_permalink_url=url,
        file_path=audio,
        status=status,
    )
    if local_id:
        download_registry.update_analysis(sc_track_id=SC_ID, local_track_id=local_id)


def _download(url: str = URL) -> str:
    return sc_downloader.download_track(
        sc_track_id=SC_ID,
        sc_permalink_url=url,
        title="Track",
        artist="Artist",
        downloadable=False,
    )


def _polled(task_id: str) -> dict[str, Any]:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.get("/api/soundcloud/tasks")

    response = asyncio.run(_go())
    assert response.status_code == 200
    return response.json()[task_id]


@pytest.mark.parametrize(
    ("row", "status"),
    [
        (None, "Starting"),
        (("analyzed", "5000"), "Skipped"),  # imported before: a registry hit
        (("import_failed", None), "Analyzing"),  # on disk, not in the library: import retry
    ],
    ids=["new-download", "registry-hit", "import-retry"],
)
def test_every_task_carries_the_track_link(audio, row, status) -> None:
    if row:
        _row(row[0], audio=audio, local_id=row[1])

    task = _polled(_download())

    assert task["status"] == status
    assert task["url"] == URL
    assert set(task) >= MENU_FIELDS


@pytest.mark.parametrize("row", [("analyzed", "5000"), ("import_failed", None)])
def test_a_request_without_a_link_falls_back_to_the_registry(audio, row) -> None:
    """``POST /api/soundcloud/download {sc_track_id}`` sends no url."""
    _row(row[0], audio=audio, local_id=row[1])

    assert _polled(_download(url=""))["url"] == URL


def test_an_unknown_link_is_an_empty_string(audio) -> None:
    """The UI tests ``task.url || ''``; None would reach it as JSON null."""
    _row("analyzed", audio=audio, local_id="5000", url="")

    assert _polled(_download(url=""))["url"] == ""
