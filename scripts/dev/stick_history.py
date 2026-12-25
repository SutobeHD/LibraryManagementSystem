#!/usr/bin/env python3
"""Read or plant player history in a test stick's exportLibrary.db or export.pdb (dev tool).

rbox 0.1.7 cannot create `history` rows (`create_history` fails on every call),
so a test stick gets them the way a player writes them: straight into the
SQLCipher file, through Rekordbox's own sqlite3.dll (Rekordbox 6/7 installed)
keyed with the OneLibrary passphrase the installed rbox wheel carries. The
passphrase is never printed. Only for folder sticks under %TEMP% - never a real
stick.

    python scripts/dev/stick_history.py dump   <db>
    python scripts/dev/stick_history.py inject <db> [--lists 3] [--plays 8] [--seed 7]
    python scripts/dev/stick_history.py grow   <db> [--plays 8] [--seed 7]

`grow` adds plays to the last list, like a set that went on. An `export.pdb` as <db>
gets the rows a Device-Library player writes: tables 0x11 (list id, name) and 0x12
(track id, list id, position). That works on every system and needs no Rekordbox.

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
import struct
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


def grow(db: CipherDb, plays: int, seed: int) -> dict:
    """Add `plays` plays to the last list."""
    ids = sorted(int(r[0] or 0) for r in db.query("SELECT content_id FROM content"))
    hid = int(db.query("SELECT max(history_id) FROM history WHERE attribute = 0")[0][0] or 0)
    if not ids or not hid:
        raise RuntimeError("no content rows or no list")
    top = int(
        db.query(
            f"SELECT coalesce(max(sequenceNo), 0) FROM history_content WHERE history_id={hid}"
        )[0][0]
        or 0
    )
    played = random.Random(seed).choices(ids, k=plays)
    for seq, cid in enumerate(played, start=top + 1):
        db.query(
            "INSERT INTO history_content (history_id, content_id, sequenceNo) "
            f"VALUES ({hid}, {cid}, {seq})"
        )
    return {"list": hid, "plays": plays}


def _pdb_history(data: bytes) -> tuple[list[tuple[str, list[int]]], list[int]]:
    """`(lists with their track ids in order, all track ids)` of an export.pdb."""
    from app import usb_play_history as reader

    names = {
        struct.unpack_from("<I", data, pos)[0]: reader._pdb_string(data, pos + 4)
        for pos in reader._pdb_rows(data, reader.T_HIST_PL)
    }
    plays: dict[int, list[tuple[int, int]]] = {}
    for pos in reader._pdb_rows(data, reader.T_HIST_E):
        track_id, list_id, index = struct.unpack_from("<III", data, pos)
        plays.setdefault(list_id, []).append((index, track_id))
    ids = [
        struct.unpack_from("<I", data, pos + 0x48)[0]
        for pos in reader._pdb_rows(data, reader.T_TRACKS)
    ]
    return [(n, [t for _i, t in sorted(plays.get(i, []))]) for i, n in sorted(names.items())], ids


def plant_pdb(path: Path, lists: list[tuple[str, list[int]]]) -> None:
    """Make `lists` (name, track ids in play order) the history of an export.pdb.

    New data pages go to the end of the file; the index page and the descriptor of
    tables 0x11 / 0x12 then point at them.
    """
    from app import usb_pdb

    data = bytearray(path.read_bytes())
    size = usb_pdb.PDB_PAGE_SIZE
    rows = {
        usb_pdb.T_HIST_PL: [
            struct.pack("<I", n) + usb_pdb.encode_devicesql_string(name)
            for n, (name, _ids) in enumerate(lists, 1)
        ],
        usb_pdb.T_HIST_E: [
            struct.pack("<III", track_id, n, index)
            for n, (_name, ids) in enumerate(lists, 1)
            for index, track_id in enumerate(ids, 1)
        ],
    }
    for i in range(struct.unpack_from("<I", data, 8)[0]):
        at = 0x1C + 16 * i
        table, empty, index_page, _last = struct.unpack_from("<IIII", data, at)
        if table not in rows:
            continue
        pages = usb_pdb.PdbBuilder._pages_for_rows(rows[table], table)
        first = len(data) // size
        for n, page in enumerate(pages):
            page.page_index = first + n
            page.next_page = first + n + 1 if n + 1 < len(pages) else empty
            data += page.build()
        struct.pack_into("<I", data, index_page * size + 0x0C, first if pages else empty)
        struct.pack_into("<I", data, at + 12, first + len(pages) - 1 if pages else index_page)
    struct.pack_into("<I", data, 0x0C, len(data) // size)
    path.write_bytes(data)


def _pdb_command(args: argparse.Namespace) -> dict:
    lists, ids = _pdb_history(args.db.read_bytes())
    rng = random.Random(args.seed)
    if args.command == "inject":
        if not ids:
            raise RuntimeError("no track rows")
        for _ in range(args.lists):
            played = rng.sample(ids, min(args.plays - 1, len(ids)))
            lists.append((f"HISTORY {len(lists) + 1:03d}", [*played, played[0]]))
        plant_pdb(args.db, lists)
    elif args.command == "grow":
        if not lists:
            raise RuntimeError("no list")
        lists[-1][1].extend(rng.choices(ids, k=args.plays))
        plant_pdb(args.db, lists)
    return {"tracks": len(ids), "lists": [{"name": n, "track_ids": t} for n, t in lists]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("command", choices=("dump", "inject", "grow"))
    ap.add_argument("db", type=Path)
    ap.add_argument("--lists", type=int, default=3)
    ap.add_argument("--plays", type=int, default=8, help="plays per list, one of them a replay")
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    if args.db.suffix.lower() == ".pdb":
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        json.dump(_pdb_command(args), sys.stdout, indent=1, ensure_ascii=False)
        print()
        return 0
    db = CipherDb(args.db)
    try:
        if args.command == "inject":
            result = inject(db, args.lists, args.plays, args.seed)
        elif args.command == "grow":
            result = grow(db, args.plays, args.seed)
        else:
            result = dump(db)
    finally:
        db.close()
    json.dump(result, sys.stdout, indent=1, ensure_ascii=False)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
