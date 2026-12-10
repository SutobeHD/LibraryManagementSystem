"""``POST /api/system/restart``: re-exec only a dev backend nobody supervises.

Under the desktop app the re-exec'd process printed a session token the Rust
supervisor never read (every later call 401), outlived the app on port 8000 and,
frozen, re-entered the PyInstaller temp dir its bootloader was deleting (no rbox).
The supervisor restarts the sidecar itself now (Tauri command ``restart_backend``),
so the route answers 409 there. The dev re-exec ran ``python app/main.py`` instead of
``python -m app.main``, which loses the package and its relative imports.
"""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import Callable

import httpx
import pytest

import app.main as main

_reexec_argv = main._reexec_argv


def _post_restart(headers: dict[str, str]) -> httpx.Response:
    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.post("/api/system/restart", headers=headers)

    return asyncio.run(_go())


class _InlineThread:
    """Runs the restart worker on start(), in the test's own thread."""

    started: list[Callable[[], None]] = []

    def __init__(self, target: Callable[[], None], daemon: bool = False) -> None:
        self._target = target

    def start(self) -> None:
        _InlineThread.started.append(self._target)
        self._target()


@pytest.fixture
def reexec_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []
    _InlineThread.started = []
    monkeypatch.setattr(main.threading, "Thread", _InlineThread)
    monkeypatch.setattr(main.time, "sleep", lambda _s: None)
    monkeypatch.setattr(main, "_flush_pending_db_saves", lambda: None)
    monkeypatch.setattr(main, "terminate_worker_processes", lambda: 0)
    monkeypatch.setattr(main.os, "execv", lambda path, argv: calls.append((path, argv)))
    monkeypatch.delenv(main.SUPERVISED_ENV, raising=False)
    monkeypatch.delattr(main.sys, "frozen", raising=False)
    return calls


def test_refused_while_the_desktop_app_supervises(
    monkeypatch: pytest.MonkeyPatch,
    reexec_calls: list[tuple[str, list[str]]],
    auth_token: dict[str, str],
) -> None:
    monkeypatch.setenv(main.SUPERVISED_ENV, "1")
    r = _post_restart(auth_token)
    assert r.status_code == 409, r.text
    assert "Restart Backend Service" in r.json()["detail"]
    assert _InlineThread.started == []
    assert reexec_calls == []


def test_refused_for_a_frozen_sidecar_without_supervisor(
    monkeypatch: pytest.MonkeyPatch,
    reexec_calls: list[tuple[str, list[str]]],
    auth_token: dict[str, str],
) -> None:
    monkeypatch.setattr(main.sys, "frozen", True, raising=False)
    r = _post_restart(auth_token)
    assert r.status_code == 409, r.text
    assert reexec_calls == []


def test_dev_backend_reexecs_the_module_invocation(
    monkeypatch: pytest.MonkeyPatch,
    reexec_calls: list[tuple[str, list[str]]],
    auth_token: dict[str, str],
) -> None:
    monkeypatch.setattr(main.sys, "executable", "/venv/bin/python")
    monkeypatch.setattr(main.sys, "orig_argv", ["python", "-m", "app.main"])
    monkeypatch.setattr(main.sys, "argv", ["/repo/app/main.py"])
    monkeypatch.setattr(main, "_reexec_argv", lambda: _reexec_argv(windows=False))
    r = _post_restart(auth_token)
    assert r.status_code == 200, r.text
    assert reexec_calls == [("/venv/bin/python", ["/venv/bin/python", "-m", "app.main"])]


def test_windows_argv_is_quoted_per_argument(monkeypatch: pytest.MonkeyPatch) -> None:
    exe = r"C:\Program Files\Python311\python.exe"
    monkeypatch.setattr(main.sys, "executable", exe)
    monkeypatch.setattr(main.sys, "orig_argv", ["python", "-X", "utf8", "-m", "app.main"])
    argv = _reexec_argv(windows=True)
    assert argv == [f'"{exe}"', "-X", "utf8", "-m", "app.main"]
    assert argv[0] == subprocess.list2cmdline([exe])


def test_posix_argv_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main.sys, "executable", "/opt/py 3/bin/python")
    monkeypatch.setattr(main.sys, "orig_argv", ["python", "-m", "app.main"])
    assert _reexec_argv(windows=False) == ["/opt/py 3/bin/python", "-m", "app.main"]


@pytest.mark.no_auth
def test_restart_without_bearer_is_401(reexec_calls: list[tuple[str, list[str]]]) -> None:
    r = _post_restart({})
    assert r.status_code == 401
    assert reexec_calls == []
