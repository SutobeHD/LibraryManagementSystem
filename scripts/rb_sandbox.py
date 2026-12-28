#!/usr/bin/env python3
"""
rb_sandbox.py - lets the owner check app changes in the real Rekordbox without risk.

Order of a session (guide in German: docs/rekordbox-sandbox.md):

    offline-check          PC offline, Rekordbox and the app closed? Changes nothing.
    backup                 full, verified copy of the Rekordbox folders; prints the stamp.
    probe <stamp>          builds a sandbox copy with a marker playlist, starts Rekordbox on
                           it and finds out whether Rekordbox really opened the copy.
    offline-check --watch <stamp>   keeps an eye on the network during the session.
    restore <stamp>        puts the Rekordbox folders back exactly as in the backup.
    verify <stamp>         compares the real folders with the backup. Changes nothing.

Exit codes: 0 = all right, 1 = a difference was found, 2 = refused / not done.

Safety rules this file keeps (Step 8.0 and TM14 of the plan
docs/research/implement/*_smart-playlists-rekordbox-format.md):

* No path argument, only the stamp. All locations come from one `Roots` object; tests
  hand in temp folders.
* Nothing outside `rb-sandbox/env/` is ever deleted: no backup, no replaced folder. The
  only delete calls are in `_remove_from_env`.
* `restore` builds a complete new folder next to the live one, verifies it, then swaps by
  two renames. Killed at any point, both the old and the new folder are still on disk
  and a second run finishes the job.
* Links and junctions are reported, never followed.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from validate_real_world import file_fingerprint, rekordbox_running  # noqa: E402

logger = logging.getLogger("rb_sandbox")

EXIT_OK, EXIT_DIFFERENCE, EXIT_REFUSED = 0, 1, 2

# Everything Rekordbox 6 / 7 keeps for the library: db + share/, settings, agent storage.
FOLDERS = ("rekordbox", "rekordbox6", "rekordboxAgent")
STAMP_RE = re.compile(r"[0-9]{8}-[0-9]{6}")
NEW, REPLACED, UNUSED = ".lms-new-", ".lms-replaced-", ".lms-unused-"
OWN_FOLDER_RE = re.compile(
    rf"({'|'.join(FOLDERS)})\.lms-(new|replaced|unused)-([0-9]{{8}}-[0-9]{{6}})(-[0-9]+)?"
)
MANIFEST, MANIFEST_SUM = "manifest.json", "manifest.sha256"
MANIFEST_VERSION = 1

BLOCK = 1 << 20
SPACE_RESERVE = 1 << 30
WATCH_SECONDS = 10.0
POLL_SECONDS = 2.0
START_WAIT_SECONDS = 120.0
# A virus scanner may hold a fresh file for a moment: retry before giving up.
RENAME_TRIES = 10
RENAME_PAUSE_SECONDS = 0.5
# A session takes an hour or two: an older one was forgotten, not interrupted.
SESSION_MAX_AGE = timedelta(days=1)
CONFIG_SUFFIXES = {".settings", ".json", ".xml"}
CONFIG_MAX_BYTES = 5 << 20
# Windows file attributes: hidden + system are the ones shutil.copystat leaves out.
HIDDEN_SYSTEM = 0x2 | 0x4
SETTABLE_ATTRIBUTES = 0x1 | HIDDEN_SYSTEM | 0x20 | 0x100 | 0x1000 | 0x2000

REKORDBOX_HELPERS = ("edb_streamd", "rbhttpserver")
APP_PROGRAMS = ("music library manager", "library-management-system", "rb_backend")


class Refusal(Exception):
    """The script stops here. The text tells the user in one sentence what to do."""


# --- locations -------------------------------------------------------------------------


@dataclass(frozen=True)
class Roots:
    """Every location the script touches. Tests replace it by temp folders."""

    roaming: Path  # %APPDATA%
    local: Path  # %LOCALAPPDATA%
    programs: tuple[Path, ...] = ()  # where Rekordbox is installed

    @property
    def pioneer(self) -> Path:
        return self.roaming / "Pioneer"

    @property
    def local_pioneer(self) -> Path:
        return self.local / "Pioneer"

    @property
    def store(self) -> Path:
        return self.local / "MusicLibraryManager" / "rb-sandbox"

    @property
    def env(self) -> Path:
        return self.store / "env"

    @property
    def env_roaming(self) -> Path:
        return self.env / "Roaming"

    @property
    def env_local(self) -> Path:
        return self.env / "Local"

    def backup(self, stamp: str) -> Path:
        return self.store / f"real-{stamp}"

    def session(self, stamp: str) -> Path:
        return self.store / f"session-{stamp}.json"


def is_windows() -> bool:
    return os.name == "nt"


def _known_folder(folder_id: str) -> Path:
    """Ask Windows itself, so an overridden APPDATA cannot send us to a copy."""
    import ctypes
    import uuid

    guid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(folder_id).bytes_le)
    out = ctypes.c_wchar_p()
    shell32, ole32 = ctypes.windll.shell32, ctypes.windll.ole32  # type: ignore[attr-defined]
    code = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out))
    try:
        if code != 0 or not out.value:
            raise Refusal(
                "Windows nennt den AppData-Ordner nicht: PC neu starten und erneut versuchen."
            )
        return Path(out.value)
    finally:
        ole32.CoTaskMemFree(out)


def _in_app_container() -> bool:
    """Packaged programs (Microsoft Store Python) get a private copy of AppData."""
    import ctypes

    length = ctypes.c_uint32(0)
    code = ctypes.windll.kernel32.GetCurrentPackageFullName(  # type: ignore[attr-defined]
        ctypes.byref(length), None
    )
    return code != 15700  # APPMODEL_ERROR_NO_PACKAGE


def real_roots() -> Roots:
    """The real folders of this Windows user. Only `main` calls this."""
    if _in_app_container():
        raise Refusal(
            "Dieses Python aus dem Microsoft Store sieht nur eine Kopie von AppData: "
            "starte das Skript mit der Python-Datei aus dem Ordner .venv des Projekts."
        )
    roaming = _known_folder("3EB685DB-65F9-4CF6-A03A-E3EF65729F3D")
    local = _known_folder("F1B32785-6FBA-4FCF-9D55-7B8E7F157091")
    for name, real in (("APPDATA", roaming), ("LOCALAPPDATA", local)):
        if _norm(os.environ.get(name) or real) != _norm(real):
            raise Refusal(
                f"{name} ist in diesem Fenster umgebogen: öffne ein neues PowerShell-Fenster "
                "und starte das Skript dort."
            )
    programs = [
        Path(base) / sub
        for base in (os.environ.get("PROGRAMW6432"), os.environ.get("PROGRAMFILES"))
        if base
        for sub in ("rekordbox", "Pioneer")
    ]
    return Roots(roaming, local, tuple(dict.fromkeys(programs)))


def _x(path: Path | str) -> str:
    """Absolute path as text; on Windows with the prefix that lifts the 260-character limit."""
    text = os.path.abspath(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    return "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text


def _at(base: str, rel: str) -> str:
    """`base` + a relative path from a scan. No normalising: names may end with a dot."""
    return base + os.sep + rel.replace("/", os.sep) if rel else base


def _norm(path: Path | str) -> str:
    text = os.path.realpath(path)
    if text.startswith("\\\\?\\") and not text.startswith("\\\\?\\UNC\\"):
        text = text[4:]
    return os.path.normcase(text)


def _is_within(path: Path | str, parent: Path | str) -> bool:
    return Path(_norm(path)).is_relative_to(_norm(parent))


def _is_link(path: str) -> bool:
    """Symlink or junction (any reparse point), without following it."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def ensure_sandbox_path(roots: Roots, path: Path) -> None:
    """Refuse every write target that is not inside the sandbox copy."""
    real = (roots.pioneer, roots.local_pioneer)
    if any(_is_within(path, r) for r in real) or not _is_within(path, roots.env):
        raise Refusal(
            "Das Ziel ist der echte Rekordbox-Ordner und nicht die Kopie: nichts starten und "
            "diese Meldung an Claude weitergeben."
        )


