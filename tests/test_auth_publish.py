"""Only a real start publishes the session token (``app.auth.publish_session_token``).

An import that wrote the file took the token away from the backend that was running: the
page read one that backend did not know, and every change answered 401.

The token of a child process is compared inside that process. Its stdout never goes into
an assertion, only what :func:`_scrub` leaves of it.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

import pytest

from app import auth, main

ROOT = Path(__file__).resolve().parent.parent
BANNER = "LMS_TOKEN="
OLD = "token-of-the-running-backend"

# uvicorn.run is replaced: nothing listens, but the lifespan runs as it would in uvicorn.
_START = r"""
import asyncio, runpy, sys
import uvicorn

def _run(app, **kwargs):
    from app import auth

    async def _noop():
        pass

    module = sys.modules.get("app.main") or sys.modules["__main__"]
    module._on_startup = module._on_shutdown = _noop

    async def _lifespan():
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(_lifespan())
    file = auth._token_file_path().read_text(encoding="utf-8")
    print("@@APP@@", app.title, kwargs["host"], kwargs["port"])
    print("@@SAME@@", bool(file) and file == auth.SESSION_TOKEN == SEEN[0])

uvicorn.run = _run

SEEN = []
_write = sys.stdout.write

def _spy(text):
    if text.startswith("LMS_TOKEN="):
        SEEN.append(text.split("=", 1)[1].strip())
    return _write(text)

sys.stdout.write = _spy
"""
_STARTS = {
    "sidecar": "import backend_entry; backend_entry.main()",
    "module": "runpy.run_module('app.main', run_name='__main__', alter_sys=True)",
}


class _Child(NamedTuple):
    code: int
    lines: list[str]  # stdout without the token
    stderr: str
    token_file: Path


def _scrub(line: str) -> str:
    return BANNER if line.startswith(BANNER) else line


def _child(tmp_path: Path, code: str, old: str | None = None) -> _Child:
    data, cwd, temp = tmp_path / "data", tmp_path / "cwd", tmp_path / "temp"
    for folder in (data, cwd, temp):
        folder.mkdir()
    token_file = data / ".session-token"
    if old is not None:
        token_file.write_text(old, encoding="utf-8")
    env = {**os.environ, "LMS_DATA_DIR": str(data), "PYTHONPATH": str(ROOT)}
    env.update({k: str(temp) for k in ("TMPDIR", "TEMP", "TMP")})
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    lines = [_scrub(line) for line in proc.stdout.splitlines()]
    return _Child(proc.returncode, lines, proc.stderr[-2000:], token_file)


@pytest.mark.parametrize("old", [None, OLD], ids=["no-file", "file-of-a-running-app"])
@pytest.mark.parametrize("module", ["app.auth", "app.main"])
def test_an_import_neither_prints_nor_writes(tmp_path: Path, module: str, old: str | None) -> None:
    child = _child(tmp_path, f"import {module}, app.auth; print(len(app.auth.SESSION_TOKEN))", old)

    assert child.code == 0, child.stderr
    assert BANNER not in child.lines
    assert child.lines[-1] == "43"  # created in memory all the same
    if old is None:
        assert not child.token_file.exists()
    else:
        assert child.token_file.read_text(encoding="utf-8") == old


@pytest.mark.parametrize("start", _STARTS)
def test_a_start_prints_the_token_first_and_once(tmp_path: Path, start: str) -> None:
    child = _child(tmp_path, _START + _STARTS[start], OLD)

    assert child.code == 0, child.stderr
    assert child.lines[0] == BANNER
    assert child.lines.count(BANNER) == 1
    assert "@@SAME@@ True" in child.lines  # line, file and accepted token
    assert "@@APP@@ Music Library Manager 127.0.0.1 8000" in child.lines


def test_a_frozen_child_of_the_sidecar_publishes_nothing(tmp_path: Path) -> None:
    """``freeze_support`` runs the worker and exits inside such a process."""
    code = "import multiprocessing, sys; multiprocessing.freeze_support = sys.exit; "
    child = _child(tmp_path, code + _STARTS["sidecar"], OLD)

    assert child.code == 0, child.stderr
    assert child.lines == []
    assert child.token_file.read_text(encoding="utf-8") == OLD


@pytest.fixture
def token_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Token file of a process that has not published yet."""
    monkeypatch.setenv("LMS_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "_published", False)
    return tmp_path / ".session-token"


def _run_lifespan(monkeypatch: pytest.MonkeyPatch, token_file: Path) -> list[bool]:
    """Run the lifespan; the result says whether the file was there when startup began."""
    seen: list[bool] = []

    async def _startup() -> None:
        seen.append(token_file.exists())

    async def _shutdown() -> None:
        return None

    monkeypatch.setattr(main, "_on_startup", _startup)
    monkeypatch.setattr(main, "_on_shutdown", _shutdown)

    async def _go() -> None:
        async with main.app.router.lifespan_context(main.app):
            pass

    asyncio.run(_go())
    return seen


def test_the_lifespan_publishes_when_nobody_did(
    token_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run_lifespan(monkeypatch, token_file) == [True]
    assert token_file.read_text(encoding="utf-8") == auth.SESSION_TOKEN
    assert capsys.readouterr().out.count(BANNER) == 1


def test_the_lifespan_writes_nothing_after_a_publish(
    token_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    auth.publish_session_token()
    token_file.unlink()

    assert _run_lifespan(monkeypatch, token_file) == [False]
    assert not token_file.exists()
    assert capsys.readouterr().out.count(BANNER) == 1


def test_a_worker_process_publishes_nothing(
    token_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(auth, "_is_main_process", lambda: False)
    auth.publish_session_token()
    assert not token_file.exists()
    assert BANNER not in capsys.readouterr().out


def test_a_file_that_cannot_be_written_stops_the_start(
    token_file: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    token_file.mkdir()  # a folder in its place: no write on any system
    with pytest.raises(OSError):
        auth.publish_session_token()
    assert "failed to write session-token file" in caplog.text
    assert auth.SESSION_TOKEN not in caplog.text
    # Not remembered as done: the lifespan must not let the start go on without the file.
    with pytest.raises(OSError):
        _run_lifespan(monkeypatch, token_file)
