#!/usr/bin/env python3
"""Read or plant player history in a test stick's exportLibrary.db (Windows dev tool).

rbox 0.1.7 cannot create `history` rows (`create_history` fails on every call),
so a test stick gets them the way a player writes them: straight into the
SQLCipher file, through Rekordbox's own sqlite3.dll (Rekordbox 6/7 installed)
keyed with the OneLibrary passphrase the installed rbox wheel carries. The
passphrase is never printed. Only for folder sticks under %TEMP% - never a real
stick.

    python scripts/dev/stick_history.py dump   <db>
    python scripts/dev/stick_history.py inject <db> [--lists 3] [--plays 8] [--seed 7]

`inject` writes what a OneLibrary player records per session (schema of the
template, app/templates/exportLibrary_template.db):

- `history`: one list per session - `name` 'HISTORY 001', ..., `attribute` 0
  (list), `history_id_parent` 0 (top level), `sequenceNo` 1..n.
- `history_content`: one row per play in play order - `sequenceNo` 1..n per
  list; a track played twice is two rows (no primary key).
- `content.djPlayCount` + 1 per play.

`dump` prints lists, plays (with the content row's path) and play counts as
JSON - an independent read of the raw tables, not through rbox.
"""

from __future__ import annotations

import argparse
import ctypes
import importlib.util
import json
import random
import re
import sys
from pathlib import Path

DLL_GLOBS = (
    "C:/Program Files/Pioneer/rekordbox */sqlite3.dll",
    "C:/Program Files/rekordbox/rekordbox */sqlite3.dll",
)
_SQLITE_OPEN_READWRITE = 0x2
_SQLITE_ROW = 100
_SQLITE_DONE = 101


def find_dll() -> Path | None:
    """Rekordbox's SQLCipher build of sqlite3.dll, newest install first."""
    for pattern in DLL_GLOBS:
        drive, rest = pattern.split("/", 1)
        hits = sorted(Path(drive + "/").glob(rest), reverse=True)
        if hits:
            return hits[0]
    return None


def _passphrase() -> str:
    spec = importlib.util.find_spec("rbox")
    if spec is None or not spec.submodule_search_locations:
        raise RuntimeError("rbox is not installed")
    pkg = Path(next(iter(spec.submodule_search_locations)))
    for binary in sorted(pkg.glob("_rbox*")):
        hits = {m.group().decode() for m in re.finditer(rb"r8gd[0-9a-z]{60}", binary.read_bytes())}
        if len(hits) == 1:
            return hits.pop()
    raise RuntimeError("OneLibrary passphrase not found in the rbox wheel")


class CipherDb:
    """Minimal SQLCipher connection through Rekordbox's sqlite3.dll."""

    def __init__(self, path: Path, dll: Path | None = None) -> None:
        dll = dll or find_dll()
        if dll is None:
            raise RuntimeError("no Rekordbox sqlite3.dll found")
        lib = ctypes.CDLL(str(dll))
        vp, cp = ctypes.c_void_p, ctypes.c_char_p
        lib.sqlite3_open_v2.argtypes = [cp, ctypes.POINTER(vp), ctypes.c_int, cp]
        lib.sqlite3_close_v2.argtypes = [vp]
        lib.sqlite3_errmsg.argtypes = [vp]
        lib.sqlite3_errmsg.restype = cp
        lib.sqlite3_prepare_v2.argtypes = [vp, cp, ctypes.c_int, ctypes.POINTER(vp), vp]
        lib.sqlite3_step.argtypes = [vp]
        lib.sqlite3_finalize.argtypes = [vp]
        lib.sqlite3_column_count.argtypes = [vp]
        lib.sqlite3_column_text.argtypes = [vp, ctypes.c_int]
        lib.sqlite3_column_text.restype = cp
        self._lib = lib
        self._h = vp()
        rc = lib.sqlite3_open_v2(
            str(path).encode(), ctypes.byref(self._h), _SQLITE_OPEN_READWRITE, None
        )
        if rc:
            raise RuntimeError(f"open {path}: rc={rc}")
        self.query(f"PRAGMA key = '{_passphrase()}'")
        self.query("SELECT count(*) FROM sqlite_master")  # wrong key fails here

    def query(self, sql: str) -> list[list[str | None]]:
        lib, stmt = self._lib, ctypes.c_void_p()
        if lib.sqlite3_prepare_v2(self._h, sql.encode(), -1, ctypes.byref(stmt), None):
            raise RuntimeError(lib.sqlite3_errmsg(self._h).decode())
        rows: list[list[str | None]] = []
        try:
            while True:
                rc = lib.sqlite3_step(stmt)
                if rc == _SQLITE_DONE:
                    return rows
                if rc != _SQLITE_ROW:
                    raise RuntimeError(lib.sqlite3_errmsg(self._h).decode())
                rows.append(
                    [
                        None if v is None else v.decode("utf-8", "replace")
                        for v in (
                            lib.sqlite3_column_text(stmt, i)
                            for i in range(lib.sqlite3_column_count(stmt))
                        )
                    ]
                )
        finally:
            lib.sqlite3_finalize(stmt)

    def close(self) -> None:
        self._lib.sqlite3_close_v2(self._h)