# --- offline + closed ------------------------------------------------------------------


def adapters_up() -> list[str]:
    """Names of all network adapters that are up, loopback left out."""
    import psutil

    addresses = psutil.net_if_addrs()

    def loopback(name: str) -> bool:
        return any(a.address in ("127.0.0.1", "::1") for a in addresses.get(name, []))

    return sorted(n for n, s in psutil.net_if_stats().items() if s.isup and not loopback(n))


def rekordbox_programs() -> list[str]:
    """Rekordbox and its helper programs that run right now."""
    import psutil

    names = {(p.info.get("name") or "") for p in psutil.process_iter(["name"])}
    found = {n for n in names if n.lower().startswith(("rekordbox", *REKORDBOX_HELPERS))}
    if not found and rekordbox_running():
        found = {"rekordbox"}
    return sorted(found)


def app_programs() -> list[str]:
    """The installed app, its sidecar, or a development backend."""
    import psutil

    found = set()
    for proc in psutil.process_iter(["name", "cmdline"]):
        name = proc.info.get("name") or ""
        if name.lower().startswith(APP_PROGRAMS):
            found.add(name)
        elif any(a.startswith("app.main") for a in proc.info.get("cmdline") or []):
            found.add(f"{name} (app.main)")
    return sorted(found)


def require_offline_and_closed() -> None:
    up = adapters_up()
    logger.info("op=sandbox_offline_check adapters_up=%d", len(up))
    if up:
        raise Refusal(
            f"Der PC ist online ({', '.join(up)}): schalte diese Netzwerkadapter aus und "
            "starte den Befehl erneut."
        )
    running = rekordbox_programs() + app_programs()
    if running:
        raise Refusal(
            f"Es laufen noch Programme ({', '.join(running)}): beende sie und starte den "
            "Befehl erneut."
        )


class NetworkWatch(threading.Thread):
    """Checks the adapters every few seconds; one hit makes the session invalid.

    Stops by itself once verify, restore or a new backup has closed the session: going online
    is allowed from then on and must not spoil the finished session.
    """

    def __init__(self, roots: Roots, stamp: str) -> None:
        super().__init__(daemon=True)
        self._roots, self._stamp = roots, stamp
        self._done = threading.Event()
        self.seen: set[str] = set()
        self.ended = False

    def check(self) -> None:
        new = set(adapters_up()) - self.seen
        if read_session(self._roots, self._stamp).get("open") is False:
            self.ended = True
            self._done.set()
            return
        if not new:
            return
        self.seen |= new
        logger.warning("op=sandbox_offline_check adapters_up=%d session=invalid", len(self.seen))
        mark_session(self._roots, self._stamp, online=sorted(self.seen))
        print(
            f"\nACHTUNG: Netzwerk ist an ({', '.join(sorted(new))}). Die Sitzung ist ungültig: "
            f"Adapter ausschalten, Rekordbox schließen, dann restore {self._stamp}."
        )

    def run(self) -> None:
        while not self._done.wait(WATCH_SECONDS):
            try:
                self.check()
            except (OSError, Refusal) as e:
                # A watch that died silently would look like "offline the whole time".
                logger.error("op=sandbox_offline_check failed error=%s", type(e).__name__)
                self.seen.add("Netzwerk nicht lesbar")
        if self.ended:
            print("\nDie Sitzung ist beendet, ich achte nicht mehr auf das Netzwerk.")

    def __enter__(self) -> NetworkWatch:
        self.check()
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._done.set()
        self.join()
        if not self.ended:
            self.check()
        if self.seen:
            mark_session(self._roots, self._stamp, online=sorted(self.seen))


# --- trees, hashes, manifest -----------------------------------------------------------


@dataclass
class Tree:
    files: dict[str, os.stat_result] = field(default_factory=dict)
    dirs: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)

    @property
    def size(self) -> int:
        return sum(s.st_size for s in self.files.values())

    def state(self) -> tuple[Any, ...]:
        files = {rel: (s.st_size, s.st_mtime_ns) for rel, s in self.files.items()}
        return files, sorted(self.dirs), sorted(self.links)


def scan_tree(root: Path, skip: Callable[[str], bool] = lambda _rel: False) -> Tree:
    """All files, folders and links below `root`, relative with "/". Links are not entered."""
    base, tree, todo = _x(root), Tree(), [""]
    while todo:
        folder = todo.pop()
        for name in sorted(os.listdir(_at(base, folder))):
            rel = f"{folder}/{name}" if folder else name
            if skip(rel):
                continue
            path = _at(base, rel)
            if _is_link(path):
                tree.links.append(rel)
            elif stat.S_ISDIR((info := os.lstat(path)).st_mode):
                tree.dirs.append(rel)
                todo.append(rel)
            else:
                tree.files[rel] = info
    return tree


def _hash(path: str) -> tuple[int, str]:
    found = file_fingerprint(Path(path))
    if found is None:
        raise FileNotFoundError(path)
    return found


def _set_attributes(path: str, keep: int, add: int) -> None:
    """Windows file attributes := (current & keep) | add. Elsewhere there are none."""
    if os.name != "nt":
        return
    import ctypes

    have = os.lstat(path).st_file_attributes & SETTABLE_ATTRIBUTES
    if (want := have & keep | add) == have:
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    # 0x80 = "no attribute at all"; a plain 0 would leave them as they are.
    if not kernel32.SetFileAttributesW(ctypes.c_wchar_p(path), ctypes.c_uint32(want or 0x80)):
        raise ctypes.WinError(ctypes.get_last_error())


def copy_hidden(src: str, dst: str) -> None:
    """Give a file or folder the hidden + system flags of the original."""
    flags = getattr(os.lstat(src), "st_file_attributes", 0) & HIDDEN_SYSTEM
    _set_attributes(dst, ~HIDDEN_SYSTEM, flags)


def make_writable(path: str) -> None:
    """Windows refuses to overwrite read-only and also hidden files."""
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    _set_attributes(path, ~HIDDEN_SYSTEM, 0)


def copy_file(src: str, dst: str, hidden: bool = True) -> tuple[int, str]:
    """Copy one file to disk (flushed) with times and attributes. Returns size, sha256.

    `hidden=False`: hidden files become visible, so that rbox and Rekordbox can write them.
    """
    if os.path.lexists(dst):
        make_writable(dst)
    digest, size = hashlib.sha256(), 0
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while block := fin.read(BLOCK):
            digest.update(block)
            fout.write(block)
            size += len(block)
        fout.flush()
        os.fsync(fout.fileno())
    shutil.copystat(src, dst)
    if hidden:
        copy_hidden(src, dst)
    return size, digest.hexdigest()


