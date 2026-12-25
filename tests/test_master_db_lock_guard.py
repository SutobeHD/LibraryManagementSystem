"""Every writer of Rekordbox's ``master.db`` holds ``_db_write_lock``: checked on the source.

``app/database.py:serialise_mutators`` wraps the library classes by method name. That alone
misses a writer with another name, or one that talks to rbox directly. The guard here does
not look at names: it finds the rbox write calls in ``app/`` and asks how each is covered.

A call is covered when it

* sits in a ``with db_lock():`` block (or ``with _db_write_lock:``),
* goes to a library object whose method is wrapped (``db.create_playlist(...)``), or
* sits in a function that only runs under the lock: a wrapped method, or a private helper
  every caller of which is covered.

Fix for a finding: take ``db_lock()`` around the row read AND the write (``update_content``
writes the whole row), or go through the facade ``app.database.db``.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from app import database
from app.database import RekordboxDB, RekordboxXMLDB
from app.live_database import LiveRekordboxDB

APP = Path(__file__).resolve().parent.parent / "app"

#: Methods of rbox 0.1.7's ``MasterDb`` that write.
RBOX_WRITES = frozenset(
    {
        *(f"create_{k}" for k in ("album", "artist", "content", "genre", "key", "label")),
        *(f"delete_{k}" for k in ("album", "artist", "genre", "key", "label")),
        *(f"insert_{k}" for k in ("album", "artist", "genre", "key", "label")),
        *(f"update_{k}" for k in ("album", "artist", "content", "genre", "key", "label")),
        *(
            f"update_content_{k}"
            for k in (
                "album",
                "artist",
                "composer",
                "genre",
                "key",
                "label",
                "original_artist",
                "path",
                "remixer",
            )
        ),
        "create_playlist",
        "create_playlist_folder",
        "create_playlist_node",
        "create_playlist_song",
        "delete_playlist",
        "delete_playlist_song",
        "delete_playlist_songs",
        "insert_playlist",
        "insert_playlist_song",
        "move_playlist",
        "move_playlist_song",
        "move_playlist_songs",
        "move_playlists",
        "rename_playlist",
        "set_unsafe_writes",
    }
)
#: Writers without an rbox name: the MyTag probe (names tried at run time) and
#: pyrekordbox's session, which is opened only to write cues.
OTHER_WRITES = frozenset({"_try_call", "Rekordbox6Database"})
#: These open a stick's exportLibrary.db (or build its template), never master.db.
STICK_MODULES = frozenset({"usb_one_library.py", "usb_history.py", "templates/build_template.py"})
#: Modules that get the facade ``app.database.db`` handed in, and what they call it.
FACADE_ARGUMENT = {
    "artist_store/merge.py": "db",
    "artist_store/projection.py": "db",
    "metadata_fixer/applier.py": "db",
    "soundcloud_api.py": "self.db",
}
LIBRARY_CLASSES = (RekordboxDB, RekordboxXMLDB, LiveRekordboxDB)

_Function = (ast.FunctionDef, ast.AsyncFunctionDef)


def _wrapped(cls: type, name: str) -> bool:
    return hasattr(vars(cls).get(name), "__wrapped__")


class _Module:
    """One source file with parent links, to answer "does this call run under the lock?"."""

    def __init__(self, name: str, source: str, classes: tuple[type, ...] = LIBRARY_CLASSES):
        self.name = name
        self.classes = {cls.__name__: cls for cls in classes}
        self.tree = ast.parse(source)
        self.parents = {c: p for p in ast.walk(self.tree) for c in ast.iter_child_nodes(p)}
        self.facade = {FACADE_ARGUMENT[name]} if name in FACADE_ARGUMENT else set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("database"):
                self.facade |= {a.asname or a.name for a in node.names if a.name == "db"}

    def writes(self) -> list[ast.Call]:
        found = []
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in OTHER_WRITES or (isinstance(func, ast.Attribute) and name in RBOX_WRITES):
                found.append(node)
        return found

    def place(self, node: ast.AST) -> str:
        names = []
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, (*_Function, ast.ClassDef)):
                names.append(node.name)
        return f"{self.name}:{'.'.join(reversed(names)) or '<module>'}"

    def _through_library_object(self, call: ast.Call) -> bool:
        if not isinstance(call.func, ast.Attribute):
            return False
        receiver, method = ast.unparse(call.func.value), call.func.attr
        if receiver in self.facade:
            return _wrapped(RekordboxDB, method)
        if receiver == "self":
            cls = self._class_of(call)
            return cls is not None and _wrapped(cls, method)
        if receiver.rpartition(".")[2] == "active_db":
            return _wrapped(LiveRekordboxDB, method) and _wrapped(RekordboxXMLDB, method)
        return False

    def _class_of(self, node: ast.AST) -> type | None:
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, ast.ClassDef):
                return self.classes.get(node.name)
        return None

    def covered(self, node: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        if isinstance(node, ast.Call) and self._through_library_object(node):
            return True
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, (ast.With, ast.AsyncWith)) and any(
                "db_lock(" in (ctx := ast.unparse(item.context_expr)) or ctx == "_db_write_lock"
                for item in node.items
            ):
                return True
            if isinstance(node, _Function):
                return self._only_runs_locked(node, seen)
        return False

    def _only_runs_locked(self, func: ast.AST, seen: frozenset[str]) -> bool:
        name = func.name  # type: ignore[attr-defined]
        parent = self.parents.get(func)
        if isinstance(parent, ast.ClassDef):
            cls = self.classes.get(parent.name)
            if cls is not None and _wrapped(cls, name):
                return True
            private = name.startswith("_") or parent.name.startswith("_")
        else:  # a nested function can only be reached through the one around it
            private = name.startswith("_") or not isinstance(parent, ast.Module)
        if not private or name in seen:
            return False
        uses = [
            node
            for node in ast.walk(self.tree)
            if (isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load))
            or (isinstance(node, ast.Attribute) and node.attr == name)
        ]
        return bool(uses) and all(self.covered(use, seen | {name}) for use in uses)


def _app_modules() -> list[_Module]:
    names = sorted(str(p.relative_to(APP).as_posix()) for p in APP.rglob("*.py"))
    return [
        _Module(name, (APP / name).read_text(encoding="utf-8"))
        for name in names
        if name not in STICK_MODULES
    ]


def test_every_master_db_write_holds_the_lock() -> None:
    unlocked = [
        f"{module.place(call)} line {call.lineno}: {ast.unparse(call.func)}"
        for module in _app_modules()
        for call in module.writes()
        if not module.covered(call)
    ]
    assert not unlocked, "master.db written without db_lock():\n" + "\n".join(unlocked)


def test_the_guard_sees_the_writers_there_are() -> None:
    places = {module.place(call) for module in _app_modules() for call in module.writes()}
    assert {
        "analysis_db_writer.py:AnalysisDBWriter._update_db",
        "artist_store/merge.py:apply",
        "batch_worker.py:apply_batch_comment",
        "library_format_swap.py:FormatSwapEngine.execute",
        "live_database.py:LiveRekordboxDB._restore_rows",
        "live_database.py:LiveRekordboxDB.add_track",
        "live_database.py:LiveRekordboxDB.create_mytag",
        "metadata_fixer/applier.py:_restore_column",
        "phrase_db_writer.py:write_phrase_memory_cues",
        "playcount_sync.py:_write_pc_playcounts",
    } <= places


_LOCKED = {
    "with block": "def f(m):\n    with db_lock():\n        m.update_content(row)\n",
    "lock object": "def f(m):\n    with _db_write_lock:\n        m.update_content(row)\n",
    "helper of locked callers": (
        "def _write(m):\n    m.update_content(row)\n"
        "def f(m):\n    with db_lock():\n        _write(m)\n"
    ),
    "facade": "from .database import db\ndef f():\n    db.create_playlist('x')\n",
    "active library": "from .database import db\ndef f():\n    db.active_db.delete_playlist(1)\n",
}
_UNLOCKED = {
    "bare write": "def f(m):\n    m.update_content(row)\n",
    "lock released before": (
        "def f(m):\n    with db_lock():\n        row = m.get(1)\n    m.update_content(row)\n"
    ),
    "one caller without the lock": (
        "def _write(m):\n    m.update_content(row)\n"
        "def f(m):\n    with db_lock():\n        _write(m)\n"
        "def g(m):\n    _write(m)\n"
    ),
    "helper handed on as a callback": (
        "def _write(m):\n    m.update_content(row)\ndef f(m, pool):\n    pool.submit(_write, m)\n"
    ),
    "helper nobody calls": "def _write(m):\n    m.update_content(row)\n",
    "rbox handle of the facade": (
        "from .database import db\ndef f():\n    db.live_db.db.update_content(row)\n"
    ),
    "public method of an unwrapped class": (
        "class Writer:\n    def commit(self):\n        self.db.create_content('a.mp3')\n"
    ),
}


@pytest.mark.parametrize("source", _LOCKED.values(), ids=_LOCKED)
def test_the_guard_accepts_a_locked_write(source: str) -> None:
    module = _Module("example.py", source)
    assert [module.covered(call) for call in module.writes()] == [True]


@pytest.mark.parametrize("source", _UNLOCKED.values(), ids=_UNLOCKED)
def test_the_guard_reports_an_unlocked_write(source: str) -> None:
    module = _Module("example.py", source)
    assert [module.covered(call) for call in module.writes()] == [False]


def test_the_write_list_matches_the_installed_rbox() -> None:
    rbox = pytest.importorskip("rbox")
    verbs = ("create_", "delete_", "insert_", "move_", "rename_", "set_", "update_", "add_")
    assert {n for n in dir(rbox.MasterDb) if n.startswith(verbs)} == RBOX_WRITES


@pytest.mark.parametrize("cls", LIBRARY_CLASSES, ids=lambda c: c.__name__)
def test_mutators_are_wrapped_and_reads_are_not(cls: type) -> None:
    public = {
        name: attr
        for name, attr in vars(cls).items()
        if inspect.isfunction(attr) and not name.startswith("_")
    }
    mutators = {n for n in public if n.startswith(database._MUTATOR_PREFIXES)}
    assert {"add_track", "delete_playlist", "create_playlist"} <= mutators
    assert [n for n in sorted(mutators) if not hasattr(public[n], "__wrapped__")] == []
    assert [
        n
        for n in sorted(public)
        if n.startswith(("get_", "list_", "find_", "evaluate_"))
        and hasattr(public[n], "__wrapped__")
    ] == []


def test_a_wrapped_mutator_holds_the_lock_and_gives_it_back() -> None:
    seen: list[bool] = []

    @database.serialise_mutators
    class Library:
        def update_thing(self) -> None:
            seen.append(database._db_write_lock._is_owned())  # type: ignore[attr-defined]

        def get_thing(self) -> None:
            seen.append(database._db_write_lock._is_owned())  # type: ignore[attr-defined]

    Library().update_thing()
    Library().get_thing()
    assert seen == [True, False]
