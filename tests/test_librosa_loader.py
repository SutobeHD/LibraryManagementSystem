"""app/librosa_loader.py: numba's disk cache must survive several processes filling it.

numba 0.58 gives two processes the same data file name when both save a new signature
at once; the index of one then points to the code of the other and every later run dies
with an access violation. The saves are interleaved by hand here, no timing involved.
"""

from __future__ import annotations

import ast
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Iterator
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any

import pytest

from app import librosa_loader

APP = Path(__file__).resolve().parent.parent / "app"


@pytest.fixture
def caching() -> Any:
    pytest.importorskip("librosa")
    librosa_loader.load_librosa()
    from numba.core import caching

    return caching


def _cache_file(caching: Any, folder: Path) -> Any:
    return caching.IndexDataCacheFile(str(folder), "pitch.f-1.py311", (1.0, 1))


def _interleaved_saves(caching: Any, folder: Path) -> tuple[Any, Any]:
    """Two processes save different keys; both read the index before either writes it."""
    a, b = _cache_file(caching, folder), _cache_file(caching, folder)
    write_a, write_b = a._save_index, b._save_index

    def both_indexes(overloads_b: dict) -> None:
        write_a(pending["a"])
        write_b(overloads_b)

    def let_b_save_first(overloads_a: dict) -> None:
        pending["a"] = overloads_a
        b.save("key b", "code b")

    pending: dict[str, dict] = {}
    a._save_index, b._save_index = let_b_save_first, both_indexes
    a.save("key a", "code a")
    fresh = _cache_file(caching, folder)
    return fresh.load("key a"), fresh.load("key b")


def test_interleaved_saves_never_load_the_code_of_another_key(caching, tmp_path):
    # Key a lost its index entry: numba compiles it again.
    assert _interleaved_saves(caching, tmp_path) == (None, "code b")


def test_numba_itself_still_mixes_the_code_up(caching, tmp_path, monkeypatch):
    """Negative control. Fails once numba is fixed: then the patch can go."""
    cls = caching.IndexDataCacheFile
    monkeypatch.setattr(cls, "_data_name", cls._data_name.__wrapped__)

    assert _interleaved_saves(caching, tmp_path) == (None, "code a")


def test_a_process_never_reuses_its_own_file_name(caching, tmp_path):
    """Another process dropped our entry, a third one brings it back later."""
    ours, other = _cache_file(caching, tmp_path), _cache_file(caching, tmp_path)
    ours.save("key 1", "code 1")
    stale_index = other._load_index()
    other._save_index({})
    ours.save("key 2", "code 2")
    other._save_index({**ours._load_index(), **stale_index})

    fresh = _cache_file(caching, tmp_path)
    assert (fresh.load("key 1"), fresh.load("key 2")) == ("code 1", "code 2")


def test_another_numba_is_left_alone(caching, monkeypatch, caplog):
    def other_name(self: Any, number: int) -> str:
        return f"{number}.bin"

    monkeypatch.setattr(caching.IndexDataCacheFile, "_data_name", other_name)
    with caplog.at_level(logging.WARNING, logger=librosa_loader.logger.name):
        librosa_loader._patch_numba_cache()

    assert caching.IndexDataCacheFile._data_name is other_name
    assert len(caplog.records) == 1


# --- cache folder ---------------------------------------------------------- #


@pytest.fixture
def app_data(monkeypatch) -> Iterator[Path]:
    """Empty APPDATA, NUMBA_CACHE_DIR unset. Not tmp_path: too long for MAX_PATH."""
    pytest.importorskip("librosa")
    root = Path(tempfile.mkdtemp())
    monkeypatch.delenv("LMS_DATA_DIR")
    monkeypatch.setenv("APPDATA", str(root))
    monkeypatch.setenv("NUMBA_CACHE_DIR", "recorded, so that monkeypatch restores it")
    monkeypatch.delenv("NUMBA_CACHE_DIR")
    yield root
    shutil.rmtree(root, ignore_errors=True)