@dataclass
class Folder:
    """One backed-up folder as the manifest knows it."""

    files: dict[str, tuple[int, str]]
    dirs: list[str]
    links: list[str]


@dataclass
class Manifest:
    stamp: str
    folders: dict[str, Folder | None]  # None = the folder did not exist
    outside: dict[str, list[int]]  # size + mtime of everything else in the Pioneer trees

    @property
    def file_count(self) -> int:
        return sum(len(f.files) for f in self.folders.values() if f)

    @property
    def links(self) -> list[str]:
        return [f"{n}/{rel}" for n, f in self.folders.items() if f for rel in f.links]

    def to_json(self) -> str:
        folders = {n: f and vars(f) for n, f in self.folders.items()}
        data = {"version": MANIFEST_VERSION, "stamp": self.stamp, "folders": folders}
        return json.dumps({**data, "outside": self.outside}, indent=1)

    @classmethod
    def from_json(cls, text: str) -> Manifest:
        """Raises ValueError / KeyError / TypeError when the text is not a safe manifest."""
        data = json.loads(text)
        if data["version"] != MANIFEST_VERSION or set(data["folders"]) != set(FOLDERS):
            raise ValueError("unknown manifest layout")
        folders: dict[str, Folder | None] = {}
        for name, raw in data["folders"].items():
            if raw is None:
                folders[name] = None
                continue
            files = {rel: (int(v[0]), str(v[1])) for rel, v in raw["files"].items()}
            folders[name] = Folder(files, list(raw["dirs"]), list(raw["links"]))
            for rel in (*files, *raw["dirs"]):
                if any(part in ("", ".", "..") or "\\" in part for part in rel.split("/")):
                    raise ValueError("unsafe path in manifest")
                if os.name == "nt" and ":" in rel:
                    raise ValueError("unsafe path in manifest")
        return cls(data["stamp"], folders, dict(data["outside"]))


def compare_folder(path: Path, want: Folder | None, exact: bool = True) -> list[str]:
    """Differences between a folder on disk and the manifest; empty = byte-identical.

    `exact=False`: links of the original may be missing, our copies leave them out.
    """
    base = _x(path)
    if want is None:
        return ["+ (Ordner)"] if os.path.lexists(base) else []
    if _is_link(base):
        return ["! (Ordner ist eine Verknüpfung)"]
    if not os.path.isdir(base):
        return ["- (Ordner fehlt)"]
    have = scan_tree(path)
    diff = [f"- {rel}" for rel in sorted(want.files.keys() - have.files.keys())]
    diff += [f"+ {rel}" for rel in sorted(have.files.keys() - want.files.keys())]
    diff += [f"- {rel}/" for rel in sorted(set(want.dirs) - set(have.dirs))]
    diff += [f"+ {rel}/" for rel in sorted(set(have.dirs) - set(want.dirs))]
    links = set(want.links) ^ set(have.links) if exact else set(have.links) - set(want.links)
    diff += [f"! Verknüpfung {rel}" for rel in sorted(links)]
    for rel in sorted(want.files.keys() & have.files.keys()):
        size, digest = want.files[rel]
        if have.files[rel].st_size != size or _hash(_at(base, rel)) != (size, digest):
            diff.append(f"~ {rel}")
    return diff


def compare_live(roots: Roots, manifest: Manifest, exact: bool = True) -> list[str]:
    return [
        f"{line[0]} {name}/{line[2:]}"
        for name, want in manifest.folders.items()
        for line in compare_folder(roots.pioneer / name, want, exact)
    ]


def outside_state(roots: Roots) -> dict[str, list[int]]:
    """Sizes and times of all other files in both Pioneer trees (names only, no content)."""

    def ours(rel: str) -> bool:
        return rel in FOLDERS or OWN_FOLDER_RE.fullmatch(rel) is not None

    state: dict[str, list[int]] = {}
    trees = ("Roaming", roots.pioneer, ours), ("Local", roots.local_pioneer, lambda _rel: False)
    for label, root, skip in trees:
        if not os.path.isdir(_x(root)):
            continue
        tree = scan_tree(root, skip)
        state |= {f"{label}/{r}": [s.st_size, s.st_mtime_ns] for r, s in tree.files.items()}
        state |= {f"{label}/{r}": [-1, 0] for r in tree.dirs}
        state |= {f"{label}/{r}": [-2, 0] for r in tree.links}
    return state


def compare_outside(roots: Roots, manifest: Manifest) -> list[str]:
    old, new = manifest.outside, outside_state(roots)
    changed = sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))
    logger.info("op=sandbox_outside_change paths=%d", len(changed))
    return changed


# --- store: stamps, sessions, lock, space ----------------------------------------------


def parse_stamp(text: str) -> str:
    if not STAMP_RE.fullmatch(text):
        raise argparse.ArgumentTypeError(
            "der Zeitstempel sieht aus wie 20261231-235959: so eingeben, wie backup ihn ausgibt"
        )
    return text


def _now() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _write_atomic(path: Path, text: str) -> None:
    part = path.with_name(path.name + ".part")
    with part.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    _retry(lambda: os.replace(part, path))


def _retry(action: Callable[[], Any]) -> Any:
    """Another process (virus scanner, the watch window) may hold a file for a moment."""
    for attempt in range(1, RENAME_TRIES + 1):
        try:
            return action()
        except PermissionError:
            if attempt == RENAME_TRIES:
                raise
            time.sleep(RENAME_PAUSE_SECONDS)


def read_session(roots: Roots, stamp: str) -> dict[str, Any]:
    path = roots.session(stamp)
    if not path.is_file():
        return {}
    try:
        data = json.loads(_retry(lambda: path.read_text(encoding="utf-8")))
        if not isinstance(data, dict) or not isinstance(data.get("online", []), list):
            raise ValueError("unknown session layout")
        return data
    except ValueError as e:
        raise Refusal(f"{path} ist unlesbar: benenne die Datei um und starte erneut.") from e


def mark_session(roots: Roots, stamp: str, **values: Any) -> None:
    _write_atomic(roots.session(stamp), json.dumps({**read_session(roots, stamp), **values}))


def close_session(roots: Roots, stamp: str) -> None:
    """The real folders equal the backup again, or the user gave the session up."""
    if read_session(roots, stamp).get("open"):
        mark_session(roots, stamp, open=False)


def unfinished_sessions(roots: Roots) -> list[str]:
    """Stamps of sessions that were started and never ended with verify or restore."""
    names = (p.name for p in roots.store.glob("session-*.json"))
    stamps = [n.removeprefix("session-").removesuffix(".json") for n in sorted(names)]
    return [s for s in stamps if STAMP_RE.fullmatch(s) and read_session(roots, s).get("open")]


@contextlib.contextmanager
def locked(roots: Roots) -> Iterator[None]:
    """One run at a time. The system frees the lock when the process dies."""
    if _is_link(_x(roots.store)) or _is_within(roots.store, roots.pioneer):
        raise Refusal(f"{roots.store} ist eine Verknüpfung: entferne sie und starte erneut.")
    os.makedirs(_x(roots.store), exist_ok=True)
    with open(_x(roots.store / ".lock"), "a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise Refusal(
                "Das Skript läuft schon in einem anderen Fenster: warte, bis es fertig ist."
            ) from e
        yield


