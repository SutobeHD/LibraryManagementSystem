"""The app's own per-user data folder, in one place.

``LMS_DATA_DIR`` moves it, for a run on a copy of the library. ``APPDATA`` /
``LOCALAPPDATA`` alone do not: on Windows ``platformdirs`` asks the system for the
folder and ignores both. A value that cannot be used is an error, never a silent
fall back to the real folder. ``app/auth.py`` resolves the folder while it is
imported, so the backend does not start with a bad value.

What the variable does not move: ``docs/e2e-testing.md``, "Backend on a copy of the
library".
"""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_cache_dir, user_data_dir

APP_DIRNAME = "MusicLibraryManager"
ENV_DATA_DIR = "LMS_DATA_DIR"


class DataDirError(RuntimeError):
    """``LMS_DATA_DIR`` is set to something that cannot be the data folder.

    Not an ``OSError``: callers that go on without a cache folder catch those.
    """


def _override() -> Path | None:
    """The folder named by ``LMS_DATA_DIR``, created when missing; None when unset."""
    raw = os.environ.get(ENV_DATA_DIR)
    if raw is None:
        return None
    path = Path(raw)
    if not path.is_absolute():
        raise DataDirError(f"{ENV_DATA_DIR} must be an absolute path, got {raw!r}")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as exc:
        raise DataDirError(f"{ENV_DATA_DIR}={raw!r} is not a usable folder: {exc}") from exc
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
        return Path(app_data) / APP_DIRNAME
    return Path(user_data_dir(APP_DIRNAME, appauthor=False, roaming=False))


def app_cache_dir() -> Path:
    """``Cache`` below ``LMS_DATA_DIR`` when set, else the per-user cache folder."""
    override = _override()
    if override is not None:
        return override / "Cache"
    return Path(user_cache_dir(APP_DIRNAME, appauthor=False))