def test_cache_folder_is_below_the_app_data_and_named_after_the_versions(app_data):
    import librosa
    import llvmlite
    import numba

    librosa_loader._set_cache_dir()

    folder = Path(os.environ["NUMBA_CACHE_DIR"])
    assert folder.parent == app_data / "MusicLibraryManager" / "numba"
    assert folder.name == "_".join((numba.__version__, llvmlite.__version__, librosa.__version__))
    assert list(folder.iterdir()) == []


def test_a_cache_folder_that_is_already_set_wins(app_data, monkeypatch):
    monkeypatch.setenv("NUMBA_CACHE_DIR", "mine")
    librosa_loader._set_cache_dir()

    assert os.environ["NUMBA_CACHE_DIR"] == "mine"
    assert list(app_data.iterdir()) == []


def test_a_folder_that_cannot_be_created_is_only_a_warning(app_data, monkeypatch, caplog):
    blocker = app_data / "file"
    blocker.touch()
    monkeypatch.setenv("APPDATA", str(blocker))
    with caplog.at_level(logging.WARNING, logger=librosa_loader.logger.name):
        librosa_loader._set_cache_dir()

    assert "NUMBA_CACHE_DIR" not in os.environ
    assert len(caplog.records) == 1


def test_packaged_sidecar_uses_the_folder_too(caching, tmp_path, monkeypatch):
    """PyInstaller leaves relative source paths that do not exist on disk."""
    monkeypatch.setattr(caching.config, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    py_file = os.path.join("librosa", "core", "pitch.py")
    numbas_own = caching._UserProvidedCacheLocator
    data_file = caching.IndexDataCacheFile
    monkeypatch.setattr(data_file, "_data_name", data_file._data_name.__wrapped__)
    monkeypatch.setattr(
        caching.CacheImpl, "_locator_classes", list(caching.CacheImpl._locator_classes)
    )
    librosa_loader._patch_numba_cache()
    ours = caching.CacheImpl._locator_classes[0]  # numba takes the first that fits

    def func() -> None: ...

    assert numbas_own.from_function(func, py_file) is None  # why ours is needed
    first = ours.from_function(func, py_file).get_cache_path()
    monkeypatch.chdir(tmp_path)
    assert ours.from_function(func, py_file).get_cache_path() == first
    assert Path(first).is_relative_to(tmp_path / "cache")
    assert Path(first).is_dir()


# --- one import place, and pools that recover ------------------------------ #


def test_librosa_is_imported_in_one_place_only():
    offenders = []
    for path in sorted(APP.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            if any(name.split(".")[0] in ("librosa", "numba") for name in names):
                offenders.append(path.relative_to(APP).as_posix())
    assert set(offenders) == {"librosa_loader.py"}, "use app.librosa_loader.load_librosa()"


def _pool_owner(name: str) -> Any:
    if name == "AudioAnalyzer":
        from app.audio_analyzer import AudioAnalyzer

        return AudioAnalyzer
    pytest.importorskip("numpy")
    from app.analysis_engine import AnalysisEngine

    return AnalysisEngine


@pytest.mark.parametrize("name", ["AnalysisEngine", "AudioAnalyzer"])
def test_a_dead_worker_costs_its_job_but_not_the_next_one(name, monkeypatch):
    owner = _pool_owner(name)
    monkeypatch.setattr(os, "cpu_count", lambda: 2)
    monkeypatch.setattr(owner, "_executor", None)
    try:
        doomed = owner.get_executor().submit(os._exit, 1)
        with pytest.raises(BrokenProcessPool):
            doomed.result(timeout=60)

        assert owner.get_executor().submit(abs, -7).result(timeout=60) == 7
        assert owner.get_executor() is owner.get_executor()  # a healthy pool stays
    finally:
        owner.shutdown()
