"""The app's own per-user data folder, in one place.

``LMS_DATA_DIR`` moves it, for a run on a copy of the library. ``APPDATA`` /
``LOCALAPPDATA`` alone do not: on Windows ``platformdirs`` asks the system for the
folder and ignores both. A value that cannot be used is an error, never a silent
fall back to the real folder; so is a default that is not absolute, which would put the
token and the databases into the working directory. ``app/auth.py`` resolves the folder
while it is imported, so the backend does not start in either case.

What the variable does not move: ``docs/e2e-testing.md``, "Backend on a copy of the
library".
"""

from __future__ import annotations

import os
import uuid
from functools import lru_cache
from pathlib import Path

from platformdirs import user_cache_dir, user_data_dir

APP_DIRNAME = "MusicLibraryManager"
ENV_DATA_DIR = "LMS_DATA_DIR"


class DataDirError(RuntimeError):
    """No usable data folder: a bad ``LMS_DATA_DIR``, or a default that is not absolute.

    Not an ``OSError``: callers that go on without a cache folder catch those.
    """


@lru_cache(maxsize=8)
def _make_usable(path: Path) -> None:
    """Create ``path`` and prove it with a file in it; ``OSError`` when that fails.

    Once per folder: the stores ask for their path on every call. A folder deleted later
    comes back with the next file, whose writer creates the parent folders.

    ``mkdir`` alone is no proof: Windows strips a trailing space from the last part, so
    ``C:\\x `` "exists" while every file below it is not found.
    """
    path.mkdir(parents=True, exist_ok=True)
    probe = path / f".write-test-{uuid.uuid4().hex}"
    probe.touch(exist_ok=False)
    probe.unlink()


def _override() -> Path | None:
    """The folder named by ``LMS_DATA_DIR``, created when missing; None when unset."""
    raw = os.environ.get(ENV_DATA_DIR)
    if raw is None:
        return None
    path = Path(raw)
    if not path.is_absolute():
        raise DataDirError(f"{ENV_DATA_DIR} must be an absolute path, got {raw!r}")
    try:
        _make_usable(path)
    except (OSError, ValueError) as exc:
        raise DataDirError(f"{ENV_DATA_DIR}={raw!r} is not a usable folder: {exc}") from exc
    return path


def _absolute(path: Path) -> Path:
    """``path``; an error when it is relative.

    Windows answers an empty folder name when ``USERPROFILE`` points to a folder without
    ``AppData/Local``; elsewhere a relative ``HOME`` or ``XDG_*`` does the same.
    """
    if not path.is_absolute():
        raise DataDirError(
            f"the per-user data folder resolves to the relative path {str(path)!r}: "
            f"set {ENV_DATA_DIR} to an absolute path"
        )
    return path


def app_data_dir(*, prefer_appdata: bool = False) -> Path:
    """``LMS_DATA_DIR`` when set, else the per-user data folder (Windows: ``%LOCALAPPDATA%``).

    ``prefer_appdata``: for the stores that live below ``%APPDATA%`` on Windows; the
    per-user data folder without that variable.
    """
    override = _override()
    if override is not None:
        return override
    app_data = os.environ.get("APPDATA") if prefer_appdata else None
    if app_data:
        return _absolute(Path(app_data) / APP_DIRNAME)
    return _absolute(Path(user_data_dir(APP_DIRNAME, appauthor=False, roaming=False)))


def app_cache_dir() -> Path:
    """``Cache`` below ``LMS_DATA_DIR`` when set, else the per-user cache folder."""
    override = _override()
    if override is not None:
        return override / "Cache"
    return _absolute(Path(user_cache_dir(APP_DIRNAME, appauthor=False)))
