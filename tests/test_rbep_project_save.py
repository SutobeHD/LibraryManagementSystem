"""The DJ-Edit DAW saves its .rbep projects through POST /api/projects/rbep/{name}.

PC test 2026-12-01: the DAW posted ``archive/prj/<name>.rbep`` to /api/file/write, outside
ALLOWED_AUDIO_ROOTS, so every Save answered 403. Review of PR #133 found two more problems
with the fix: the project folder sat in the code tree (``archive/data/prj`` next to
``app/``), which in the installed app is the PyInstaller onefile temp dir, deleted on every
exit; and a second edit of the same track (every library-track edit is named
"<Title> (Edit)") overwrote the first one without a word. Projects now live in
%APPDATA%/MusicLibraryManager/edit-projects, and a first save answers 409 on a taken name.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

import httpx
import pytest
from platformdirs import user_data_dir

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


# encodeURIComponent leaves !'()* as they are; quote() would encode them.
_URI_COMPONENT_SAFE = "!'()*"


def _url(name: str) -> str:
    return f"/api/projects/rbep/{quote(name, safe=_URI_COMPONENT_SAFE)}"


def _save(
    name: str, content: str, headers: dict[str, str], overwrite: bool = False
) -> httpx.Response:
    """The request the DAW's Save sends (RbepSerializer.saveRbepProject)."""
    return _post(_url(name), {"content": content, "overwrite": overwrite}, headers)


@pytest.fixture
def prj_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("LMS_DATA_DIR")
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(rbep_parser, "LEGACY_PRJ_DIR", tmp_path / "legacy")
    return tmp_path / "appdata" / "MusicLibraryManager" / "edit-projects"


def test_daw_save_lands_in_the_project_folder_and_is_listed(
    prj_dir: Path, auth_token: dict[str, str]
) -> None:
    r = _save("Wavegroß (Edit)", "<project/>", auth_token)

    assert r.status_code == 200, r.text
    target = prj_dir / "Wavegroß (Edit).rbep"
    assert Path(r.json()["path"]) == target.resolve()
    assert target.read_text(encoding="utf-8") == "<project/>"
    assert [p["name"] for p in rbep_parser.list_projects()] == ["Wavegroß (Edit)"]


def test_projects_live_in_app_data_not_in_the_code_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The code tree of the installed sidecar is a temp dir that is unpacked on every start
    # and deleted on exit: a project saved there was gone after the next restart.
    code_tree = Path(rbep_parser.__file__).resolve().parent.parent
    monkeypatch.delenv("LMS_DATA_DIR")
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    folder = rbep_parser.projects_dir()

    assert folder == tmp_path / "Roaming" / "MusicLibraryManager" / "edit-projects"
    assert not folder.is_relative_to(code_tree)

    monkeypatch.delenv("APPDATA")
    expected = Path(user_data_dir("MusicLibraryManager", appauthor=False)) / "edit-projects"
    assert rbep_parser.projects_dir() == expected


def test_a_second_edit_of_the_same_track_never_overwrites_the_first(
    prj_dir: Path, auth_token: dict[str, str]
) -> None:
    # Both edits come from the DAW as "<Title> (Edit)" with no file of their own yet.
    first = _save("Glitch Vortex (Edit)", "<project>first edit</project>", auth_token)
    second = _save("Glitch Vortex (Edit)", "<project>second edit</project>", auth_token)

    assert first.status_code == 200, first.text
    assert second.status_code == 409
    saved = prj_dir / "Glitch Vortex (Edit).rbep"
    assert saved.read_text(encoding="utf-8") == "<project>first edit</project>"
    assert [p["name"] for p in rbep_parser.list_projects()] == ["Glitch Vortex (Edit)"]


def test_a_project_saves_over_its_own_file(prj_dir: Path, auth_token: dict[str, str]) -> None:
    assert _save("Edit", "<project>v1</project>", auth_token).status_code == 200

    r = _save("Edit", "<project>v2</project>", auth_token, overwrite=True)

    assert r.status_code == 200, r.text
    assert (prj_dir / "Edit.rbep").read_text(encoding="utf-8") == "<project>v2</project>"
    assert sorted(p.name for p in prj_dir.iterdir()) == ["Edit.rbep"]  # no temp file left


