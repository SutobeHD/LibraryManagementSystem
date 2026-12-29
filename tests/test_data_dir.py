"""``app/data_dir.py``: one data folder for all stores, moved by ``LMS_DATA_DIR``.

On Windows platformdirs ignores APPDATA/LOCALAPPDATA, so a run on a copy of the library
that set only those wrote its session token and databases into the real folder.
The folder the app would take by default is faked in every test here.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import platformdirs
import pytest

from app import (
    anlz_sidecar,
    auth,
    auth_db,
    data_dir,
    duplicate_scan,
    library_artwork,
    librosa_loader,
    rbep_parser,
    recommender,
    track_vector_store,
)
from app.artist_store import schema as artist_schema
from app.extended_finder import store as extended_store
from app.metadata_fixer import schema as fixer_schema
from app.quality_audit import store as quality_store
from app.track_edits import schema as edits_schema

# What every start of the backend does first (stdout then carries the token: never echo it).
_PUBLISH = "from app.auth import publish_session_token; publish_session_token()"
ROOT = Path(__file__).resolve().parent.parent
APP = "MusicLibraryManager"

# Below the per-user data folder.
LOCAL: dict[str, tuple[Callable[[], Path], str]] = {
    "auth": (auth._token_file_path, ".session-token"),
    "auth_db": (auth_db._db_path, "auth.db"),
    "artist_store": (artist_schema._db_path, "artists.db"),
    "extended_finder": (extended_store.db_path, "track_suggestions.db"),
    "metadata_fixer": (fixer_schema._db_path, "metadata_fixer_log.db"),
    "quality_audit": (quality_store.db_path, "quality_audit.db"),
    "track_edits": (edits_schema._db_path, "track_edits.db"),
    "recommender": (recommender.log_path, "recommendations.log.jsonl"),
    "track_vectors": (track_vector_store.db_path, "track_vectors.db"),
}


def _numba_parent() -> Path:
    pytest.importorskip("librosa")
    return librosa_loader._cache_dir().parent  # the last part names the versions


# Below %APPDATA%; the per-user data folder without that variable.
ROAMING: dict[str, tuple[Callable[[], Path], str]] = {
    "duplicate_scan": (duplicate_scan.fingerprint_db_path, "fingerprints.db"),
    "library_artwork": (library_artwork._lms_data_dir, ""),
    "librosa_loader": (_numba_parent, "numba"),
    "rbep_parser": (rbep_parser.projects_dir, "edit-projects"),
}
ALL = {**LOCAL, **ROAMING}
# Taken here: conftest replaces the function for the length of each test.
_anlz_cache_root = anlz_sidecar.anlz_cache_root


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Fake default folders ``Local`` / ``Caches`` / ``Roaming``, ``LMS_DATA_DIR`` unset."""

    def _fake(kind: str) -> Callable[..., str]:
        def _dir(appname: str, *, appauthor: bool, roaming: bool = False) -> str:
            assert (appauthor, roaming) == (False, False)
            return str(tmp_path / kind / appname)

        return _dir

    monkeypatch.setattr(data_dir, "user_data_dir", _fake("Local"))
    monkeypatch.setattr(data_dir, "user_cache_dir", _fake("Caches"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
    monkeypatch.delenv("LMS_DATA_DIR")
    for pinned in (
        quality_store.ENV_DB_PATH,
        track_vector_store.ENV_DB_PATH,
        extended_store.ENV_DB_PATH,
    ):
        monkeypatch.delenv(pinned, raising=False)
    return tmp_path


@pytest.mark.parametrize("name", LOCAL)
def test_default_is_the_per_user_data_folder(host: Path, name: str) -> None:
    resolve, tail = LOCAL[name]
    assert resolve() == host / "Local" / APP / tail


@pytest.mark.parametrize("name", ROAMING)
def test_default_is_appdata_and_the_data_folder_without_it(
    host: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    resolve, tail = ROAMING[name]
    assert resolve() == host / "Roaming" / APP / tail
    monkeypatch.delenv("APPDATA")
    assert resolve() == host / "Local" / APP / tail


def test_default_of_the_anlz_cache(host: Path) -> None:
    assert _anlz_cache_root() == host / "Caches" / APP / "anlz"


def test_default_is_what_platformdirs_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LMS_DATA_DIR")  # conftest's resolver: still inside the sandbox
    assert data_dir.app_data_dir() == Path(
        platformdirs.user_data_dir(APP, appauthor=False, roaming=False)
    )
    assert data_dir.app_cache_dir() == Path(platformdirs.user_cache_dir(APP, appauthor=False))


@pytest.mark.parametrize("name", ALL)
def test_the_variable_moves_every_store(
    host: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    target = host / "not" / "there yet"
    monkeypatch.setenv("LMS_DATA_DIR", str(target))
    resolve, tail = ALL[name]
    assert resolve() == target / tail
    assert target.is_dir()


def test_the_variable_moves_the_anlz_cache(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LMS_DATA_DIR", str(host / "data"))
    assert _anlz_cache_root() == host / "data" / "Cache" / "anlz"


def test_the_quality_db_pin_wins(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LMS_DATA_DIR", str(host / "data"))
    monkeypatch.setenv(quality_store.ENV_DB_PATH, str(host / "q.db"))
    assert quality_store.db_path() == host / "q.db"


@pytest.mark.parametrize("bad", ["", "  ", "data", "./data", "~/data", "FILE", "FILE/below"])
def test_a_bad_value_is_an_error(host: Path, monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    blocker = host / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("LMS_DATA_DIR", bad.replace("FILE", str(blocker)))
    for resolve in (
        data_dir.app_data_dir,
        lambda: data_dir.app_data_dir(prefer_appdata=True),
        data_dir.app_cache_dir,
    ):
        with pytest.raises(data_dir.DataDirError, match="LMS_DATA_DIR"):
            resolve()
    assert blocker.read_text(encoding="utf-8") == "x"


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows strips the space")
def test_a_trailing_space_is_an_error_that_names_the_variable(tmp_path: Path) -> None:
    """cmd: ``set LMS_DATA_DIR=C:\\x && python ...``. mkdir strips the space, open does not."""
    value = f"{tmp_path / 'data'} "
    proc, cwd = _run_plain_child(tmp_path, _PUBLISH, {**os.environ, "LMS_DATA_DIR": value})

    assert proc.returncode != 0
    assert "DataDirError: LMS_DATA_DIR=" in proc.stderr
    assert list(cwd.iterdir()) == []


def test_a_folder_without_write_permission_is_an_error(
    host: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = host / "locked"
    locked.mkdir()
    monkeypatch.setenv("LMS_DATA_DIR", str(locked))

    def _icacls(*args: str) -> None:
        subprocess.run(["icacls", str(locked), *args], check=True, capture_output=True, timeout=30)

    if sys.platform == "win32":
        _icacls("/deny", "*S-1-1-0:(WD)")  # everyone: no new files
    elif os.geteuid() == 0:
        pytest.skip("root writes everywhere")
    else:
        locked.chmod(0o500)
    try:
        with pytest.raises(data_dir.DataDirError, match="LMS_DATA_DIR"):
            data_dir.app_data_dir()
    finally:
        if sys.platform == "win32":
            _icacls("/remove:d", "*S-1-1-0")
        else:
            locked.chmod(0o700)
    assert data_dir.app_data_dir() == locked  # a failure is not remembered
    assert list(locked.iterdir()) == []


def test_the_guide_names_every_file_in_the_working_directory() -> None:
    """A run on a copy writes these next to the code; the guide has to say so."""
    names = set()
    for path in (ROOT / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and node.args):
                continue
            func, arg = node.func, node.args[0]
            called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if called != "Path" and not called.endswith("FileHandler"):
                continue
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                name = arg.value.removeprefix("./")
                if re.fullmatch(r"\w[\w.-]*", name):  # no drive, home or absolute path
                    names.add(name)
    guide = (ROOT / "docs" / "e2e-testing.md").read_text(encoding="utf-8")
    line = next(ln for ln in guide.splitlines() if ln.startswith("- Files in the working dir"))
    assert {"settings.json", "usb_sync.log", "logs"} <= names
    assert sorted(n for n in names if f"`{n}`" not in line and f"`{n}/" not in line) == []


def test_only_data_dir_asks_platformdirs() -> None:
    """A direct call would write to the real folder in a run on a copy."""
    offenders = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        if path == ROOT / "app" / "data_dir.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            if any(n.split(".")[0] == "platformdirs" for n in names):
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{node.lineno}")
    assert offenders == [], "use app.data_dir.app_data_dir() / app_cache_dir()"


# The defaults are replaced before the app is imported: a miss lands in the fake folder.
_CHILD = r"""
import json, sys
import platformdirs
from pathlib import Path
fake = sys.argv[1]
platformdirs.user_data_dir = lambda app, **_: str(Path(fake) / "Local" / app)
platformdirs.user_cache_dir = lambda app, **_: str(Path(fake) / "Caches" / app)
import app.main
from app import auth, auth_db, library_artwork, recommender, track_vector_store
from app.artist_store import schema as artists
from app.extended_finder import store as extended
from app.metadata_fixer import schema as fixer
from app.quality_audit import store as quality
from app.track_edits import schema as edits
for module in (auth_db, artists, fixer, quality, edits):
    module._connect()
auth.publish_session_token()
extended.decisions()
recommender.log_event("1", "local", "default", [], 0.0)
with track_vector_store._connect():
    pass
print("@@RESULT@@" + json.dumps(str(library_artwork.COVERS_DIR)))
"""


def _run_child(tmp_path: Path, value: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Import ``app.main`` in a new process; the second result is its fake default root."""
    fake, cwd = tmp_path / "host", tmp_path / "cwd"
    fake.mkdir()
    cwd.mkdir()
    pins = (
        quality_store.ENV_DB_PATH,
        track_vector_store.ENV_DB_PATH,
        extended_store.ENV_DB_PATH,
    )
    env = {k: v for k, v in os.environ.items() if k not in pins}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(ROOT), env.get("PYTHONPATH")]))
    env.update({k: str(fake) for k in ("APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME")})
    env["LMS_DATA_DIR"] = value
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(fake)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    return proc, fake


def test_a_backend_with_the_variable_leaves_the_default_folder_alone(tmp_path: Path) -> None:
    target = tmp_path / "data"
    proc, fake = _run_child(tmp_path, str(target))

    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("@@RESULT@@")]
    assert proc.returncode == 0 and lines, proc.stderr[-2000:]
    assert Path(json.loads(lines[-1][len("@@RESULT@@") :])) == target / "covers"
    assert {tail for _, tail in LOCAL.values()} <= {p.name for p in target.iterdir()}
    assert list(fake.rglob("*")) == []


def test_a_backend_with_a_bad_value_does_not_start(tmp_path: Path) -> None:
    proc, fake = _run_child(tmp_path, "relative/folder")

    assert proc.returncode != 0
    assert "LMS_DATA_DIR must be an absolute path" in proc.stderr
    assert list(fake.rglob("*")) == []


@pytest.mark.parametrize("bad", ["", ".", "rel/folder"])
def test_a_relative_default_is_an_error(
    host: Path, monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    for name in ("user_data_dir", "user_cache_dir"):
        monkeypatch.setattr(data_dir, name, lambda app, **_: os.path.join(bad, app))
    for resolve in (data_dir.app_data_dir, data_dir.app_cache_dir):
        with pytest.raises(data_dir.DataDirError, match="set LMS_DATA_DIR"):
            resolve()
    monkeypatch.setenv("APPDATA", bad or ".")
    with pytest.raises(data_dir.DataDirError, match="set LMS_DATA_DIR"):
        data_dir.app_data_dir(prefer_appdata=True)


def _run_plain_child(
    tmp_path: Path, code: str, env: dict[str, str]
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Run ``code`` with the real platformdirs resolver; the second result is its cwd."""
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=cwd,
        env={**env, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    return proc, cwd


@pytest.mark.parametrize(
    "code",
    [_PUBLISH, "from app.data_dir import app_cache_dir; app_cache_dir()"],
    ids=["data", "cache"],
)
def test_a_child_without_a_user_folder_stops(tmp_path: Path, code: str) -> None:
    """Windows: ``USERPROFILE`` without ``AppData/Local``. Elsewhere: a relative ``HOME``."""
    profile = tmp_path / "profile"
    profile.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "LMS_"))}
    env["USERPROFILE"] = str(profile)
    env["HOME"] = "profile"
    proc, cwd = _run_plain_child(tmp_path, code, env)

    assert proc.returncode != 0
    assert "DataDirError" in proc.stderr and "set LMS_DATA_DIR" in proc.stderr
    assert list(cwd.iterdir()) == []


@pytest.mark.parametrize("inherited", [True, False], ids=["variable", "home-only"])
def test_a_child_of_a_test_stays_in_the_sandbox(tmp_path: Path, inherited: bool) -> None:
    """What conftest sets is enough for a child, also for one that drops the variable."""
    code = f"{_PUBLISH}; import app.auth; print('@@RESULT@@' + str(app.auth._token_file_path()))"
    env = dict(os.environ)
    if not inherited:
        del env["LMS_DATA_DIR"]
    proc, cwd = _run_plain_child(tmp_path, code, env)

    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("@@RESULT@@")]
    assert proc.returncode == 0 and lines, proc.stderr[-2000:]
    token_file = Path(lines[-1][len("@@RESULT@@") :])
    sandbox = Path(os.environ["HOME"]).parent
    assert token_file.is_absolute() and token_file.is_file()
    assert token_file.resolve().is_relative_to(sandbox.resolve())
    assert list(cwd.iterdir()) == []
