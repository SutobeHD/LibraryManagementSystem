"""The only place in ``app/`` that imports librosa: call ``load_librosa()``.

librosa compiles its helpers with numba and keeps the machine code in a disk cache.
numba 0.58 (``IndexDataCacheFile.save``) picks the first free number as data file
name and takes no lock. When the workers of an analysis pool fill an empty cache at
once, two of them write different signatures to the same file, the index of one then
points to the code of the other, and every later run dies with an access violation
until the cache is deleted. Before librosa is imported, this module therefore

* gives every cache data file a name no other process and no earlier save has used, and
* keeps the cache in an app-owned folder per library version, so that a cache broken
  by an older build (or by another program) is never used again.

numba is imported on the first call, not with this module: the sidecar must boot fast.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.metadata
import logging
import os
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from platformdirs import user_data_dir

logger = logging.getLogger(__name__)

_APP_DIRNAME = "MusicLibraryManager"
_CACHE_DIRNAME = "numba"
_CACHE_ENV = "NUMBA_CACHE_DIR"
# numba writes <parent>_<sha1>/<function>-<line>.pyXY.<number>.<token>.nbc.tmp.<16 hex>.
# A test file with names this long proves that the real ones fit into MAX_PATH.
_LONGEST_SUBDIR = 50
_LONGEST_FILENAME = 100

_lock = threading.Lock()
_prepared = False


def load_librosa() -> Any:
    """Return the librosa module, with numba's disk cache made safe before the first use.

    Raises ImportError when librosa is not installed, like ``import librosa``.
    """
    global _prepared
    with _lock:
        if not _prepared:
            _set_cache_dir()
            _patch_numba_cache()
            _prepared = True
    import librosa

    return librosa


def _cache_dir() -> Path:
    """``%APPDATA%/MusicLibraryManager/numba/<versions>`` (platformdirs without APPDATA)."""
    import llvmlite  # its metadata is not in the packaged sidecar; does not load numba

    app_data = os.environ.get("APPDATA")
    base = (
        Path(app_data) / _APP_DIRNAME
        if app_data
        else Path(user_data_dir(_APP_DIRNAME, appauthor=False))
    )
    versions = (
        importlib.metadata.version("numba"),
        llvmlite.__version__,
        importlib.metadata.version("librosa"),
    )
    return base / _CACHE_DIRNAME / "_".join(versions)


def _set_cache_dir() -> None:
    """Point ``NUMBA_CACHE_DIR`` to the app's folder; pool workers inherit it.

    numba reads the variable while it is imported. A value that is already set wins.
    """
    if os.environ.get(_CACHE_ENV):
        return
    try:
        folder = _cache_dir()
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            dir=folder, prefix="t".ljust(_LONGEST_SUBDIR - 8, "_")
        ) as t:
            (Path(t) / "t".ljust(_LONGEST_FILENAME, "_")).touch()
    except (ImportError, OSError) as exc:  # PackageNotFoundError is an ImportError
        logger.warning("op=numba_cache_dir failed, using numba's default folder: %s", exc)
        return
    os.environ[_CACHE_ENV] = str(folder)


def _patch_numba_cache() -> None:
    """Make cache file names unique; leave numba alone when it looks different."""
    try:
        from numba.core import caching

        original = caching.IndexDataCacheFile._data_name
        sample = caching.IndexDataCacheFile("", "f", None)
        if original(sample, 1) != "f.1.nbc":
            raise AttributeError("unexpected data file name")
        locators = caching.CacheImpl._locator_classes
        user_provided = caching._UserProvidedCacheLocator
    except (ImportError, AttributeError, TypeError) as exc:
        logger.warning("op=numba_cache_patch skipped, numba's cache looks different: %s", exc)
        return

    @functools.wraps(original)
    def _unique_data_name(self: Any, number: int) -> str:
        # A new token per save, not per process: when another process has dropped our
        # entry from the index, numba hands out the same number to us a second time.
        name = original(self, number)
        return f"{name.removesuffix('.nbc')}.{uuid.uuid4().hex[:12]}.nbc"

    caching.IndexDataCacheFile._data_name = _unique_data_name

    if getattr(sys, "frozen", False):
        locators.insert(0, _frozen_locator(user_provided))


def _frozen_locator(user_provided: Any) -> Any:
    """``NUMBA_CACHE_DIR`` locator for the packaged sidecar, where numba ignores the variable.

    PyInstaller strips source paths to ``librosa/core/pitch.py``. numba's own locator
    refuses a source file that does not exist and falls back to
    ``%LOCALAPPDATA%/numba/Cache``. Freshness is still the exe's time stamp and size.
    """

    from numba.core import config

    class _FrozenCacheLocator(user_provided):
        @classmethod
        def get_suitable_cache_subpath(cls, py_file: str) -> str:
            # numba hashes the absolute path, which here depends on the working directory.
            parent = os.path.dirname(py_file)
            digest = hashlib.sha1(parent.encode(), usedforsecurity=False).hexdigest()
            return f"{os.path.basename(parent)}_{digest}"

        @classmethod
        def from_function(cls, py_func: Any, py_file: str) -> Any:
            if not config.CACHE_DIR or os.path.isabs(py_file):
                return None
            locator = cls(py_func, py_file)
            try:
                locator.ensure_cache_path()
            except OSError:
                return None
            return locator

    return _FrozenCacheLocator
