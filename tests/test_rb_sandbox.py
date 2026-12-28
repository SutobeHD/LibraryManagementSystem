"""scripts/rb_sandbox.py on made-up Pioneer trees (plan Step 8.0, T57 + T58, TM14).

Nothing here looks at the real Rekordbox folders: `real_roots` is blocked for every test
and all locations are temp folders. Rekordbox itself is always a stub.
"""

from __future__ import annotations

import ast
import contextlib
import hashlib
import io
import json
import os
import random
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import rb_sandbox as rb  # noqa: E402

WINDOWS = os.name == "nt"
LONG = "/".join(["ein ziemlich langer Ordnername " + "x" * 40] * 5)  # > 260 characters


class World:
    """What the stubs report: network, running programs, answers of the user."""

    def __init__(self) -> None:
        self.up: list[str] = []
        self.rekordbox: list[str] = []
        self.app: list[str] = []


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World()

    def blocked() -> rb.Roots:
        raise AssertionError("a test must never ask for the real folders")

    monkeypatch.setattr(rb, "real_roots", blocked)
    monkeypatch.setattr(rb, "_start_log", lambda: None)
    monkeypatch.setattr(rb, "is_windows", lambda: True)
    monkeypatch.setattr(rb, "adapters_up", lambda: list(w.up))
    monkeypatch.setattr(rb, "rekordbox_programs", lambda: list(w.rekordbox))
    monkeypatch.setattr(rb, "app_programs", lambda: list(w.app))
    monkeypatch.setattr(rb, "SPACE_RESERVE", 0)
    monkeypatch.setattr(rb, "RENAME_TRIES", 2)
    monkeypatch.setattr(rb, "RENAME_PAUSE_SECONDS", 0.01)
    monkeypatch.setattr(rb, "WATCH_SECONDS", 0.02)
    monkeypatch.setattr(rb, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(rb.os, "fsync", lambda _fd: None)  # only costs time here
    return w


def put(base: Path, rel: str, data: bytes) -> str:
    path = rb._at(rb._x(base), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def settings_xml(db_dir: Path) -> bytes:
    return f'<PROPERTIES><VALUE name="masterDbDirectory" val="{db_dir}"/></PROPERTIES>'.encode()


@pytest.fixture
def file_count() -> int:
    """Analysis files in the tree; tests that prove a full round trip raise it to 300."""
    return 30


@pytest.fixture
def roots(tmp_path: Path, file_count: int) -> rb.Roots:
    """A Pioneer tree with umlauts, long paths, empty folders and read-only files."""
    r = rb.Roots(tmp_path / "Roaming", tmp_path / "Local", (tmp_path / "Programs",))
    rng = random.Random(7)
    db = r.pioneer / "rekordbox"
    put(db, "master.db", rng.randbytes(300_000))
    put(db, "master.db-wal", rng.randbytes(9_000))
    put(db, "masterPlaylists6.xml", b"<xml/>")
    for i in range(file_count):
        put(db, f"share/PIONEER/USBANLZ/{i % 40:03d}/{i:04d}/ANLZ0000.DAT", rng.randbytes(i * 7))
    for i in range(40):
        put(db, f"share/Bücher & Größen/Straße {i} ünïcode ♫.EXT", rng.randbytes(500 + i))
    put(db, f"{LONG}/tief unten.dat", b"long")
    for i in range(20):
        os.chmod(put(db, f"share/nur lesen/{i}.dat", rng.randbytes(64)), stat.S_IREAD)
    os.makedirs(rb._at(rb._x(db), "share/leer/ganz leer"))
    put(r.pioneer / "rekordbox6", "rekordbox3.settings", settings_xml(db))
    options = {"options": [["db-path", str(db / "master.db")], ["port", "1"]]}
    put(r.pioneer / "rekordboxAgent", "storage/options.json", json.dumps(options).encode())
    put(r.pioneer, "other/keep.txt", b"outside")
    put(r.local_pioneer, "cache/x.bin", b"outside")
    put(r.programs[0], "rekordbox 6.8.4/rekordbox.exe", b"")
    put(r.programs[0], "rekordbox 7.10.0/rekordbox.exe", b"")
    put(r.programs[0], "rekordbox 7.3.0/rekordbox.exe", b"")
    return r


def digest_tree(roots: rb.Roots) -> dict[str, str]:
    """Independent of the script's own compare: every file, folder and hash of the 3 folders."""
    found = {}
    for name in rb.FOLDERS:
        base = rb._x(roots.pioneer / name)
        for folder, dirs, files in os.walk(base):
            rel = os.path.relpath(folder, base)
            found |= {f"{name}/{rel}/{d}/": "dir" for d in dirs}
            for f in files:
                data = open(os.path.join(folder, f), "rb").read()  # noqa: SIM115
                found[f"{name}/{rel}/{f}"] = hashlib.sha256(data).hexdigest()
    return found


def do_backup(roots: rb.Roots) -> str:
    code, stamp = rb.backup(roots)
    assert code == rb.EXIT_OK
    return stamp


def change_live(roots: rb.Roots, in_session: bool = True) -> None:
    """What a session leaves behind: changed, added and deleted files, a new folder.

    `in_session=False`: the same changes, but from normal work with no session open.
    """
    db = roots.pioneer / "rekordbox"
    put(db, "master.db", b"changed by the session")
    put(db, "share/neu/neu.dat", b"added")
    for i in range(0, 30, 10):
        os.unlink(db / f"share/PIONEER/USBANLZ/{i:03d}/{i:04d}/ANLZ0000.DAT")
    os.rmdir(rb._at(rb._x(db), "share/leer/ganz leer"))
    put(roots.pioneer / "rekordbox6", "neu.settings", b"<x/>")
    if in_session:
        for stamp in (p.name.removeprefix("real-") for p in roots.store.glob("real-*")):
            rb.mark_session(roots, stamp, open=True)


def run(monkeypatch: pytest.MonkeyPatch, roots: rb.Roots, *argv: str) -> int:
    monkeypatch.setattr(rb, "real_roots", lambda: roots)
    return rb.main(list(argv))


def answers(monkeypatch: pytest.MonkeyPatch, *replies: str) -> None:
    left = list(replies)
    monkeypatch.setattr("builtins.input", lambda _prompt="": left.pop(0))


# --- T57 -------------------------------------------------------------------------------


@pytest.mark.parametrize("file_count", [300])
def test_backup_verify_restore(roots, monkeypatch, capsys) -> None:
    before = digest_tree(roots)
    assert len(before) > 400
    stamp = do_backup(roots)
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK
    backup_before = rb.scan_tree(roots.backup(stamp)).state()

    change_live(roots)
    changed = digest_tree(roots)
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_DIFFERENCE
    assert "+ rekordbox/share/neu/neu.dat" in rb.compare_live(roots, rb.load_verified(roots, stamp))
    assert "NICHT gleich" in capsys.readouterr().out
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert digest_tree(roots) == before
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK
    read_only = os.stat(roots.pioneer / "rekordbox/share/nur lesen/3.dat")
    assert not read_only.st_mode & stat.S_IWRITE

    # The replaced folder is kept, complete; the unchanged third folder was not touched.
    kept = sorted(n for n in os.listdir(roots.pioneer) if rb.REPLACED in n)
    assert [n.split(".")[0] for n in kept] == ["rekordbox", "rekordbox6"]
    kept_files = rb.scan_tree(roots.pioneer / kept[0]).files
    assert len(kept_files) == sum(
        1 for k, v in changed.items() if k.startswith("rekordbox/") and v != "dir"
    )
    assert rb.scan_tree(roots.backup(stamp)).state() == backup_before

    # A second restore has nothing to do and makes no more copies.
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert sorted(n for n in os.listdir(roots.pioneer) if rb.REPLACED in n) == kept


@pytest.mark.parametrize("damage", ["byte", "missing", "extra", "manifest", "sum"])
def test_damaged_backup_is_refused(roots, monkeypatch, capsys, damage) -> None:
    stamp = do_backup(roots)
    change_live(roots)
    live = digest_tree(roots)
    folder = roots.backup(stamp)
    db = folder / "rekordbox" / "master.db"
    if damage == "byte":
        data = bytearray(db.read_bytes())
        data[1000] ^= 1
        db.write_bytes(data)
    elif damage == "missing":
        db.unlink()
    elif damage == "extra":
        (folder / "rekordbox" / "extra").write_bytes(b"")
    elif damage == "manifest":
        path = folder / rb.MANIFEST
        path.write_text(path.read_text("utf-8").replace("master.db", "../master.db"), "utf-8")
    else:
        (folder / rb.MANIFEST_SUM).unlink()
    for command in ("restore", "verify", "probe"):
        assert run(monkeypatch, roots, command, stamp) == rb.EXIT_REFUSED
        assert "beschädigt" in capsys.readouterr().out
    assert digest_tree(roots) == live


def test_manifest_with_unsafe_path_is_refused() -> None:
    folder = {"files": {"../x": [1, "a"]}, "dirs": [], "links": []}
    data = {"version": 1, "stamp": "20260101-000000", "outside": {}}
    data["folders"] = {"rekordbox": folder, "rekordbox6": None, "rekordboxAgent": None}
    with pytest.raises(ValueError, match="unsafe"):
        rb.Manifest.from_json(json.dumps(data))


def test_restore_brings_back_missing_and_removes_new_folders(roots, monkeypatch) -> None:
    for path in (roots.pioneer / "rekordboxAgent",):
        os.rename(path, roots.pioneer.parent / "gone")
    before = digest_tree(roots)
    stamp = do_backup(roots)
    put(roots.pioneer / "rekordboxAgent", "new.json", b"{}")
    os.rename(roots.pioneer / "rekordbox", roots.pioneer.parent / "lost")
    rb.mark_session(roots, stamp, open=True)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert digest_tree(roots) == before
    assert not (roots.pioneer / "rekordboxAgent").exists()


def set_aside(roots: rb.Roots) -> list[str]:
    return [n for n in os.listdir(roots.pioneer) if rb.REPLACED in n]


@pytest.mark.parametrize("why", ["closed", "newer backup", "forgotten"])
def test_restore_of_an_old_stamp_asks_first(roots, monkeypatch, capsys, why) -> None:
    """A wrong but valid stamp must not replace weeks of work without a word."""
    if why == "forgotten":
        monkeypatch.setattr(rb, "_now", lambda: "20260101-000000")
    before = digest_tree(roots)
    old = do_backup(roots)
    if why == "closed":
        rb.mark_session(roots, old, open=True)
        assert run(monkeypatch, roots, "verify", old) == rb.EXIT_OK
    change_live(roots, in_session=why != "closed")
    if why == "newer backup":
        rb.mark_session(roots, old, open=False)
        monkeypatch.setattr(rb, "_now", lambda: "20990101-000000")
        do_backup(roots)
        rb.mark_session(roots, old, open=True)
    work = digest_tree(roots)
    capsys.readouterr()

    answers(monkeypatch, "n")
    assert run(monkeypatch, roots, "restore", old) == rb.EXIT_REFUSED
    out = capsys.readouterr().out
    assert "ACHTUNG" in out and "nichts zurückgespielt" in out
    assert digest_tree(roots) == work
    assert set_aside(roots) == [] and rb.interrupted_restores(roots) == []

    answers(monkeypatch, "j")
    assert run(monkeypatch, roots, "restore", old) == rb.EXIT_OK
    assert "Zurück zum Stand vor dem Zurückspielen" in capsys.readouterr().out
    assert digest_tree(roots) == before

    # The way back of the guide: rename the live folder away and the kept one into its place.
    for kept in set_aside(roots):
        name = kept.split(".")[0]
        os.rename(roots.pioneer / name, roots.pioneer / f"{name}.alt")
        os.rename(roots.pioneer / kept, roots.pioneer / name)
    assert digest_tree(roots) == work


def test_restore_checks_the_new_folder_before_the_swap(roots, monkeypatch, capsys) -> None:
    stamp = do_backup(roots)
    change_live(roots)
    live = digest_tree(roots)
    real = rb.copy_file

    def bad_disk(src: str, dst: str) -> tuple[int, str]:
        result = real(src, dst)
        if dst.endswith("master.db"):
            Path(dst).write_bytes(b"not what was read")
        return result

    monkeypatch.setattr(rb, "copy_file", bad_disk)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
    assert "stimmt nicht" in capsys.readouterr().out
    assert digest_tree(roots) == live
    assert set_aside(roots) == []


@pytest.mark.parametrize(("attribute", "value"), [("rekordbox", "rekordbox.exe"), ("up", "WLAN")])
def test_restore_looks_again_right_before_the_swap(
    roots, world, monkeypatch, capsys, attribute, value
) -> None:
    """Copying takes minutes: Rekordbox can be opened or the network come up in between."""
    stamp = do_backup(roots)
    change_live(roots)
    live = digest_tree(roots)
    real = rb._prepare

    def meanwhile(*args) -> None:
        real(*args)
        setattr(world, attribute, [value])

    monkeypatch.setattr(rb, "_prepare", meanwhile)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
    assert value in capsys.readouterr().out
    assert digest_tree(roots) == live
    assert set_aside(roots) == []


@pytest.mark.parametrize("text", ["{broken", "[1]", "[]", '{"open": true, "online": 5}'])
def test_unreadable_session_stops_restore_before_the_swap(roots, monkeypatch, capsys, text) -> None:
    stamp = do_backup(roots)
    change_live(roots)
    live = digest_tree(roots)
    roots.session(stamp).write_text(text, encoding="utf-8")
    for command in ("restore", "verify"):
        assert run(monkeypatch, roots, command, stamp) == rb.EXIT_REFUSED
        assert "ist unlesbar" in capsys.readouterr().out
    assert digest_tree(roots) == live
    assert set_aside(roots) == [] and rb.interrupted_restores(roots) == []


@pytest.mark.skipif(not WINDOWS, reason="hidden is a file attribute on Windows only")
def test_hidden_files_stay_hidden_but_not_in_the_sandbox_copy(roots, monkeypatch) -> None:
    db = roots.pioneer / "rekordbox"

    def hidden(base: Path) -> list[bool]:
        paths = (base / "masterPlaylists6.xml", base / "share" / "leer", base / "master.db")
        return [bool(os.lstat(p).st_file_attributes & 0x2) for p in paths]

    for path in (db / "masterPlaylists6.xml", db / "share" / "leer"):
        rb._set_attributes(str(path), ~0, 0x2)
    assert hidden(db) == [True, True, False]
    stamp = do_backup(roots)
    assert hidden(roots.backup(stamp) / "rekordbox") == [True, True, False]
    change_live(roots)
    # A restore that was stopped: its hidden file is damaged and has to be written again.
    half = roots.pioneer / f"rekordbox{rb.NEW}{stamp}"
    rb._set_attributes(put(half, "masterPlaylists6.xml", b"half"), ~0, 0x2)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert hidden(db) == [True, True, False]

    # rbox and Rekordbox cannot overwrite a hidden file the plain way.
    rb.refresh_env(roots, rb.load_verified(roots, stamp))
    assert hidden(roots.env_roaming / "Pioneer" / "rekordbox") == [False, False, False]


# --- a restore that dies or meets a used file ------------------------------------------

KILLED_RUN = """
import os, sys, time
from pathlib import Path
sys.path[:0] = [{root!r}, {scripts!r}]
import rb_sandbox as rb
rb.adapters_up = rb.rekordbox_programs = rb.app_programs = lambda: []
rb.SPACE_RESERVE = 0
real, calls = getattr(rb, {hook!r}), []
def stop_at(*args):
    calls.append(1)
    if len(calls) == {at}:
        if {hook!r} == "copy_file":
            Path(args[1]).write_bytes(b"half a file")
        print("READY", os.getpid(), flush=True)
        time.sleep(600)
    return real(*args)
setattr(rb, {hook!r}, stop_at)
rb.restore(rb.Roots(Path({roaming!r}), Path({local!r})), {stamp!r})
"""


@pytest.mark.parametrize(
    ("hook", "at", "file_count"),
    [
        ("copy_file", 1, 30),  # nothing copied yet
        ("copy_file", 200, 300),  # in the middle of copying, last file half written
        ("_rename", 1, 30),  # copies complete, nothing swapped
        ("_rename", 2, 30),  # old folder moved away, new one not in place
        ("_rename", 3, 30),  # first folder done, second one not started
        ("_rename", 4, 30),  # second folder in between
    ],
)
def test_killed_restore_recovers_on_second_run(roots, monkeypatch, capsys, hook, at) -> None:
    before = digest_tree(roots)
    stamp = do_backup(roots)
    change_live(roots)
    session = digest_tree(roots)
    code = KILLED_RUN.format(
        root=str(ROOT),
        scripts=str(ROOT / "scripts"),
        hook=hook,
        at=at,
        roaming=str(roots.roaming),
        local=str(roots.local),
        stamp=stamp,
    )
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout is not None
        ready = next(line for line in child.stdout if line.startswith("READY"))
        # The python.exe of a venv is only a starter: kill the process that does the work.
        worker = psutil.Process(int(ready.split()[1]))
        worker.kill()
        with contextlib.suppress(psutil.NoSuchProcess):
            worker.wait(timeout=30)
    finally:
        child.kill()
        child.communicate(timeout=30)

    # Old state (live or set aside) and the backup are both complete at this point.
    old = roots.pioneer / "rekordbox"
    aside = [n for n in os.listdir(roots.pioneer) if n.startswith("rekordbox" + rb.REPLACED)]
    old = roots.pioneer / aside[0] if aside else old
    assert (old / "master.db").read_bytes() == b"changed by the session"
    want = {k for k, v in session.items() if k.startswith("rekordbox/") and v != "dir"}
    assert len(rb.scan_tree(old).files) == len(want)
    rb.load_verified(roots, stamp)

    # Everything else waits until the restore is finished.
    assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    assert f"restore {stamp}" in capsys.readouterr().out
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    # The folders the killed run set aside are named too, all under one time.
    out, kept = capsys.readouterr().out, set_aside(roots)
    assert len(kept) == 2 and all(name in out for name in kept)
    assert len({name.split(rb.REPLACED)[1] for name in kept}) == 1
    assert digest_tree(roots) == before
    assert rb.interrupted_restores(roots) == []
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK


class Killed(BaseException):
    """Ends the run like a kill: no handler of the script catches it."""


def die_at(monkeypatch: pytest.MonkeyPatch, hook: str, at: int) -> None:
    real, calls = getattr(rb, hook), []

    def dying(*args, **kwargs):
        calls.append(1)
        if len(calls) == at:
            raise Killed
        return real(*args, **kwargs)

    monkeypatch.setattr(rb, hook, dying)


@pytest.mark.parametrize(
    ("agent_is_new", "at", "swapped"),
    [
        (False, 3, "rekordbox"),
        (True, 2, "rekordboxAgent"),  # a folder that restore only removes
        (True, 4, "rekordbox, rekordboxAgent"),
    ],
)
def test_half_done_restore_of_an_old_stamp_is_named(
    roots, monkeypatch, capsys, agent_is_new, at, swapped
) -> None:
    agent = roots.pioneer / "rekordboxAgent"
    if agent_is_new:
        os.rename(agent, roots.pioneer.parent / "gone")
    before = digest_tree(roots)
    old = do_backup(roots)
    change_live(roots, in_session=False)
    if agent_is_new:
        put(agent, "new.json", b"{}")
    with monkeypatch.context() as m:
        answers(m, "j")
        die_at(m, "_rename", at)
        with pytest.raises(Killed):
            run(m, roots, "restore", old)
    half = digest_tree(roots)
    capsys.readouterr()

    for command in ("backup", "verify"):
        assert run(monkeypatch, roots, command, *[old][: command == "verify"]) == rb.EXIT_REFUSED
        assert f"restore {old} zu Ende" in capsys.readouterr().out

    answers(monkeypatch, "n")
    assert run(monkeypatch, roots, "restore", old) == rb.EXIT_REFUSED
    out = capsys.readouterr().out
    assert "nichts zurückgespielt" not in out
    assert out.count("halb fertig") == 2 and out.count(f"schon getauscht: {swapped}") == 2
    assert digest_tree(roots) == half

    answers(monkeypatch, "j")
    assert run(monkeypatch, roots, "restore", old) == rb.EXIT_OK
    assert digest_tree(roots) == before
    out = capsys.readouterr().out
    assert all(name in out for name in set_aside(roots))
    assert rb.half_done_restore(roots, old) is None


@pytest.mark.parametrize("command", ["restore", "verify"])
def test_restore_killed_after_the_last_swap(roots, monkeypatch, capsys, command) -> None:
    """Swapped, but killed before the check: nothing is half done once a run has checked it."""
    old = do_backup(roots)
    before = digest_tree(roots)
    change_live(roots, in_session=False)
    with monkeypatch.context() as m:
        answers(m, "j")
        die_at(m, "compare_live", 1)
        with pytest.raises(Killed):
            run(m, roots, "restore", old)
    assert digest_tree(roots) == before
    capsys.readouterr()
    assert run(monkeypatch, roots, command, old) == rb.EXIT_OK
    out = capsys.readouterr().out
    if command == "restore":
        assert "Es war schon alles gleich" not in out
        assert all(name in out for name in set_aside(roots))

    # New work, wrong stamp: the finished restore must not be taken for a half done one.
    change_live(roots, in_session=False)
    answers(monkeypatch, "n")
    assert run(monkeypatch, roots, "restore", old) == rb.EXIT_REFUSED
    out = capsys.readouterr().out
    assert "nichts zurückgespielt" in out and "halb fertig" not in out


def half_done_wrong_stamp(roots, monkeypatch) -> tuple[str, str]:
    """Restore of the wrong stamp, killed after `rekordbox` was swapped. Returns wrong, right."""
    stamps = iter(["20200101-000000", "20200102-000000"])
    with monkeypatch.context() as m:
        m.setattr(rb, "_now", lambda: next(stamps))
        wrong = do_backup(roots)
        put(roots.pioneer / "rekordbox", "master.db", b"work between the two backups")
        put(roots.pioneer / "rekordbox6", "neu.settings", b"<y/>")
        right = do_backup(roots)
    change_live(roots, in_session=False)
    with monkeypatch.context() as m:
        m.setattr(rb, "_now", lambda: "20200103-000000")
        answers(m, "j")
        die_at(m, "_rename", 3)
        with pytest.raises(Killed):
            run(m, roots, "restore", wrong)
    return wrong, right


@pytest.mark.parametrize("ends_with", ["restore", "verify"])
def test_right_stamp_ends_a_half_done_restore_of_the_wrong_one(
    roots, monkeypatch, capsys, ends_with
) -> None:
    wrong, right = half_done_wrong_stamp(roots, monkeypatch)
    half = digest_tree(roots)
    first_aside = set_aside(roots)
    capsys.readouterr()

    # Both stamps name the half done run and give the same one way out: the right stamp.
    for stamp in (wrong, right):
        answers(monkeypatch, "n")
        assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
        out = capsys.readouterr().out
        assert out.count(f"Zurückspielen auf {wrong} ist halb fertig") == 2
        assert "starte restore mit dem richtigen Zeitstempel" in out
        assert f"starte restore {wrong}" not in out and "nichts zurückgespielt" not in out
        assert digest_tree(roots) == half
    assert run(monkeypatch, roots, "verify", right) == rb.EXIT_REFUSED
    assert "restore mit dem richtigen" in capsys.readouterr().out

    monkeypatch.setattr(rb, "_now", lambda: "20200104-000000")
    answers(monkeypatch, "j")
    if ends_with == "verify":  # killed before its own check: verify is the one that finds it equal
        with monkeypatch.context() as m:
            die_at(m, "compare_live", 1)
            with pytest.raises(Killed):
                run(m, roots, "restore", right)
        assert set(rb.half_done_restores(roots)) == {wrong, right}
    assert run(monkeypatch, roots, ends_with, right) == rb.EXIT_OK
    out = capsys.readouterr().out
    if ends_with == "restore":  # the work from before both runs lies in the first one's folder
        assert first_aside and all(name in out for name in set_aside(roots))
    assert set(first_aside) <= set(set_aside(roots))
    assert_nothing_half_done(roots, monkeypatch, capsys, wrong)


def assert_nothing_half_done(roots, monkeypatch, capsys, stamp: str) -> None:
    """The next restore of this stamp is a new one: own question, own time, no `-2` name.

    It gets a time of its own: two restores within one second rightly end in a `-2` name.
    """
    assert rb.half_done_restores(roots) == {}
    monkeypatch.setattr(rb, "_now", lambda: "20990102-000000")
    before = set(set_aside(roots))
    answers(monkeypatch, "n")
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
    out = capsys.readouterr().out
    assert "halb fertig" not in out and "nichts zurückgespielt" in out
    answers(monkeypatch, "j")
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    new = set(set_aside(roots)) - before
    assert new and not {n.split(rb.REPLACED)[1] for n in new} & {
        n.split(rb.REPLACED)[1][:15] for n in before
    }
    assert not any(n.endswith("-2") for n in new)


def test_new_backup_ends_a_restore_killed_after_the_last_swap(roots, monkeypatch, capsys) -> None:
    old = do_backup(roots)
    change_live(roots, in_session=False)
    with monkeypatch.context() as m:
        m.setattr(rb, "_now", lambda: "20200103-000000")
        answers(m, "j")
        die_at(m, "compare_live", 1)
        with pytest.raises(Killed):
            run(m, roots, "restore", old)
    change_live(roots, in_session=False)
    with monkeypatch.context() as m:
        # A backup that fails proves nothing about the live folders.
        m.setattr(rb, "compare_folder", lambda *_a, **_k: ["different"])
        assert run(m, roots, "backup") == rb.EXIT_REFUSED
    assert set(rb.half_done_restores(roots)) == {old}
    with monkeypatch.context() as m:
        m.setattr(rb, "_now", lambda: "20990101-000000")
        do_backup(roots)
    capsys.readouterr()
    assert_nothing_half_done(roots, monkeypatch, capsys, old)


def test_guide_and_script_name_one_way_out_of_a_half_done_restore() -> None:
    guide = " ".join((ROOT / "docs" / "rekordbox-sandbox.md").read_text("utf-8").split())
    assert "mit demselben Stempel" not in guide and "`j` führt es zu Ende" not in guide
    assert "Stimmt er nicht, dann `n` und `restore` mit dem richtigen, dort `j`" in guide
    assert "`restore` mit dem richtigen Stempel, `j`" in guide
    assert "vom abgebrochenen Zurückspielen davor" in guide


def test_right_stamp_without_a_watch_is_no_dead_end(roots, monkeypatch, capsys) -> None:
    """Script and guide both say that `j` is the answer when the stamp is right."""
    before = digest_tree(roots)
    stamp = do_backup(roots)
    change_live(roots, in_session=False)
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_DIFFERENCE
    answers(monkeypatch, "n")
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
    advice = "Stimmt er und willst du die Teständerungen loswerden"
    out = capsys.readouterr().out
    assert advice in out and "antworte mit j" in out
    guide = (ROOT / "docs" / "rekordbox-sandbox.md").read_text("utf-8")
    assert f"{advice}: `j`" in guide
    answers(monkeypatch, "j")
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert digest_tree(roots) == before


def test_other_stamp_after_interrupted_restore_leaves_no_dead_end(roots, monkeypatch) -> None:
    first = do_backup(roots)
    leftover = roots.pioneer / f"rekordbox{rb.NEW}20200101-000000"
    leftover.mkdir()
    assert run(monkeypatch, roots, "restore", first) == rb.EXIT_OK
    assert not leftover.exists()
    assert any(rb.UNUSED in n for n in os.listdir(roots.pioneer))
    monkeypatch.setattr(rb, "_now", lambda: "20990101-000000")
    do_backup(roots)


@pytest.mark.parametrize("fail_at", [1, 2, 3, 4])
def test_failed_swap_is_undone(roots, monkeypatch, capsys, fail_at) -> None:
    stamp = do_backup(roots)
    before = digest_tree(roots)
    change_live(roots)
    live = digest_tree(roots)
    real, calls = rb._rename, []

    def failing(src: str, dst: str) -> None:
        calls.append(src)
        if len(calls) == fail_at:
            raise PermissionError(13, "in use")
        real(src, dst)

    monkeypatch.setattr(rb, "_rename", failing)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
    assert "wird noch von einem Programm benutzt" in capsys.readouterr().out
    assert digest_tree(roots) == live
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert digest_tree(roots) == before


@pytest.mark.skipif(not WINDOWS, reason="only Windows refuses to move a folder in use")
@pytest.mark.parametrize("file_count", [300])
def test_file_held_open_by_another_process(roots, monkeypatch, capsys) -> None:
    stamp = do_backup(roots)
    before = digest_tree(roots)
    change_live(roots)
    live = digest_tree(roots)
    held = roots.pioneer / "rekordbox6" / "neu.settings"
    code = f"f = open({str(held)!r}, 'rb'); print('READY', flush=True); input()"
    child = subprocess.Popen(
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout is not None and child.stdout.readline().strip() == "READY"
        assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
        assert "wird noch von einem Programm benutzt" in capsys.readouterr().out
        assert digest_tree(roots) == live
    finally:
        child.communicate("\n", timeout=30)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert digest_tree(roots) == before


@pytest.mark.skipif(not WINDOWS, reason="exclusive file handles exist on Windows only")
def test_backup_refuses_exclusively_locked_file(roots, monkeypatch, capsys) -> None:
    import _winapi

    path = str(roots.pioneer / "rekordbox" / "master.db")
    handle = _winapi.CreateFile(path, _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    finally:
        _winapi.CloseHandle(handle)
    assert "rekordbox/master.db ist von einem anderen Programm gesperrt" in capsys.readouterr().out
    assert not [p for p in roots.store.glob("real-*") if not p.name.endswith(".partial")]


# --- T58 -------------------------------------------------------------------------------


def test_refuses_online_running_real_path_and_flags_outside_changes(
    roots, world, monkeypatch, capsys
) -> None:
    stamp = do_backup(roots)
    commands = [("offline-check",), ("backup",), ("probe", stamp), ("restore", stamp)]
    for attribute, value in (("up", ["Ethernet"]), ("rekordbox", ["rekordboxAgent.exe"])):
        setattr(world, attribute, value)
        for command in commands:
            assert run(monkeypatch, roots, *command) == rb.EXIT_REFUSED, command
            assert value[0] in capsys.readouterr().out
        setattr(world, attribute, [])
    world.app = ["RB_Backend.exe"]
    assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    world.app = []

    # The real folder as sandbox or marker target.
    for target in (
        roots.pioneer / "rekordbox" / "master.db",
        roots.local_pioneer,
        roots.env / ".." / ".." / ".." / ".." / "Roaming" / "Pioneer",
        roots.backup(stamp) / "rekordbox",
    ):
        with pytest.raises(rb.Refusal):
            rb.ensure_sandbox_path(roots, target)
    with pytest.raises(rb.Refusal):
        rb.write_marker(roots, roots.pioneer / "rekordbox" / "master.db", "x")

    # An adapter that comes up in the middle makes the session invalid, also later on.
    with rb.NetworkWatch(roots, stamp) as watch:
        world.up = ["WLAN"]
        end = time.monotonic() + 10
        while not watch.seen and time.monotonic() < end:
            time.sleep(0.01)
        world.up = []
    assert watch.seen == {"WLAN"}
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_DIFFERENCE
    assert "WLAN" in capsys.readouterr().out

    # A change outside the backed-up folders is reported by verify and restore.
    roots.session(stamp).unlink()
    put(roots.local_pioneer, "cache/new.bin", b"1")
    put(roots.pioneer, "other/keep.txt", b"changed")
    for command in ("verify", "restore"):
        assert run(monkeypatch, roots, command, stamp) == rb.EXIT_DIFFERENCE
        out = capsys.readouterr().out
        assert "Local/cache/new.bin" in out and "Roaming/other/keep.txt" in out


def test_offline_check_and_watch(roots, world, monkeypatch, capsys) -> None:
    assert run(monkeypatch, roots, "offline-check") == rb.EXIT_OK
    assert not roots.store.exists()
    stamp = do_backup(roots)
    answers(monkeypatch, "")
    assert run(monkeypatch, roots, "offline-check", "--watch", stamp) == rb.EXIT_OK

    def go_online(_prompt: str = "") -> str:
        world.up = ["WLAN"]
        return ""

    monkeypatch.setattr("builtins.input", go_online)
    assert run(monkeypatch, roots, "offline-check", "--watch", stamp) == rb.EXIT_DIFFERENCE


def test_watch_ends_with_the_session(roots, world, monkeypatch, capsys) -> None:
    """Going online after "Gleich" is allowed, even with the watch window still open."""
    stamp = do_backup(roots)
    asked = []

    def finish_and_work_on(_prompt: str = "") -> str:
        assert not asked, "a closed session must not wait for Rekordbox to close"
        asked.append(1)
        assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK
        world.up, world.rekordbox = ["WLAN"], ["rekordbox.exe"]
        time.sleep(0.3)
        return ""

    monkeypatch.setattr("builtins.input", finish_and_work_on)
    assert run(monkeypatch, roots, "offline-check", "--watch", stamp) == rb.EXIT_OK
    out = capsys.readouterr().out
    assert "ACHTUNG" not in out and "Sitzung ist beendet" in out
    assert "online" not in rb.read_session(roots, stamp)
    world.up, world.rekordbox = [], []
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK


def test_a_watch_that_cannot_read_the_network_is_not_a_pass(roots, monkeypatch) -> None:
    stamp = do_backup(roots)
    replies: list[object] = [[], OSError(5, "no answer")]

    def flaky() -> list[str]:
        reply = replies.pop(0) if replies else []
        if isinstance(reply, OSError):
            raise reply
        return []

    monkeypatch.setattr(rb, "adapters_up", flaky)
    with rb.NetworkWatch(roots, stamp) as watch:
        end = time.monotonic() + 10
        while not watch.seen and time.monotonic() < end:
            time.sleep(0.01)
    assert rb.read_session(roots, stamp)["online"] == ["Netzwerk nicht lesbar"]


def test_adapters_up_ignores_loopback(monkeypatch) -> None:
    monkeypatch.undo()
    up = {"lo": True, "Ethernet": True, "WLAN": False}
    addresses = {"lo": "127.0.0.1", "Ethernet": "192.0.2.1", "WLAN": "192.0.2.2"}
    monkeypatch.setattr(
        psutil,
        "net_if_stats",
        lambda: {n: psutil._common.snicstats(v, 2, 0, 0, "") for n, v in up.items()},
    )
    monkeypatch.setattr(
        psutil,
        "net_if_addrs",
        lambda: {
            n: [psutil._common.snicaddr(2, a, None, None, None)] for n, a in addresses.items()
        },
    )
    assert rb.adapters_up() == ["Ethernet"]


# --- command line ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "stamp",
    [
        "",
        "..",
        "20260101",
        "20260101-000000/..",
        "C:\\x",
        "20260101-00000\u0661",
        "20260101-000000\n",
    ],
)
def test_only_a_strict_stamp_is_accepted(roots, monkeypatch, stamp) -> None:
    for command in ("probe", "restore", "verify"):
        with pytest.raises(SystemExit) as stop:
            run(monkeypatch, roots, command, stamp)
        assert stop.value.code == rb.EXIT_REFUSED


def test_unknown_stamp_and_other_systems(roots, monkeypatch, capsys) -> None:
    assert run(monkeypatch, roots, "restore", "20260101-000000") == rb.EXIT_REFUSED
    monkeypatch.setattr(rb, "is_windows", lambda: False)
    assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    assert "nur unter Windows" in capsys.readouterr().out


def test_deletes_only_inside_the_sandbox_copy() -> None:
    """No code path removes a backup or a replaced folder (T57)."""
    tree = ast.parse(Path(rb.__file__).read_text("utf-8"))
    banned = {"unlink", "rmdir", "remove", "rmtree", "removedirs", "move"}
    owners = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute) and node.attr in banned
    }
    assert owners == {"_remove_from_env"}


def test_no_space_changes_nothing(roots, monkeypatch, capsys) -> None:
    stamp = do_backup(roots)
    change_live(roots)
    live = digest_tree(roots)
    monkeypatch.setattr(rb, "SPACE_RESERVE", 1 << 60)
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_REFUSED
    assert "fehlen" in capsys.readouterr().out
    assert digest_tree(roots) == live
    assert rb.interrupted_restores(roots) == []


def test_second_window_is_refused(roots, monkeypatch, capsys) -> None:
    with rb.locked(roots):
        assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    assert "anderen Fenster" in capsys.readouterr().out


def test_file_names_the_output_cannot_show(roots, monkeypatch) -> None:
    """`verify STEMPEL > datei.txt` writes cp1252, which has no note sign."""
    stamp = do_backup(roots)
    put(roots.pioneer / "rekordbox", "share/♫ ünï.dat", b"new")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", newline=""))
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_DIFFERENCE
    sys.stdout.flush()
    out = raw.getvalue().decode("cp1252")
    assert "\\u266b ünï.dat" in out and "NICHT gleich" in out


def test_every_command_of_the_guide_is_a_full_line_that_exists() -> None:
    guide = (ROOT / "docs" / "rekordbox-sandbox.md").read_text("utf-8")
    start = ".\\.venv\\Scripts\\python.exe scripts\\rb_sandbox.py "
    lines = [line.strip().removeprefix(start) for line in guide.splitlines() if start in line]
    used = set()
    for line in lines:
        args = rb.build_parser().parse_args(line.replace("$stempel", "20260101-000000").split())
        used.add(args.command)
    assert used == {"offline-check", "backup", "probe", "restore", "verify"}
    assert "`rb_sandbox " not in guide  # a short form that no window knows


# --- links and library location --------------------------------------------------------


def make_link(link: Path, target: Path) -> None:
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_links_are_reported_and_not_followed(roots, monkeypatch, capsys, tmp_path) -> None:
    target = tmp_path / "elsewhere"
    put(target, "big.dat", b"not ours")
    link = roots.pioneer / "rekordbox" / "share" / "link"
    make_link(link, target)
    code, stamp = rb.backup(roots)
    assert code == rb.EXIT_DIFFERENCE
    assert "rekordbox/share/link" in capsys.readouterr().out
    assert not (roots.backup(stamp) / "rekordbox" / "share" / "link").exists()
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK

    change_live(roots)
    capsys.readouterr()
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_DIFFERENCE
    assert "neu anlegen" in capsys.readouterr().out
    assert (target / "big.dat").read_bytes() == b"not ours"


def test_linked_rekordbox_folder_is_refused(roots, monkeypatch, tmp_path) -> None:
    os.rename(roots.pioneer / "rekordbox", tmp_path / "moved")
    make_link(roots.pioneer / "rekordbox", tmp_path / "moved")
    assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED


def test_library_at_another_place_is_refused(roots, monkeypatch, capsys, tmp_path) -> None:
    put(roots.pioneer / "rekordbox6", "rekordbox3.settings", settings_xml(tmp_path / "D"))
    assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    assert "an einem anderen Ort" in capsys.readouterr().out


def test_backup_after_unfinished_session_asks(roots, monkeypatch) -> None:
    stamp = do_backup(roots)
    rb.mark_session(roots, stamp, open=True)
    monkeypatch.setattr(rb, "_now", lambda: "20990101-000000")
    answers(monkeypatch, "n")
    assert run(monkeypatch, roots, "backup") == rb.EXIT_REFUSED
    answers(monkeypatch, "j")
    assert run(monkeypatch, roots, "backup") == rb.EXIT_OK
    assert rb.unfinished_sessions(roots) == []


# --- probe -----------------------------------------------------------------------------


@pytest.fixture
def fake_rekordbox(roots, world, monkeypatch):
    """`opens` = the folder our stand-in for Rekordbox writes to."""
    calls: dict[str, object] = {"opens": roots.env_roaming / "Pioneer" / "rekordbox"}

    def marker(_roots, db: Path, name: str) -> None:
        calls["marker"] = name
        with db.open("ab") as f:
            f.write(b"marker")

    def start(_roots) -> None:
        world.rekordbox = ["rekordbox.exe"]
        if calls["opens"]:
            put(Path(str(calls["opens"])), "master.db-wal", b"new playlist")

    replies = {"seen": "j"}

    def reply(_prompt: str = "") -> str:
        world.rekordbox = []
        return replies["seen"]

    monkeypatch.setattr(rb, "write_marker", marker)
    monkeypatch.setattr(rb, "start_rekordbox", start)
    monkeypatch.setattr("builtins.input", reply)
    calls["replies"] = replies
    return calls


def assert_app_uses_the_copy(roots: rb.Roots, out: str) -> None:
    """The lines printed after a passed probe send the app, too, to the copy."""
    env = dict(re.findall(r"\$env:(\w+) = '([^']+)'", out))
    code = (
        "from app.config import REKORDBOX_ROOT; from app.data_dir import app_data_dir;"
        "print(REKORDBOX_ROOT); print(app_data_dir())"
    )
    child = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8", **env},
        cwd=roots.local,  # app.config creates its work folders in the current one
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    library, data = (Path(line) for line in child.stdout.splitlines()[-2:])
    assert library == roots.env_roaming / "Pioneer" / "rekordbox"
    # src-tauri/src/main.rs looks for the session token below LOCALAPPDATA.
    assert data == Path(env["LOCALAPPDATA"]) / "MusicLibraryManager"


def test_probe_pass(roots, monkeypatch, capsys, fake_rekordbox) -> None:
    before = digest_tree(roots)
    stamp = do_backup(roots)
    for _ in range(2):  # the second time the copy is refreshed, leftovers go
        put(roots.env_roaming / "Pioneer" / "rekordbox", "share/alt/alt.dat", b"old session")
        assert run(monkeypatch, roots, "probe", stamp) == rb.EXIT_OK
        assert not (roots.env_roaming / "Pioneer/rekordbox/share/alt").exists()
    assert fake_rekordbox["marker"] == f"LMS SANDBOX {stamp}"
    out = capsys.readouterr().out
    assert "npm.cmd 'run tauri dev'" in out and "rekordbox.exe" in out
    assert_app_uses_the_copy(roots, out)
    assert rb.read_session(roots, stamp)["probe"] == "pass"
    assert digest_tree(roots) == before
    assert run(monkeypatch, roots, "verify", stamp) == rb.EXIT_OK

    # The copied settings point at the copy, not at the real library.
    copy = roots.env_roaming / "Pioneer"
    assert [Path(d) for d in rb.configured_db_dirs(copy)] == [copy / "rekordbox"] * 2


def test_probe_fail_when_the_real_library_opens(roots, monkeypatch, capsys, fake_rekordbox) -> None:
    before = digest_tree(roots)
    stamp = do_backup(roots)
    fake_rekordbox["opens"] = roots.pioneer / "rekordbox"
    fake_rekordbox["replies"]["seen"] = "n"
    assert run(monkeypatch, roots, "probe", stamp) == rb.EXIT_DIFFERENCE
    assert f"restore {stamp}" in capsys.readouterr().out
    # A new try must not lead to a fresh backup of the changed library.
    assert run(monkeypatch, roots, "probe", stamp) == rb.EXIT_REFUSED
    assert f"restore {stamp}" in capsys.readouterr().out
    assert run(monkeypatch, roots, "restore", stamp) == rb.EXIT_OK
    assert digest_tree(roots) == before


def test_probe_needs_a_change_in_the_copy(roots, monkeypatch, fake_rekordbox) -> None:
    stamp = do_backup(roots)
    fake_rekordbox["opens"] = None
    assert run(monkeypatch, roots, "probe", stamp) == rb.EXIT_DIFFERENCE


def test_probe_refuses_old_backup_and_foreign_settings(roots, monkeypatch, capsys) -> None:
    stamp = do_backup(roots)
    monkeypatch.setattr(rb, "require_db_in", lambda *_: (_ for _ in ()).throw(rb.Refusal("x")))
    monkeypatch.setattr(rb, "start_rekordbox", lambda _r: pytest.fail("must not start"))
    assert run(monkeypatch, roots, "probe", stamp) == rb.EXIT_REFUSED
    change_live(roots, in_session=False)
    assert run(monkeypatch, roots, "probe", stamp) == rb.EXIT_REFUSED
    assert "neues backup" in capsys.readouterr().out


def test_newest_rekordbox_starts_with_the_copy_as_appdata(roots, monkeypatch) -> None:
    started = {}
    monkeypatch.setattr(rb.subprocess, "Popen", lambda cmd, **kw: started.update(cmd=cmd, **kw))
    rb.start_rekordbox(roots)
    assert Path(started["cmd"][0]).parent.name == "rekordbox 7.10.0"
    assert started["env"]["APPDATA"] == str(roots.env_roaming)
    assert started["env"]["LOCALAPPDATA"] == str(roots.env_local)


@pytest.fixture(autouse=True)
def writable_again(tmp_path: Path):
    """Read-only files would keep pytest from cleaning up on Windows."""
    yield
    for folder, _dirs, files in os.walk(rb._x(tmp_path)):
        for name in files:
            with contextlib.suppress(OSError):
                os.chmod(os.path.join(folder, name), stat.S_IWRITE | stat.S_IREAD)