def require_space(folder: Path, need: int) -> None:
    probe = folder
    while not probe.exists():
        probe = probe.parent
    missing = need + SPACE_RESERVE - shutil.disk_usage(probe).free
    if missing > 0:
        raise Refusal(
            f"Auf {folder.anchor or folder} fehlen {missing / 1e9:.1f} GB: mache so viel Platz "
            "frei und starte den Befehl erneut."
        )


def load_verified(roots: Roots, stamp: str) -> Manifest:
    """The manifest of a backup, after every byte of the backup was checked against it."""
    folder = roots.backup(stamp)
    if not folder.is_dir():
        raise Refusal(
            f"Es gibt keine fertige Sicherung {stamp}: prüfe den Zeitstempel in {folder.parent}."
        )
    damaged = Refusal(
        f"Die Sicherung {stamp} ist beschädigt und wird nicht benutzt: lass alles, wie es ist, "
        "und gib diese Meldung an Claude weiter."
    )
    try:
        raw = (folder / MANIFEST).read_bytes()
        if hashlib.sha256(raw).hexdigest() != (folder / MANIFEST_SUM).read_text("ascii").strip():
            raise damaged
        manifest = Manifest.from_json(raw.decode("utf-8"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        logger.error("op=sandbox_backup_check stamp=%s error=%s", stamp, type(e).__name__)
        raise damaged from e
    if manifest.stamp != stamp:
        raise damaged
    for name, want in manifest.folders.items():
        if compare_folder(folder / name, want, exact=False):
            raise damaged
    return manifest


def interrupted_restores(roots: Roots) -> list[tuple[str, str]]:
    """(folder name, stamp) of every restore that was started and not finished."""
    if not roots.pioneer.is_dir():
        return []
    found = (OWN_FOLDER_RE.fullmatch(n) for n in sorted(os.listdir(roots.pioneer)))
    return [(m.group(0), m.group(3)) for m in found if m and m.group(2) == "new"]


def _swap_note(roots: Roots, stamp: str) -> Path:
    """Holds the time in the names of the folders the running restore replaces.

    A file of its own: the watch window writes the session file at the same time.
    """
    return roots.store / f"swap-{stamp}.txt"


def replaced_folders(roots: Roots, when: str) -> list[str]:
    """Names of the folders a restore with this time has set aside."""
    found = (OWN_FOLDER_RE.fullmatch(n) for n in sorted(os.listdir(roots.pioneer)))
    return [m.group(0) for m in found if m and m.group(2) == "replaced" and m.group(3) == when]


def half_done_restore(roots: Roots, stamp: str) -> str | None:
    """Time of a restore of this stamp that replaced folders and never got to its end."""
    note = _swap_note(roots, stamp)
    if not note.is_file():
        return None
    when = _retry(lambda: note.read_text(encoding="ascii", errors="replace"))
    return when if STAMP_RE.fullmatch(when) and replaced_folders(roots, when) else None


def half_done_restores(roots: Roots) -> dict[str, str]:
    """Stamp and time of every restore, of any stamp, that is half done."""
    names = (p.name for p in roots.store.glob("swap-*.txt"))
    stamps = [n.removeprefix("swap-").removesuffix(".txt") for n in sorted(names)]
    found = {s: half_done_restore(roots, s) for s in stamps if STAMP_RE.fullmatch(s)}
    return {s: when for s, when in found.items() if when}


def forget_half_done(roots: Roots) -> None:
    """The live folders equal a backup as a whole: no restore of any stamp is half done."""
    for stamp in half_done_restores(roots):
        _write_atomic(_swap_note(roots, stamp), "")


def require_no_interrupted_restore(roots: Roots) -> None:
    if open_restores := interrupted_restores(roots):
        stamp = open_restores[0][1]
        raise Refusal(
            f"Ein Zurückspielen wurde unterbrochen: führe zuerst restore {stamp} zu Ende. War "
            "dieser Zeitstempel falsch, starte stattdessen restore mit dem richtigen."
        )


# --- Rekordbox's own idea of where the library is --------------------------------------


def configured_db_dirs(pioneer: Path) -> list[str]:
    """Folders Rekordbox's settings name as home of master.db (they are absolute paths)."""
    found: list[str] = []
    try:
        settings = pioneer / "rekordbox6" / "rekordbox3.settings"
        if settings.is_file():
            for value in ElementTree.parse(settings).iter("VALUE"):
                if value.get("name") == "masterDbDirectory" and value.get("val"):
                    found.append(str(value.get("val")))
        options = pioneer / "rekordboxAgent" / "storage" / "options.json"
        if options.is_file():
            pairs = json.loads(options.read_text(encoding="utf-8")).get("options", [])
            found += [os.path.dirname(p[1]) for p in pairs if p[0] == "db-path" and p[1]]
    except (ElementTree.ParseError, ValueError, AttributeError, IndexError, TypeError) as e:
        raise Refusal(
            "Rekordbox' Einstellungen sind nicht lesbar: starte und schließe Rekordbox einmal "
            "normal und versuche es dann erneut."
        ) from e
    return found


def require_db_in(pioneer: Path, message: str) -> None:
    home = _norm(pioneer / "rekordbox")
    if any(_norm(d) != home for d in configured_db_dirs(pioneer)):
        raise Refusal(message)


# --- backup ----------------------------------------------------------------------------


def backup(roots: Roots) -> tuple[int, str]:
    """Full verified copy of the Rekordbox folders. Returns exit code and stamp."""
    require_offline_and_closed()
    started = time.monotonic()
    with locked(roots):
        require_no_interrupted_restore(roots)
        if unfinished := unfinished_sessions(roots):
            print(f"Die Sitzung {unfinished[-1]} wurde nie mit verify oder restore beendet.")
            print("Ein neues backup würde Teständerungen von damals mitsichern.")
            if not _ask_yes_no("Trotzdem neu sichern?"):
                raise Refusal(f"Führe zuerst verify {unfinished[-1]} aus.")
            for old in unfinished:
                close_session(roots, old)
        for folder in (roots.pioneer, *(roots.pioneer / n for n in FOLDERS)):
            if _is_link(_x(folder)):
                raise Refusal(
                    f"{folder} ist eine Verknüpfung auf einen anderen Ort: diese Bibliothek kann "
                    "das Skript nicht sichern, bitte keine Prüfung starten."
                )
        if not (roots.pioneer / "rekordbox" / "master.db").is_file():
            raise Refusal(
                f"In {roots.pioneer / 'rekordbox'} liegt keine master.db: prüfe, ob du mit dem "
                "richtigen Windows-Benutzer angemeldet bist."
            )
        require_db_in(
            roots.pioneer,
            "Rekordbox benutzt eine Datenbank an einem anderen Ort: diese Bibliothek kann das "
            "Skript nicht sichern, bitte keine Prüfung starten.",
        )
        trees = {
            n: scan_tree(roots.pioneer / n) if (roots.pioneer / n).is_dir() else None
            for n in FOLDERS
        }
        size = sum(t.size for t in trees.values() if t)
        require_space(roots.store, size)

        stamp = _now()
        target = roots.backup(stamp)
        part = target.with_name(target.name + ".partial")
        if target.exists() or part.exists():
            raise Refusal(f"{target} gibt es schon: warte eine Sekunde und starte erneut.")
        print(f"Sichere {size / 1e9:.2f} GB nach {target} ...")
        manifest = Manifest(stamp, {}, outside_state(roots))
        for name, tree in trees.items():
            manifest.folders[name] = tree and _copy_tree(roots.pioneer / name, part / name, tree)
        for name, tree in trees.items():
            if tree and scan_tree(roots.pioneer / name).state() != tree.state():
                raise Refusal(
                    f"{name} hat sich während der Sicherung geändert: beende alle Programme, die "
                    "mit Rekordbox zu tun haben, und starte backup erneut."
                )
            if compare_folder(part / name, manifest.folders[name], exact=False):
                raise Refusal(
                    "Die Kopie stimmt nicht mit dem Original überein: prüfe die Festplatte und "
                    "starte backup erneut."
                )
        text = manifest.to_json()
        _write_atomic(part / MANIFEST, text)
        _write_atomic(part / MANIFEST_SUM, hashlib.sha256(text.encode("utf-8")).hexdigest())
        _rename(_x(part), _x(target))
        forget_half_done(roots)
    ms = int((time.monotonic() - started) * 1000)
    logger.info("op=sandbox_backup files=%d bytes=%d ms=%d", manifest.file_count, size, ms)
    print(f"Sicherung fertig und geprüft: {manifest.file_count} Dateien in {ms / 1000:.0f} s.")
    print(f"Zeitstempel: {stamp}")
    if manifest.links:
        _show("Verknüpfungen, die NICHT gesichert sind", manifest.links)
        print("Starte keine Prüfung, bevor diese Verknüpfungen geklärt sind.")
        return EXIT_DIFFERENCE, stamp
    return EXIT_OK, stamp


def _copy_tree(src: Path, dst: Path, tree: Tree) -> Folder:
    source, target = _x(src), _x(dst)
    os.makedirs(target)
    for rel in tree.dirs:
        os.makedirs(_at(target, rel), exist_ok=True)
    files = {}
    for rel in tree.files:
        try:
            files[rel] = copy_file(_at(source, rel), _at(target, rel))
        except PermissionError as e:
            raise Refusal(
                f"{src.name}/{rel} ist von einem anderen Programm gesperrt: beende es und starte "
                "backup erneut."
            ) from e
    for rel in ("", *tree.dirs):
        copy_hidden(_at(source, rel), _at(target, rel))
    return Folder(files, sorted(tree.dirs), sorted(tree.links))


# --- restore ---------------------------------------------------------------------------


@dataclass
class Swap:
    target: Path
    new: Path | None  # None = the folder did not exist in the backup
    replaced: Path


def _wrong_stamp_reason(roots: Roots, stamp: str) -> str | None:
    """Why this backup may be the wrong one to go back to. None = it is the open session's."""
    finished = (p.name.removeprefix("real-") for p in roots.store.glob("real-*"))
    newer = [s for s in finished if STAMP_RE.fullmatch(s) and s > stamp]
    if newer:
        return f"Es gibt eine neuere Sicherung ({max(newer)})."
    if read_session(roots, stamp).get("open") is not True:
        return f"Für {stamp} ist keine Prüfung offen."
    if datetime.now() - datetime.strptime(stamp, "%Y%m%d-%H%M%S") > SESSION_MAX_AGE:
        return "Diese Sicherung ist älter als einen Tag."
    return None


def confirm_restore(roots: Roots, stamp: str) -> None:
    """A wrong but valid stamp would replace weeks of work: ask before going back that far."""
    for leftover, started in interrupted_restores(roots):
        live = roots.pioneer / leftover.split(".", 1)[0]
        if started == stamp and not os.path.lexists(_x(live)):
            return  # killed between the two renames: there is only one way, forward
    if (reason := _wrong_stamp_reason(roots, stamp)) is None:
        return
    when = datetime.strptime(stamp, "%Y%m%d-%H%M%S").strftime("%d.%m.%Y um %H:%M")
    print(f"ACHTUNG: {reason}")
    print(f"Zurückspielen bringt deine Rekordbox-Bibliothek auf den Stand vom {when} Uhr.")
    print("Alles, was du danach in Rekordbox gemacht hast, fehlt dann.")
    half = {
        s: ", ".join(n.split(".", 1)[0] for n in replaced_folders(roots, when))
        for s, when in half_done_restores(roots).items()
    }
    for begun, swapped in half.items():
        print(f"Ein Zurückspielen auf {begun} ist halb fertig, schon getauscht: {swapped}.")
    if _ask_yes_no("Wirklich auf diesen alten Stand zurück?"):
        return
    if half:
        # One way for every case: a restore of any stamp puts all folders in order.
        begun, swapped = list(half.items())[-1]
        raise Refusal(
            f"Dieser Lauf hat nichts geändert, aber das Zurückspielen auf {begun} ist halb fertig "
            f"(schon getauscht: {swapped}): öffne Rekordbox nicht, starte restore mit dem "
            f"richtigen Zeitstempel, auch wenn das nicht {begun} ist, und antworte auf die Frage "
            "mit j. Hast du seitdem schon normal mit Rekordbox gearbeitet, gib stattdessen diese "
            "Meldung an Claude weiter."
        )
    raise Refusal(
        "Es wurde nichts zurückgespielt: prüfe den Zeitstempel. Stimmt er und willst du die "
        f"Teständerungen loswerden, starte restore {stamp} erneut und antworte mit j."
    )


def restore(roots: Roots, stamp: str) -> int:
    """Put the Rekordbox folders back. The replaced folders stay next to them."""
    require_offline_and_closed()
    with locked(roots):
        print("Prüfe die Sicherung ...")
        manifest = load_verified(roots, stamp)
        if _is_link(_x(roots.pioneer)):
            raise Refusal(
                f"{roots.pioneer} ist jetzt eine Verknüpfung: gib diese Meldung an Claude weiter."
            )
        os.makedirs(_x(roots.pioneer), exist_ok=True)
        # A run that died half way is continued under its own time, so that all folders it
        # and this run set aside carry the same one.
        begun = half_done_restore(roots, stamp)
        now, swaps = begun or _now(), []
        for name, want in manifest.folders.items():
            if compare_folder(roots.pioneer / name, want, exact=False):
                new = roots.pioneer / f"{name}{NEW}{stamp}" if want else None
                swaps.append(Swap(roots.pioneer / name, new, _free(roots, name, REPLACED, now)))
        # Folders to remove go first: until the last rename a ".lms-new-" folder is left, the
        # sign for backup and verify that this restore is not finished.
        swaps.sort(key=lambda s: s.new is not None)
        # Also proves that the session file is readable, before anything is touched.
        read_session(roots, stamp)
        if swaps:
            confirm_restore(roots, stamp)
        _prepare(roots, manifest, swaps)
        if swaps:
            # Copying took a while: look again right before the live folders are touched.
            require_offline_and_closed()
            _write_atomic(_swap_note(roots, stamp), now)
            _swap_all(swaps, stamp)
        for leftover, _ in interrupted_restores(roots):
            name = leftover.split(".", 1)[0]
            _rename(_x(roots.pioneer / leftover), _x(_free(roots, name, UNUSED, now)))
        live = compare_live(roots, manifest, exact=False)
        outside = compare_outside(roots, manifest)
        online = read_session(roots, stamp).get("online", [])
        half = [when for s, when in half_done_restores(roots).items() if s != stamp]
        if not live:
            forget_half_done(roots)
            close_session(roots, stamp)
    logger.info("op=sandbox_restore files=%d verified=%d", manifest.file_count, not live)
    if live:
        _show("Nach dem Zurückspielen abweichend", live)
        print(f"NICHT in Ordnung: bleib offline und starte restore {stamp} noch einmal.")
        return EXIT_DIFFERENCE
    how = "Zurückgespielt und geprüft" if swaps or begun else "Es war schon alles gleich"
    print(f"{how}: {manifest.file_count} Dateien wie in der Sicherung.")
    kept = [str(roots.pioneer / n) for n in replaced_folders(roots, now)]
    _show("Aufgehoben, der Stand von vor dem Zurückspielen", kept)
    earlier = [str(roots.pioneer / n) for when in half for n in replaced_folders(roots, when)]
    _show("Aufgehoben vom abgebrochenen Zurückspielen davor", earlier)
    if kept or earlier:
        print("Lösche das erst, wenn dir in Rekordbox nichts fehlt. Der Weg dorthin zurück steht")
        print('in der Anleitung unter "Zurück zum Stand vor dem Zurückspielen".')
    missing_links = [r for r in manifest.links if not _is_link(_at(_x(roots.pioneer), r))]
    if missing_links:
        _show("Verknüpfungen, die du aus dem aufgehobenen Ordner neu anlegen musst", missing_links)
    return _report_session(outside, online) or (EXIT_DIFFERENCE if missing_links else EXIT_OK)


def _free(roots: Roots, name: str, kind: str, now: str) -> Path:
    """A sibling name nothing uses yet."""
    path, count = roots.pioneer / f"{name}{kind}{now}", 1
    while os.path.lexists(_x(path)):
        count += 1
        path = roots.pioneer / f"{name}{kind}{now}-{count}"
    return path


def _prepare(roots: Roots, manifest: Manifest, swaps: list[Swap]) -> None:
    """Fill the new folders. Files an interrupted run already copied correctly are kept."""
    todo: list[tuple[Swap, Folder, list[str]]] = []
    need = 0
    for swap in swaps:
        want = manifest.folders[swap.target.name]
        if swap.new is None or want is None:
            continue
        base = _x(swap.new)
        if _is_link(base) or (os.path.isdir(base) and scan_tree(swap.new).links):
            raise Refusal(
                f"In {swap.new} liegt eine Verknüpfung: benenne den Ordner um und starte restore "
                "erneut."
            )
        rels = [
            rel
            for rel, mark in want.files.items()
            if file_fingerprint(Path(_at(base, rel))) != mark
        ]
        need += sum(want.files[rel][0] for rel in rels)
        todo.append((swap, want, rels))
    if need:
        require_space(roots.pioneer, need)
        print(f"Kopiere {need / 1e9:.2f} GB neben die Rekordbox-Ordner ...")
    for swap, want, rels in todo:
        assert swap.new is not None
        source, base = _x(roots.backup(manifest.stamp) / swap.target.name), _x(swap.new)
        os.makedirs(base, exist_ok=True)
        for rel in want.dirs:
            os.makedirs(_at(base, rel), exist_ok=True)
        for rel in rels:
            copy_file(_at(source, rel), _at(base, rel))
        for rel in ("", *want.dirs):
            copy_hidden(_at(source, rel), _at(base, rel))
        if compare_folder(swap.new, want, exact=False):
            raise Refusal(
                f"Die neue Kopie {swap.new} stimmt nicht: benenne sie um und starte restore erneut."
            )


def _rename(src: str, dst: str) -> None:
    _retry(lambda: os.rename(src, dst))


def _swap_all(swaps: list[Swap], stamp: str) -> None:
    """Swap all folders by renaming, or none: a failure undoes the renames already made."""
    done: list[tuple[str, str]] = []

    def move(src: Path, dst: Path) -> None:
        _rename(_x(src), _x(dst))
        done.append((_x(src), _x(dst)))

    for swap in swaps:
        try:
            if os.path.lexists(_x(swap.target)):
                move(swap.target, swap.replaced)
            if swap.new:
                move(swap.new, swap.target)
        except OSError as e:
            logger.error("op=sandbox_restore swap_failed winerror=%s", getattr(e, "winerror", None))
            try:
                for src, dst in reversed(done):
                    _rename(dst, src)
            except OSError as undo:
                raise Refusal(
                    "Der Tausch blieb auf halbem Weg stehen, alle Daten sind noch da: starte den "
                    f"PC neu, bleib offline und führe restore {stamp} noch einmal aus."
                ) from undo
            raise Refusal(
                f"{swap.target} wird noch von einem Programm benutzt, dieser Lauf hat nichts geändert: "
                f"schließe es (auch Explorer-Fenster) und starte restore {stamp} erneut."
            ) from e


# --- verify ----------------------------------------------------------------------------


def verify(roots: Roots, stamp: str) -> int:
    """Real folders against the backup. Reads only."""
    if running := rekordbox_programs():
        raise Refusal(
            f"Rekordbox läuft noch ({', '.join(running)}): schließe es und starte verify erneut."
        )
    with locked(roots):
        print("Prüfe die Sicherung und die echten Ordner ...")
        manifest = load_verified(roots, stamp)
        require_no_interrupted_restore(roots)
        live, outside = compare_live(roots, manifest), compare_outside(roots, manifest)
        online = read_session(roots, stamp).get("online", [])
        if not live:
            forget_half_done(roots)
            close_session(roots, stamp)
    logger.info("op=sandbox_verify files=%d differences=%d", manifest.file_count, len(live))
    if live:
        _show("Anders als in der Sicherung", live)
        print(f"NICHT gleich: bleib offline und starte restore {stamp}.")
        return EXIT_DIFFERENCE
    print(f"Gleich: alle {manifest.file_count} Dateien wie in der Sicherung.")
    return _report_session(outside, online)


def _report_session(outside: list[str], online: list[str]) -> int:
    if outside:
        _show("Außerhalb der gesicherten Ordner geändert", outside)
    if online:
        print(f"Während der Sitzung war das Netzwerk an: {', '.join(map(str, online))}.")
    if outside or online:
        print("Die Sitzung zählt nicht: bleib offline und schick Claude vom Handy ein Foto davon.")
        return EXIT_DIFFERENCE
    return EXIT_OK


def _show(title: str, lines: list[str], limit: int = 15) -> None:
    if not lines:
        return
    print(f"{title} ({len(lines)}):")
    for line in lines[:limit]:
        print(f"  {line}")
    if len(lines) > limit:
        print(f"  ... und {len(lines) - limit} weitere")


# --- probe -----------------------------------------------------------------------------


def _remove_from_env(roots: Roots, folder: Path, tree: Tree) -> None:
    """Delete leftovers of the last session inside the sandbox copy, nowhere else."""
    ensure_sandbox_path(roots, folder)
    base = _x(folder)
    for rel in (*tree.links, *tree.files):
        if rel in tree.files:
            os.chmod(_at(base, rel), stat.S_IWRITE | stat.S_IREAD)
        os.unlink(_at(base, rel))
    for rel in sorted(tree.dirs, key=len, reverse=True):
        os.rmdir(_at(base, rel))


def refresh_env(roots: Roots, manifest: Manifest) -> None:
    """Make the sandbox copy equal to the backup, then point its settings at the copy."""
    pioneer = roots.env_roaming / "Pioneer"
    for part in (roots.env, roots.env_roaming, pioneer, *(pioneer / n for n in FOLDERS)):
        if _is_link(_x(part)):
            raise Refusal(f"{part} ist eine Verknüpfung: entferne sie und starte probe erneut.")
    ensure_sandbox_path(roots, pioneer)
    os.makedirs(_x(roots.env_local / "Pioneer"), exist_ok=True)
    plan: list[tuple[Path, str, Folder, list[str]]] = []
    for name in FOLDERS:
        want, folder = manifest.folders[name] or Folder({}, [], []), pioneer / name
        os.makedirs(_x(folder), exist_ok=True)
        have = scan_tree(folder)
        extra_dirs = [d for d in have.dirs if d not in set(want.dirs)]
        extra = {r: s for r, s in have.files.items() if r not in want.files}
        _remove_from_env(roots, folder, Tree(extra, extra_dirs, have.links))
        for rel in want.dirs:
            os.makedirs(_at(_x(folder), rel), exist_ok=True)
        stale = [
            rel
            for rel, mark in want.files.items()
            if file_fingerprint(Path(_at(_x(folder), rel))) != mark
        ]
        plan.append((folder, name, want, stale))
    require_space(roots.env, sum(w.files[r][0] for _, _, w, stale in plan for r in stale))
    for folder, name, _want, stale in plan:
        source = _x(roots.backup(manifest.stamp) / name)
        for rel in stale:
            copy_file(_at(source, rel), _at(_x(folder), rel), False)
    redirect_settings(roots)


def redirect_settings(roots: Roots) -> None:
    """Rekordbox stores absolute paths of its library: rewrite them inside the copy.

    Without this the copied settings send Rekordbox straight back to the real master.db.
    """
    old, new = str(roots.pioneer), str(roots.env_roaming / "Pioneer")

    def forms(path: str) -> list[str]:
        xml = path.replace("&", "&amp;").replace("'", "&apos;")
        return [path, path.replace("\\", "\\\\"), path.replace("\\", "/"), xml]

    swap = {o.lower(): n for o, n in zip(forms(old), forms(new), strict=True)}
    # The tail keeps "...\Pioneer2" untouched.
    pattern = re.compile(
        "(" + "|".join(re.escape(o) for o in sorted(swap, key=len, reverse=True)) + r")(?![\w-])",
        re.IGNORECASE,
    )
    for name in ("rekordbox6", "rekordboxAgent"):
        folder = roots.env_roaming / "Pioneer" / name
        ensure_sandbox_path(roots, folder)
        for rel, info in scan_tree(folder).files.items():
            path = Path(_at(_x(folder), rel))
            if path.suffix.lower() not in CONFIG_SUFFIXES or info.st_size > CONFIG_MAX_BYTES:
                continue
            try:
                text = path.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                continue
            changed = pattern.sub(lambda m: swap[m.group(1).lower()], text)
            if changed != text:
                make_writable(str(path))
                path.write_bytes(changed.encode("utf-8"))
    require_db_in(
        roots.env_roaming / "Pioneer",
        "Die Einstellungen der Kopie zeigen nicht auf die Kopie: Rekordbox wird nicht gestartet, "
        "gib diese Meldung an Claude weiter.",
    )


def write_marker(roots: Roots, db: Path, name: str) -> None:
    """Create the empty marker playlist in the copy, never in the real master.db."""
    ensure_sandbox_path(roots, db)
    if not db.is_file() or not (db.parent / "masterPlaylists6.xml").is_file():
        raise Refusal(
            "In der Kopie fehlt master.db oder masterPlaylists6.xml: starte und schließe "
            "Rekordbox einmal normal und mache dann ein neues backup."
        )
    try:
        import rbox

        rbox.MasterDb(str(db)).create_playlist(name)
    except Exception as e:  # compiled extension, the raised type is not contractual
        logger.error("op=sandbox_marker error=%s", type(e).__name__)
        raise Refusal(
            "Die Markierungs-Playlist ließ sich nicht anlegen: gib diese Meldung an Claude weiter."
        ) from e


def find_rekordbox(roots: Roots) -> Path:
    """The newest installed rekordbox.exe."""
    found = []
    for base in roots.programs:
        for exe in base.glob("rekordbox */rekordbox.exe"):
            if version := re.fullmatch(r"rekordbox ([0-9]+(?:\.[0-9]+)*)", exe.parent.name):
                found.append((tuple(int(n) for n in version.group(1).split(".")), exe))
    if not found:
        raise Refusal("Rekordbox wurde nicht gefunden: installiere es am normalen Ort.")
    return max(found)[1]


def start_rekordbox(roots: Roots) -> None:
    exe = find_rekordbox(roots)
    env = {
        **os.environ,
        "APPDATA": str(roots.env_roaming),
        "LOCALAPPDATA": str(roots.env_local),
    }
    quiet = subprocess.DEVNULL
    try:
        subprocess.Popen(
            [str(exe)], env=env, cwd=exe.parent, stdin=quiet, stdout=quiet, stderr=quiet
        )
    except OSError as e:
        raise Refusal(
            "Rekordbox ließ sich nicht starten: bleib offline und gib diese Meldung an Claude weiter."
        ) from e


def _ask_yes_no(question: str) -> bool:
    while True:
        answer = input(f"{question} [j/n] ").strip().lower()
        if answer in ("j", "ja", "n", "nein"):
            return answer.startswith("j")


def _wait_started() -> None:
    end = time.monotonic() + START_WAIT_SECONDS
    while not rekordbox_programs():
        if time.monotonic() > end:
            raise Refusal(
                "Rekordbox ist nicht gestartet: beende die Sitzung, gehe dafür nicht online und "
                "gib diese Meldung an Claude weiter."
            )
        time.sleep(POLL_SECONDS)


def _wait_closed() -> None:
    told: list[str] = []
    while running := rekordbox_programs():
        main_open = any(n.lower() in ("rekordbox.exe", "rekordbox") for n in running)
        if not main_open and running != told:
            print(f"Es laufen noch Helfer ({', '.join(running)}): beende sie im Task-Manager.")
            told = running
        time.sleep(POLL_SECONDS)


def _db_state(folder: Path) -> list[tuple[int, str] | None]:
    """master.db and its write-ahead log: a change can sit in either."""
    return [file_fingerprint(folder / n) for n in ("master.db", "master.db-wal")]


def probe(roots: Roots, stamp: str) -> int:
    """Does Rekordbox follow APPDATA to the copy? The marker playlist tells."""
    require_offline_and_closed()
    with locked(roots):
        require_no_interrupted_restore(roots)
        print("Prüfe die Sicherung und die echten Ordner ...")
        manifest = load_verified(roots, stamp)
        if compare_live(roots, manifest):
            if read_session(roots, stamp).get("open"):
                raise Refusal(
                    "Die echte Bibliothek wurde in der begonnenen Sitzung geändert: bleib offline "
                    f"und starte restore {stamp}."
                )
            raise Refusal(
                "Die echte Bibliothek ist neuer als diese Sicherung: mache zuerst ein neues backup."
            )
        find_rekordbox(roots)
        print("Baue die Kopie ...")
        refresh_env(roots, manifest)
        sandbox_db = roots.env_roaming / "Pioneer" / "rekordbox"
        marker = f"LMS SANDBOX {stamp}"
        write_marker(roots, sandbox_db / "master.db", marker)
        before = _db_state(sandbox_db)

        require_offline_and_closed()
        mark_session(roots, stamp, open=True)
        with NetworkWatch(roots, stamp) as watch:
            start_rekordbox(roots)
            _wait_started()
            print("Rekordbox startet. Klicke noch nichts an und bleib offline.")
            seen = _ask_yes_no(f'Siehst du links die Playlist "{marker}"?')
            if seen:
                print("Lege in Rekordbox eine neue leere Playlist an und schließe Rekordbox.")
            else:
                print("Rekordbox hat die ECHTE Bibliothek offen: ändere nichts, schließe es.")
            _wait_closed()

        changed = _db_state(sandbox_db) != before
        live, outside = compare_live(roots, manifest), compare_outside(roots, manifest)
        passed = seen and changed and not live
        mark_session(roots, stamp, probe="pass" if passed else "fail")
    logger.info("op=sandbox_probe result=%s", "pass" if passed else "fail")
    if live:
        _show("In der echten Bibliothek geändert", live)
    if not passed:
        if seen and not changed:
            print("Deine neue Playlist kam nicht in der Kopie an.")
        print(
            f"Probe NICHT bestanden: starte jetzt restore {stamp}, danach gilt der Weg "
            '"Tausch" der Anleitung.'
        )
        return EXIT_DIFFERENCE
    code = _report_session(outside, sorted(watch.seen))
    if code == EXIT_OK:
        print("Probe bestanden: Rekordbox arbeitet auf der Kopie, die echte Bibliothek ist gleich.")
        _show_session_lines(roots, marker)
    return code


def _show_session_lines(roots: Roots, marker: str) -> None:
    """How to start Rekordbox AND the app on the copy: both take the library from APPDATA.

    LMS_DATA_DIR: the app's own data does not follow LOCALAPPDATA, but its window looks for
    the session token there, so both have to name the same folder.
    """
    print("Für die Prüfung ein NEUES PowerShell-Fenster öffnen und dort zuerst eingeben:")
    print(f"  $env:APPDATA = {_ps(roots.env_roaming)}")
    print(f"  $env:LOCALAPPDATA = {_ps(roots.env_local)}")
    print(f"  $env:LMS_DATA_DIR = {_ps(roots.env_local / 'MusicLibraryManager')}")
    print("Die Library-Manager-App NUR aus diesem Fenster starten, nie über ihr Symbol:")
    print(f"  Start-Process npm.cmd 'run tauri dev' -WorkingDirectory {_ps(ROOT)}")
    print("Rekordbox ebenso:")
    print(f"  & {_ps(find_rekordbox(roots))}")
    print(f'In beiden muss die Playlist "{marker}" zu sehen sein. Fehlt sie, arbeitet das')
    print("Programm auf deiner ECHTEN Bibliothek: ändere nichts und schließe es.")


def _ps(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


# --- command line ----------------------------------------------------------------------


def offline_check(roots: Roots, watch: str | None) -> int:
    if watch is None:
        require_offline_and_closed()
        print("In Ordnung: der PC ist offline, Rekordbox und die App sind zu.")
        return EXIT_OK
    if not roots.backup(watch).is_dir():
        raise Refusal(f"Es gibt keine fertige Sicherung {watch}: mache zuerst ein backup.")
    if up := adapters_up():
        raise Refusal(f"Der PC ist online ({', '.join(up)}): schalte diese Netzwerkadapter aus.")
    mark_session(roots, watch, open=True)
    with NetworkWatch(roots, watch) as guard:
        print("Ich achte auf das Netzwerk. Lass dieses Fenster offen, solange du prüfst.")
        while True:
            input("Fertig und Rekordbox geschlossen? Dann Enter drücken. ")
            if guard.ended or not (running := rekordbox_programs()):
                break
            print(f"Läuft noch: {', '.join(running)}. Bitte zuerst beenden.")
    if guard.ended:
        print("Hier ist nichts mehr zu tun. Es gilt, was verify oder restore gemeldet hat.")
        return EXIT_DIFFERENCE if guard.seen else EXIT_OK
    if guard.seen:
        print(f"Die Sitzung ist ungültig: bleib offline und starte restore {watch}.")
        return EXIT_DIFFERENCE
    print(f"Das Netzwerk war die ganze Zeit aus. Weiter mit verify {watch} oder restore {watch}.")
    return EXIT_OK


HELP = """\
Prüfungen im echten Rekordbox ohne Gefahr für deine Bibliothek.
Ausführliche Anleitung: docs/rekordbox-sandbox.md

Reihenfolge:
  1. offline-check       Netzwerk aus, Rekordbox und App zu?
  2. backup              sichert die Rekordbox-Ordner und nennt den Zeitstempel
  3. probe STEMPEL       startet Rekordbox auf einer Kopie
  4. deine Prüfung       Rekordbox und App nur mit den Zeilen starten, die probe zeigt;
                         daneben offen: offline-check --watch STEMPEL, am Ende Enter
  5. restore STEMPEL     nur wenn auf der echten Bibliothek geprüft wurde
  6. verify STEMPEL      alles wie vorher? Erst danach wieder online gehen
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="rb_sandbox.py",
        description=HELP,
        epilog="Ende-Code: 0 = in Ordnung, 1 = Unterschied gefunden, 2 = abgebrochen.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="BEFEHL")
    check = sub.add_parser("offline-check", help="Netzwerk aus, Rekordbox und App zu?")
    check.add_argument(
        "--watch", type=parse_stamp, metavar="STEMPEL", help="während der Sitzung aufpassen"
    )
    sub.add_parser("backup", help="Rekordbox-Ordner vollständig sichern")
    for name, text in (
        ("probe", "Rekordbox auf einer Kopie starten und prüfen, ob es sie benutzt"),
        ("restore", "Rekordbox-Ordner genau wie in der Sicherung zurückspielen"),
        ("verify", "echte Ordner mit der Sicherung vergleichen, ändert nichts"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("stamp", type=parse_stamp, metavar="STEMPEL")
    return parser


def _start_log() -> None:
    """Counts and results only, no names from the library."""
    folder = ROOT / "tmp" / "rb_sandbox"
    folder.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(folder / "rb_sandbox.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def _print_any_name() -> None:
    """File names may hold characters the output (a file, a pipe) cannot show: escape them."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="backslashreplace")


def main(argv: list[str] | None = None) -> int:
    _print_any_name()
    args = build_parser().parse_args(argv)
    if not is_windows():
        print("ABGEBROCHEN: Das Skript läuft nur unter Windows, starte es auf dem Rekordbox-PC.")
        return EXIT_REFUSED
    try:
        _start_log()
        roots = real_roots()
        if args.command == "offline-check":
            return offline_check(roots, args.watch)
        if args.command == "backup":
            return backup(roots)[0]
        return {"probe": probe, "restore": restore, "verify": verify}[args.command](
            roots, args.stamp
        )
    except Refusal as e:
        logger.warning("op=sandbox_%s refused", args.command)
        print(f"ABGEBROCHEN: {e}")
    except (KeyboardInterrupt, EOFError):
        print("\nABGEBROCHEN: Bleib offline, schließe Rekordbox und starte den Befehl erneut.")
    except OSError as e:
        # No traceback: its text would carry file names of the library into the log.
        logger.error("op=sandbox_%s failed errno=%s", args.command, e.errno)
        print(f"ABGEBROCHEN: Windows meldet einen Dateifehler ({e}): starte den Befehl erneut.")
    return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