def dump(db: CipherDb) -> dict:
    """Raw history tables + play counts, keyed by path where a row is involved."""
    paths = {r[0]: r[1] for r in db.query("SELECT content_id, path FROM content")}
    return {
        "contents": len(paths),
        "playlists": int(db.query("SELECT count(*) FROM playlist")[0][0] or 0),
        "playlist_links": int(db.query("SELECT count(*) FROM playlist_content")[0][0] or 0),
        "lists": db.query(
            "SELECT history_id, sequenceNo, name, attribute, history_id_parent "
            "FROM history ORDER BY history_id"
        ),
        "plays": [
            [hid, cid, seq, paths.get(cid)]
            for hid, cid, seq in db.query(
                "SELECT history_id, content_id, sequenceNo FROM history_content "
                "ORDER BY history_id, sequenceNo"
            )
        ],
        "play_counts": {
            path: int(count or 0)
            for path, count in db.query(
                "SELECT path, djPlayCount FROM content WHERE djPlayCount > 0 ORDER BY path"
            )
        },
    }


def inject(db: CipherDb, lists: int, plays: int, seed: int) -> dict:
    """Plant `lists` sessions of `plays` plays each, one replay per session."""
    ids = sorted(int(r[0] or 0) for r in db.query("SELECT content_id FROM content"))
    if not ids:
        raise RuntimeError("no content rows")
    top = int(db.query("SELECT coalesce(max(history_id), 0) FROM history")[0][0] or 0)
    rng = random.Random(seed)
    planted = 0
    for n in range(lists):
        hid = top + n + 1
        db.query(
            "INSERT INTO history (history_id, sequenceNo, name, attribute, history_id_parent) "
            f"VALUES ({hid}, {hid}, 'HISTORY {hid:03d}', 0, 0)"
        )
        played = rng.sample(ids, min(plays - 1, len(ids)))
        played.append(played[0])  # a track played twice in one session
        for seq, cid in enumerate(played, start=1):
            db.query(
                "INSERT INTO history_content (history_id, content_id, sequenceNo) "
                f"VALUES ({hid}, {cid}, {seq})"
            )
            db.query(
                f"UPDATE content SET djPlayCount = coalesce(djPlayCount, 0) + 1 "
                f"WHERE content_id = {cid}"
            )
            planted += 1
    return {"lists": lists, "plays": planted}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("command", choices=("dump", "inject"))
    ap.add_argument("db", type=Path)
    ap.add_argument("--lists", type=int, default=3)
    ap.add_argument("--plays", type=int, default=8, help="plays per list, one of them a replay")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    db = CipherDb(args.db)
    try:
        if args.command == "inject":
            result = inject(db, args.lists, args.plays, args.seed)
        else:
            result = dump(db)
    finally:
        db.close()
    json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
