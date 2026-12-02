"""The DJ-Edit DAW's Save writes its .rbep through /api/file/write into the project folder.

PC test 2026-12-01: the DAW posted ``archive/prj/<name>.rbep`` (relative to the app root),
which lies outside ALLOWED_AUDIO_ROOTS, so every Save answered 403 "Path outside allowed
directories". The folder /api/projects/rbep/list reads (``rbep_parser.DEFAULT_PRJ_DIR``)
now takes .rbep writes; nothing else changes about the sandbox.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from app import main, rbep_parser


def _post(url: str, json: dict, headers: dict[str, str]) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(url, json=json, headers=headers)

    return asyncio.run(_go())


def _get(url: str) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get(url)

    return asyncio.run(_go())


@pytest.fixture
def prj_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "archive" / "data" / "prj"
    monkeypatch.setattr(main, "RBEP_PRJ_DIR", directory, raising=False)
    monkeypatch.setattr(rbep_parser, "DEFAULT_PRJ_DIR", directory)
    return directory


def test_daw_save_lands_in_the_project_folder_and_is_listed(
    prj_dir: Path, auth_token: dict[str, str]
) -> None:
    target = prj_dir / "Wavegroß (Edit).rbep"
    r = _post("/api/file/write", {"path": str(target), "content": "<project/>"}, headers=auth_token)

    assert r.status_code == 200, r.text
    assert target.read_text(encoding="utf-8") == "<project/>"
    assert [p["name"] for p in rbep_parser.list_projects()] == ["Wavegroß (Edit)"]


def test_crlf_content_is_written_byte_for_byte(prj_dir: Path, auth_token: dict[str, str]) -> None:
    # serializeRbep joins lines with CRLF, as Rekordbox does. Text mode on Windows wrote
    # every one as CR CR LF (PC test: 1331 of 1331 line ends of a saved project).
    content = '<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<project>\r\n</project>\r\n'
    target = prj_dir / "crlf.rbep"
    r = _post("/api/file/write", {"path": str(target), "content": content}, headers=auth_token)

    assert r.status_code == 200, r.text
    assert target.read_bytes() == content.encode("utf-8")


@pytest.mark.parametrize("name", ["notes.txt", "list.m3u"])
def test_project_folder_takes_only_rbep(
    prj_dir: Path, name: str, auth_token: dict[str, str]
) -> None:
    target = prj_dir / name
    r = _post("/api/file/write", {"path": str(target), "content": "x"}, headers=auth_token)

    assert r.status_code == 403
    assert not target.exists()


def test_rbep_outside_the_project_folder_stays_blocked(
    prj_dir: Path, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    escape = prj_dir / ".." / ".." / "escape.rbep"
    r = _post("/api/file/write", {"path": str(escape), "content": "x"}, headers=auth_token)

    assert r.status_code == 403
    assert not (tmp_path / "archive" / "escape.rbep").exists()


def test_a_listed_project_opens_as_written(prj_dir: Path) -> None:
    # PC test 2026-12-01: a click on a project in the DAW browser opened the file picker,
    # the browser has no file path to hand it. The DAW now fetches the listed file itself.
    prj_dir.mkdir(parents=True)
    content = b'<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<project>\r\n</project>\r\n'
    (prj_dir / "Wavegroß (Edit).rbep").write_bytes(content)
    name = rbep_parser.list_projects()[0]["name"]

    r = _get(f"/api/projects/rbep/{name}/raw")

    assert r.status_code == 200, r.text
    assert r.content == content


def test_a_reopened_project_is_never_served_from_the_browser_cache(prj_dir: Path) -> None:
    # PC test 2026-12-02: the file came with Last-Modified but no Cache-Control, so the
    # browser reused its first copy: a project reopened after a save lacked the 12 memory
    # cues just saved, and the next save wrote the file without them.
    prj_dir.mkdir(parents=True)
    target = prj_dir / "Edit.rbep"
    target.write_text("<project>before</project>", encoding="utf-8")
    first = _get("/api/projects/rbep/Edit/raw")
    target.write_text("<project>after save</project>", encoding="utf-8")

    second = _get("/api/projects/rbep/Edit/raw")

    assert first.headers["cache-control"] == "no-store"
    assert second.headers["cache-control"] == "no-store"
    assert second.text == "<project>after save</project>"


@pytest.mark.parametrize("name", ["missing", "..%5Coutside"])
def test_raw_open_stays_inside_the_project_folder(prj_dir: Path, name: str) -> None:
    prj_dir.mkdir(parents=True)
    (prj_dir.parent / "outside.rbep").write_text("<project/>", encoding="utf-8")

    r = _get(f"/api/projects/rbep/{name}/raw")

    assert r.status_code == 404
