"""Regression tests for ``POST /api/file/reveal`` sandbox.

Tracks ``docs/research/research/evaluated_security-api-file-reveal-sandbox.md``.

The handler now routes the user-supplied path through
``validate_audio_path`` so any authenticated caller can only reveal
**audio files inside ``ALLOWED_AUDIO_ROOTS``**. Five cases pin the
contract:

1. outside-roots path     -> 403, subprocess.run NOT called
2. non-audio extension    -> 400, subprocess.run NOT called
3. missing file (in-root) -> 404, subprocess.run NOT called
4. directory path         -> 400/404, subprocess.run NOT called
5. valid in-root audio    -> 200, subprocess.run called once with
                              platform-correct argv (win32 / darwin /
                              linux variants via monkeypatched
                              ``sys.platform``).

Driving the app: same pattern as ``tests/test_security_hotfixes.py``
(httpx ``ASGITransport`` against the live FastAPI graph; no
``TestClient`` because the installed fastapi 0.109 + httpx 0.28 pair
mishandles the deprecated ``app=`` kwarg).
"""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app import data_dir, import_convert, main
from app.main import ALLOWED_AUDIO_ROOTS, app

# ---------------------------------------------------------------------------
# Helpers (mirror test_security_hotfixes.py to avoid one-off divergence)
# ---------------------------------------------------------------------------