def test_crlf_content_is_written_byte_for_byte(prj_dir: Path, auth_token: dict[str, str]) -> None:
    # serializeRbep joins lines with CRLF, as Rekordbox does. Text mode on Windows wrote
    # every one as CR CR LF (PC test: 1331 of 1331 line ends of a saved project).
    content = '<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<project>\r\n</project>\r\n'
    r = _save("crlf", content, auth_token)

    assert r.status_code == 200, r.text
    assert (prj_dir / "crlf.rbep").read_bytes() == content.encode("utf-8")


def test_file_write_keeps_crlf_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auth_token: dict[str, str]
) -> None:
    root = (tmp_path / "lib").resolve()
    root.mkdir()
    monkeypatch.setattr(main, "ALLOWED_AUDIO_ROOTS", [root])
    content = "line 1\r\nline 2\r\n"
    target = root / "notes.txt"

    r = _post("/api/file/write", {"path": str(target), "content": content}, auth_token)

    assert r.status_code == 200, r.text
    assert target.read_bytes() == content.encode("utf-8")


def test_file_write_no_longer_writes_into_the_project_folder(
    prj_dir: Path, auth_token: dict[str, str]
) -> None:
    # Projects are saved by name only; the generic writer stays inside ALLOWED_AUDIO_ROOTS.
    target = prj_dir / "Sneaky.rbep"
    r = _post("/api/file/write", {"path": str(target), "content": "x"}, auth_token)

    assert r.status_code == 403
    assert not target.exists()


@pytest.mark.parametrize(
    "name",
    ["..\\escape", "a:b", "what?", "CON", "   ", "x" * 151],
)
def test_a_name_that_is_no_plain_file_name_is_refused(
    prj_dir: Path, tmp_path: Path, name: str, auth_token: dict[str, str]
) -> None:
    r = _save(name, "<project/>", auth_token)

    assert r.status_code == 400, r.text
    assert list(tmp_path.rglob("*.rbep")) == []


def test_a_listed_file_with_an_odd_name_opens_and_saves_back(
    prj_dir: Path, auth_token: dict[str, str]
) -> None:
    # Only a new file's name is checked; any .rbep the list shows opens and saves over itself.
    prj_dir.mkdir(parents=True)
    (prj_dir / " Odd. .rbep").write_bytes(b"<project>v1</project>")
    name = rbep_parser.list_projects()[0]["name"]

    assert _get(f"{_url(name)}/raw").content == b"<project>v1</project>"
    r = _save(name, "<project>v2</project>", auth_token, overwrite=True)

    assert r.status_code == 200, r.text
    assert (prj_dir / " Odd. .rbep").read_text(encoding="utf-8") == "<project>v2</project>"


@pytest.mark.no_auth
def test_save_needs_a_session(prj_dir: Path) -> None:
    r = _post(_url("Edit"), {"content": "<project/>"}, {"Authorization": "Bearer wrong"})

    assert r.status_code == 401
    assert not prj_dir.exists()


def test_projects_in_the_old_code_tree_folder_stay_listed_and_open(
    prj_dir: Path, tmp_path: Path, auth_token: dict[str, str]
) -> None:
    # Dev checkouts saved to archive/data/prj before; those projects stay readable there.
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    (legacy / "Old (Edit).rbep").write_bytes(b"<project>old</project>")

    assert [p["name"] for p in rbep_parser.list_projects()] == ["Old (Edit)"]
    assert _get(f"{_url('Old (Edit)')}/raw").content == b"<project>old</project>"
    # A first save under that name would hide it.
    assert _save("Old (Edit)", "<project>new</project>", auth_token).status_code == 409

    # Saving the opened project writes the new folder; the old file stays as it was.
    r = _save("Old (Edit)", "<project>edited</project>", auth_token, overwrite=True)

    assert r.status_code == 200, r.text
    assert (prj_dir / "Old (Edit).rbep").read_text(encoding="utf-8") == "<project>edited</project>"
    assert (legacy / "Old (Edit).rbep").read_bytes() == b"<project>old</project>"
    assert [p["name"] for p in rbep_parser.list_projects()] == ["Old (Edit)"]
    assert _get(f"{_url('Old (Edit)')}/raw").content == b"<project>edited</project>"


def test_a_listed_project_opens_as_written(prj_dir: Path) -> None:
    # PC test 2026-12-01: a click on a project in the DAW browser opened the file picker,
    # the browser has no file path to hand it. The DAW now fetches the listed file itself.
    prj_dir.mkdir(parents=True)
    content = b'<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<project>\r\n</project>\r\n'
    (prj_dir / "Wavegroß (Edit).rbep").write_bytes(content)
    name = rbep_parser.list_projects()[0]["name"]

    r = _get(f"{_url(name)}/raw")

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