def _post(
    url: str,
    json: dict | None = None,
    *,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """Synchronous POST against the ASGI app.

    ``raise_app_exceptions=False`` keeps app-level exceptions inside the
    middleware stack so the global handler can convert them to a 500 —
    matching the live uvicorn behaviour.
    """

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(
            app=app,
            client=("127.0.0.1", 12345),
            raise_app_exceptions=False,
        )
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post(url, json=json, headers=headers)

    return asyncio.run(_go())


@pytest.fixture
def sandbox_root(tmp_path: Path) -> Iterator[Path]:
    """Add a temp dir to ``ALLOWED_AUDIO_ROOTS`` for one test, then remove it."""
    root = (tmp_path / "lib").resolve()
    root.mkdir()
    ALLOWED_AUDIO_ROOTS.append(root)
    try:
        yield root
    finally:
        with contextlib.suppress(ValueError):
            ALLOWED_AUDIO_ROOTS.remove(root)


class _RunRecorder:
    """Callable stand-in for ``subprocess.run`` capturing every invocation."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []

    def __call__(self, *args: object, **kwargs: object):
        self.calls.append((args, kwargs))

        class _Completed:
            returncode = 0
            stdout = b""
            stderr = b""

        return _Completed()


@pytest.fixture
def no_run(monkeypatch: pytest.MonkeyPatch) -> _RunRecorder:
    """Replace ``subprocess.run`` with a recorder that never spawns a process.

    The handler does ``import subprocess`` inside the function body so
    patching the live ``subprocess.run`` attribute is sufficient — the
    fresh import inside the handler resolves to the same module object
    we patched here.
    """
    rec = _RunRecorder()
    monkeypatch.setattr(subprocess, "run", rec)
    return rec


# ---------------------------------------------------------------------------
# Negative cases — subprocess MUST NOT be called
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("empty_library")
class TestFileRevealSandboxRejects:
    def test_outside_roots_path_is_forbidden(
        self,
        tmp_path: Path,
        sandbox_root: Path,
        no_run: _RunRecorder,
        auth_token: dict[str, str],
    ) -> None:
        outside = (tmp_path / "elsewhere").resolve()
        outside.mkdir()
        rogue = outside / "rogue.mp3"
        rogue.write_bytes(b"\x00")
        r = _post(
            "/api/file/reveal",
            json={"path": str(rogue)},
            headers=auth_token,
        )
        assert r.status_code == 403
        assert no_run.calls == []

    def test_non_audio_extension_is_rejected(
        self,
        sandbox_root: Path,
        no_run: _RunRecorder,
        auth_token: dict[str, str],
    ) -> None:
        note = sandbox_root / "note.txt"
        note.write_bytes(b"hello")
        r = _post(
            "/api/file/reveal",
            json={"path": str(note)},
            headers=auth_token,
        )
        assert r.status_code == 400
        assert no_run.calls == []

    def test_missing_file_in_root_is_404(
        self,
        sandbox_root: Path,
        no_run: _RunRecorder,
        auth_token: dict[str, str],
    ) -> None:
        ghost = sandbox_root / "does_not_exist.mp3"
        assert not ghost.exists()
        r = _post(
            "/api/file/reveal",
            json={"path": str(ghost)},
            headers=auth_token,
        )
        assert r.status_code == 404
        assert no_run.calls == []

    def test_directory_path_is_rejected(
        self,
        sandbox_root: Path,
        no_run: _RunRecorder,
        auth_token: dict[str, str],
    ) -> None:
        sub = sandbox_root / "some_folder"
        sub.mkdir()
        r = _post(
            "/api/file/reveal",
            json={"path": str(sub)},
            headers=auth_token,
        )
        # Dirs have no audio extension -> 400 from validate_audio_path.
        # If a future caller passes a dir WITH an audio suffix (e.g.
        # ``foo.mp3/``), the ``is_file()`` check still rejects as 404.
        # Either way the contract is "subprocess never runs".
        assert r.status_code in (400, 404)
        assert no_run.calls == []


# ---------------------------------------------------------------------------
# Positive case — valid in-root audio, platform-correct argv
# ---------------------------------------------------------------------------


class TestFileRevealSandboxAccepts:
    @pytest.mark.parametrize(
        ("platform", "expected_argv_builder"),
        [
            (
                "win32",
                lambda p: ["explorer", "/select,", str(p)],
            ),
            (
                "darwin",
                lambda p: ["open", "-R", str(p)],
            ),
            (
                "linux",
                lambda p: ["xdg-open", str(p.parent)],
            ),
        ],
    )
    def test_valid_audio_calls_subprocess_with_platform_argv(
        self,
        platform: str,
        expected_argv_builder,
        sandbox_root: Path,
        no_run: _RunRecorder,
        auth_token: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Pin the platform branch before the request hits the handler.
        monkeypatch.setattr(sys, "platform", platform)

        mp3 = sandbox_root / "track.mp3"
        mp3.write_bytes(b"\x00")  # 1 byte; never decoded
        resolved = mp3.resolve()

        r = _post(
            "/api/file/reveal",
            json={"path": str(mp3)},
            headers=auth_token,
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"status": "success"}

        assert (
            len(no_run.calls) == 1
        ), f"expected exactly one subprocess.run call, got {len(no_run.calls)}: {no_run.calls!r}"
        (args, kwargs) = no_run.calls[0]
        # argv is the first positional arg.
        assert args[0] == expected_argv_builder(resolved)
        # check=False is the contract — never let explorer/open/xdg-open
        # raise CalledProcessError back into the handler.
        assert kwargs.get("check") is False


# ---------------------------------------------------------------------------
# _validate_export_dir — the app's own data folder is no target
# ---------------------------------------------------------------------------


class TestExportDirKeepsOutOfTheDataFolder:
    """``_validate_export_dir``: export copies and import backups stay out of the app's data."""

    @pytest.fixture(autouse=True)
    def _no_scan_folders(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(main.SettingsManager, "load", lambda: {})

    @pytest.fixture
    def data(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        folder = tmp_path / "data"
        monkeypatch.setenv("LMS_DATA_DIR", str(folder))
        return folder

    @staticmethod
    def _refused(folder: Path) -> None:
        with pytest.raises(HTTPException) as err:
            main._validate_export_dir(str(folder))
        assert err.value.status_code == 403
        assert "protected folder" in err.value.detail

    @pytest.mark.parametrize("below", ["", "covers", "new/export", "../data/x"])
    def test_the_data_folder_is_refused(self, data: Path, below: str) -> None:
        self._refused(data / below)

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows ignores the case of a path")
    def test_the_case_of_the_path_does_not_matter(self, data: Path) -> None:
        self._refused(Path(str(data / "covers").upper()))

    def test_a_backup_folder_in_it_is_refused(self, data: Path) -> None:
        with pytest.raises(HTTPException) as err:
            import_convert.validate_backup_dir(str(data / "originals"), main._validate_export_dir)
        assert err.value.status_code == 403

    def test_a_neighbour_with_the_same_start_is_accepted(self, data: Path) -> None:
        neighbour = data.with_name("data-export")
        assert main._validate_export_dir(str(neighbour)) == neighbour.resolve()

    def test_the_default_folders_are_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("LMS_DATA_DIR")
        monkeypatch.setattr(data_dir, "user_data_dir", lambda app, **_: str(tmp_path / "L" / app))
        monkeypatch.setattr(data_dir, "user_cache_dir", lambda app, **_: str(tmp_path / "C" / app))
        for parent in ("L", "C"):
            self._refused(tmp_path / parent / "MusicLibraryManager" / "x")
            main._validate_export_dir(str(tmp_path / parent / "Other"))

    @pytest.mark.parametrize("name", ["format-swap-backups", "tag-write-backups"])
    def test_the_backups_below_appdata_stay_refused(
        self, data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
    ) -> None:
        """They do not follow ``LMS_DATA_DIR``."""
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        self._refused(tmp_path / "Roaming" / "MusicLibraryManager" / name)

    @pytest.mark.parametrize("moved", [True, False], ids=["variable", "default"])
    def test_the_default_backup_folder_is_accepted(
        self, data: Path, monkeypatch: pytest.MonkeyPatch, moved: bool
    ) -> None:
        if not moved:
            monkeypatch.delenv("LMS_DATA_DIR")
        folder = import_convert.default_backup_dir()
        assert main._validate_export_dir(str(folder)) == folder.resolve()
        assert import_convert.validate_backup_dir("", main._validate_export_dir) == ""


# ---------------------------------------------------------------------------
# /api/audio/render — every cut carries its own `src`
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("empty_library")
class TestRenderCutSrcSandbox:
    """The route validated `source_path` and nothing else, but AudioEngine
    reads `c.get("src", source_path)` per cut (app/services.py:251 and :281)
    behind only `os.path.exists`. Any readable file could therefore be spliced
    into a render output the caller then downloads — a complete bypass of
    ALLOWED_AUDIO_ROOTS through a field the sandbox never looked at."""

    @staticmethod
    def _audio(root: Path, name: str = "ok.wav") -> Path:
        f = root / name
        f.write_bytes(b"RIFF0000WAVEfmt ")
        return f

    def test_no_library_of_the_host_is_asked(self) -> None:
        """A path outside the roots is looked up in ``main.db``: the class needs the fixture."""
        assert isinstance(main.db, SimpleNamespace)

    def test_cut_src_outside_roots_is_rejected(
        self, sandbox_root: Path, tmp_path: Path, auth_token: dict[str, str]
    ) -> None:
        inside = self._audio(sandbox_root)
        outside = tmp_path / "secret.wav"  # exists, but not under any allowed root
        outside.write_bytes(b"RIFF0000WAVEfmt ")

        r = _post(
            "/api/audio/render",
            {
                "source_path": str(inside),
                "filename": "x.wav",
                "output_name": "out.wav",
                "cuts": [{"start": 0, "end": 1, "src": str(outside)}],
            },
            headers=auth_token,
        )
        assert r.status_code in (400, 403, 404), r.text

    def test_cut_src_traversal_is_rejected(
        self, sandbox_root: Path, auth_token: dict[str, str]
    ) -> None:
        inside = self._audio(sandbox_root)
        r = _post(
            "/api/audio/render",
            {
                "source_path": str(inside),
                "filename": "x.wav",
                "output_name": "out.wav",
                "cuts": [{"start": 0, "end": 1, "src": str(sandbox_root / ".." / "escape.wav")}],
            },
            headers=auth_token,
        )
        assert r.status_code in (400, 403, 404), r.text

    def test_cut_without_src_still_allowed(
        self, sandbox_root: Path, auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A cut with no `src` inherits source_path — must not be broken."""
        inside = self._audio(sandbox_root)
        import app.services as services_mod

        monkeypatch.setattr(
            services_mod.AudioEngine,
            "render_segment",
            staticmethod(lambda *a, **k: services_mod.RenderedEdit("tid-1", None)),
        )
        r = _post(
            "/api/audio/render",
            {
                "source_path": str(inside),
                "filename": "x.wav",
                "output_name": "out.wav",
                "cuts": [{"start": 0, "end": 1}],
            },
            headers=auth_token,
        )
        assert r.status_code == 200, r.text

    def test_cut_src_inside_roots_is_allowed(
        self, sandbox_root: Path, auth_token: dict[str, str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        inside = self._audio(sandbox_root)
        other = self._audio(sandbox_root, "second.wav")
        import app.services as services_mod

        monkeypatch.setattr(
            services_mod.AudioEngine,
            "render_segment",
            staticmethod(lambda *a, **k: services_mod.RenderedEdit("tid-1", None)),
        )
        r = _post(
            "/api/audio/render",
            {
                "source_path": str(inside),
                "filename": "x.wav",
                "output_name": "out.wav",
                "cuts": [{"start": 0, "end": 1, "src": str(other)}],
            },
            headers=auth_token,
        )
        assert r.status_code == 200, r.text
