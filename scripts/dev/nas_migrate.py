"""Move the music library onto the NAS layout: plan, copy + verify, quality scan.

Nothing here writes to the live master.db or touches the source files. Steps:

    python scripts/dev/nas_migrate.py plan   --db <master.db copy> --work <dir>
    python scripts/dev/nas_migrate.py copy   --work <dir> [--workers 4]
    python scripts/dev/nas_migrate.py scan   --work <dir> [--workers 3]   (needs the app venv)
    python scripts/dev/nas_migrate.py report --work <dir>
    python scripts/dev/nas_migrate.py index  --work <dir>
    python scripts/dev/nas_migrate.py switch --work <dir> --db <master.db copy> [--limit 20 | --undo]

Layout (root = N:/Music/DJ): Tracks/<Artist>/<Artist> - <Title>.<ext> for
Rekordbox rows, Inbox/Manual/<old relative path> for audio Rekordbox does not
know. ``plan.jsonl`` in the work dir is the single source for the later steps.
"""

from __future__ import annotations

import argparse
import collections
import csv
import hashlib
import json
import os
import re
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PureWindowsPath

AUDIO_EXTS = {".mp3", ".wav", ".flac", ".aiff", ".aif", ".m4a", ".ogg", ".aac", ".opus", ".wma"}
RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
MAX_PATH = 240
CHUNK = 4 * 1024 * 1024
#: Rekordbox's own material; it expects these where they are.
KEEP_DIRS = ("pioneerdj",)


def clean(name: str, maxlen: int) -> str:
    s = unicodedata.normalize("NFC", name)
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    if s.upper().split(".")[0] in RESERVED:
        s = "_" + s
    return s[:maxlen].rstrip(" .") or "_"


def first_artist(artist: str) -> str:
    return re.split(r",\s+|\s+(?:feat\.?|ft\.?|x|&|vs\.?)\s+", artist, maxsplit=1, flags=re.I)[
        0
    ].strip()


def read_plan(work: Path) -> list[dict]:
    with (work / "plan.jsonl").open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


# ── plan ─────────────────────────────────────────────────────────────────────


def cmd_plan(args: argparse.Namespace) -> int:
    from pyrekordbox import Rekordbox6Database

    music = Path(args.music)
    db = Rekordbox6Database(path=args.db)
    entries: list[dict] = []
    known: set[str] = set()
    taken: dict[str, str] = {}
    artist_case: dict[str, str] = {}
    rows = sorted(db.get_content(), key=lambda c: int(c.ID))
    for c in rows:
        raw = c.FolderPath or ""
        e = {
            "id": str(c.ID),
            "uuid": c.UUID,
            "title": c.Title or "",
            "artist": c.ArtistName or "",
            "length": c.Length or 0,
            "bitrate": c.BitRate or 0,
            "sample_rate": c.SampleRate or 0,
            "src": raw,
        }
        if not re.match(r"^[A-Za-z]:[\\/]", raw):
            entries.append({**e, "kind": "stream"})
            continue
        src = Path(raw.replace("/", "\\"))
        e["src"] = str(src)
        known.add(os.path.normcase(str(src)))
        if not src.is_file():
            entries.append({**e, "kind": "missing"})
            continue
        e["size"] = src.stat().st_size
        rel = PureWindowsPath(str(src).lower())
        if any(k in rel.parts for k in KEEP_DIRS):
            entries.append({**e, "kind": "keep"})
            continue
        stem = src.stem
        artist = first_artist(e["artist"]) or (
            first_artist(stem.split(" - ")[0]) if " - " in stem else ""
        )
        folder = clean(artist, 60) if artist else "_Unknown Artist"
        folder = artist_case.setdefault(folder.lower(), folder)
        if " - " not in stem and e["artist"] and e["title"]:
            stem = f"{e['artist']} - {e['title']}"
        name = clean(stem, 150)
        ext = src.suffix.lower()
        dst = f"Tracks\\{folder}\\{name}{ext}"
        if dst.lower() in taken:
            dst = f"Tracks\\{folder}\\{clean(stem, 140)} [{c.ID}]{ext}"
        taken[dst.lower()] = e["id"]
        entries.append({**e, "kind": "track", "dst": dst})

    n = 0
    for dirpath, _dirs, files in os.walk(music):
        for f in files:
            p = Path(dirpath) / f
            if p.suffix.lower() not in AUDIO_EXTS or os.path.normcase(str(p)) in known:
                continue
            rel = p.relative_to(music)
            if any(k in [x.lower() for x in rel.parts] for k in KEEP_DIRS):
                continue
            n += 1
            dst = "Inbox\\Manual\\" + "\\".join(clean(x, 150) for x in rel.parts)
            if dst.lower() in taken:
                dst = dst[: -len(p.suffix)] + f" [x{n}]" + p.suffix
            taken[dst.lower()] = f"x{n}"
            entries.append(
                {
                    "kind": "extra",
                    "id": f"x{n}",
                    "src": str(p),
                    "dst": dst,
                    "size": p.stat().st_size,
                    "title": p.stem,
                    "artist": "",
                    "length": 0,
                    "bitrate": 0,
                    "sample_rate": 0,
                }
            )

    root_len = len(args.root.rstrip("\\/")) + 1
    for e in entries:
        if "dst" in e and root_len + len(e["dst"]) > MAX_PATH:
            e["too_long"] = root_len + len(e["dst"])
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    with (work / "plan.jsonl").open("w", encoding="utf-8") as fh:
        for e in entries:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    kinds = collections.Counter(e["kind"] for e in entries)
    size = collections.Counter()
    for e in entries:
        size[e["kind"]] += e.get("size", 0)
    print("entries", dict(kinds))
    print("GB", {k: round(v / 1e9, 1) for k, v in size.items()})
    print(
        "artist folders",
        len({e["dst"].split("\\")[1].lower() for e in entries if e["kind"] == "track"}),
    )
    print(
        "renamed for collision",
        sum(1 for e in entries if re.search(r" \[x?\d+\]\.\w+$", e.get("dst", ""))),
    )
    print("too long", sum(1 for e in entries if e.get("too_long")))
    print(
        "unknown artist", sum(1 for e in entries if e.get("dst", "").startswith("Tracks\\_Unknown"))
    )
    top = collections.Counter(
        PureWindowsPath(e["src"]).relative_to(music).parts[0]
        for e in entries
        if e["kind"] == "extra"
    )
    print("extra by top folder", top.most_common(15))
    return 0


# ── copy ─────────────────────────────────────────────────────────────────────


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def cmd_copy(args: argparse.Namespace) -> int:
    work, root = Path(args.work), Path(args.root)
    kinds = args.kinds.split(",")
    todo = [
        e for e in read_plan(work) if e["kind"] in kinds and "dst" in e and not e.get("too_long")
    ]
    todo = todo[: args.limit] if args.limit else todo
    journal = work / "copied.jsonl"
    done: dict[str, dict] = {}
    if journal.exists():
        with journal.open(encoding="utf-8") as fh:
            for line in fh:
                j = json.loads(line)
                if j.get("ok"):
                    done[j["id"]] = j
    lock = threading.Lock()
    stats = collections.Counter()
    t0 = time.monotonic()
    out = journal.open("a", encoding="utf-8")

    def one(e: dict) -> None:
        src, dst = Path(e["src"]), root / e["dst"]
        rec: dict = {"id": e["id"], "src": e["src"], "dst": e["dst"]}
        try:
            prev = done.get(e["id"])
            if prev and dst.is_file() and dst.stat().st_size == prev["size"]:
                with lock:
                    stats["skipped"] += 1
                return
            st = src.stat()
            dst.parent.mkdir(parents=True, exist_ok=True)
            part = dst.with_name(dst.name + ".part")
            h = hashlib.sha256()
            with src.open("rb") as fi, part.open("wb") as fo:
                while chunk := fi.read(CHUNK):
                    h.update(chunk)
                    fo.write(chunk)
            if _sha(part) != h.hexdigest():
                part.unlink(missing_ok=True)
                raise OSError("hash mismatch after copy")
            os.replace(part, dst)
            os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
            rec.update(ok=True, size=st.st_size, sha256=h.hexdigest(), mtime_ns=st.st_mtime_ns)
            key = "copied"
        except OSError as exc:
            rec.update(ok=False, error=f"{type(exc).__name__}: {exc}")
            key = "failed"
        with lock:
            stats[key] += 1
            stats["bytes"] += rec.get("size", 0)
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            n = stats["copied"] + stats["failed"] + stats["skipped"]
            if n % 100 == 0:
                el = time.monotonic() - t0
                (work / "copy.status").write_text(
                    f"{n}/{len(todo)} copied={stats['copied']} skipped={stats['skipped']} "
                    f"failed={stats['failed']} GB={stats['bytes'] / 1e9:.1f} "
                    f"MB/s={stats['bytes'] / 1e6 / max(el, 1):.0f} min={el / 60:.0f}\n"
                )

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(one, todo))
    out.close()
    el = time.monotonic() - t0
    line = (
        f"DONE {len(todo)} copied={stats['copied']} skipped={stats['skipped']} "
        f"failed={stats['failed']} GB={stats['bytes'] / 1e9:.1f} min={el / 60:.0f}\n"
    )
    (work / "copy.status").write_text(line)
    print(line)
    return 1 if stats["failed"] else 0


# ── quality scan (app engine) ────────────────────────────────────────────────


def _tracks(work: Path, kinds: str = "track,extra,keep", limit: int = 0) -> list[dict]:
    rows = [
        {
            "ID": e["id"],
            "path": e["src"],
            "Title": e["title"],
            "Artist": e["artist"],
            "TotalTime": e["length"],
            "Bitrate": e["bitrate"],
            "SampleRate": e["sample_rate"],
        }
        for e in read_plan(work)
        if e["kind"] in kinds.split(",")
    ]
    return rows[:limit] if limit else rows


def _engine(work: Path):
    os.environ["LMS_QUALITY_DB"] = str(work / "quality_audit.db")
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from app.quality_audit import scanner

    return scanner


def cmd_scan(args: argparse.Namespace) -> int:
    work = Path(args.work)
    scanner = _engine(work)
    jobs = scanner.scan_jobs(_tracks(work, args.kinds, args.limit), only_unmeasured=True)
    print("jobs", len(jobs), flush=True)
    qs = scanner.QualityScanner()
    qs.start(jobs, workers=args.workers)
    t0 = time.monotonic()
    while not qs.wait(timeout=60):
        st = qs.status()
        (work / "scan.status").write_text(
            f"min={(time.monotonic() - t0) / 60:.0f} "
            + json.dumps({k: v for k, v in st.items() if not isinstance(v, (list, dict))})
            + "\n"
        )
    st = qs.status()
    line = "DONE " + json.dumps({k: v for k, v in st.items() if not isinstance(v, (list, dict))})
    (work / "scan.status").write_text(line + "\n")
    print(line)
    return 0


def marks(r: dict) -> list[str]:
    """The three user-facing markings for one measured report row."""
    out: list[str] = []
    codes = set(r.get("codes") or [])
    flags = set(r.get("flags") or [])
    cut = r.get("cutoff_hz")
    if r.get("tier") == "D":
        out.append("NICHT AUF ANLAGE")
    elif r.get("tier") == "C":
        out.append("NUR IM NOTFALL")
    if "truncated" in codes:
        out.append("ABGESCHNITTEN")
    if cut is not None and r.get("hard_edge") and cut < 19000:
        out.append("CUTOFF STARK" if cut <= 17000 else "CUTOFF")
    odd = sorted(flags & {"check", "clipped", "defect", "upsampled"})
    if odd or (codes - {"hard_edge", "boundary", "truncated"}):
        out.append("AUFFAELLIG")
    return out


def cmd_report(args: argparse.Namespace) -> int:
    work = Path(args.work)
    scanner = _engine(work)
    rows = scanner.build_report(_tracks(work))["rows"]
    plan = {e["id"]: e for e in read_plan(work)}
    rank = {"A": 0, "B": 1, "C": 2, "D": 3}
    cols = ["markierung", "tier", "flags", "artist", "title", "ext", "codec", "kbps",
            "cutoff_hz", "gruende", "in_rekordbox", "neu", "alt"]  # fmt: skip
    table: list[dict] = []
    stats: dict[str, collections.Counter] = {
        "rb": collections.Counter(),
        "extra": collections.Counter(),
    }
    for r in rows:
        p = plan.get(r["id"], {})
        grp = "extra" if p.get("kind") == "extra" else "rb"
        if not r.get("measured"):
            stats[grp]["nicht messbar"] += 1
            m = ["NICHT MESSBAR"]
        else:
            m = marks(r)
            stats[grp]["gemessen"] += 1
            stats[grp]["Tier " + str(r.get("tier"))] += 1
            for x in m:
                stats[grp][x] += 1
            for f in r.get("flags") or []:
                stats[grp]["flag " + f] += 1
        why = [*(r.get("paper_reasons") or []), *(str(x) for x in r.get("reasons") or [])]
        if r.get("action_reason"):
            why.append(r["action_reason"])
        table.append({
            "markierung": ", ".join(m), "tier": r.get("tier") or "", "flags": ",".join(r.get("flags") or []),
            "artist": r.get("artist") or "", "title": r.get("title") or "", "ext": r.get("ext") or "",
            "codec": r.get("codec") or "", "kbps": r.get("kbps") or "", "cutoff_hz": r.get("cutoff_hz") or "",
            "gruende": " | ".join(why), "in_rekordbox": "nein" if grp == "extra" else "ja",
            "neu": p.get("dst", ""), "alt": p.get("src", ""), "id": r["id"],
        })  # fmt: skip
    table.sort(
        key=lambda t: (t["in_rekordbox"] == "nein", -rank.get(t["tier"], 0), t["artist"].lower())
    )
    for name, keep in (
        ("quality_report.csv", lambda t: True),
        ("quality_marked.csv", lambda t: t["markierung"]),
    ):
        with (work / name).open("w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(cols)
            w.writerows([t[c] for c in cols] for t in table if keep(t))
    (work / "quality_marks.json").write_text(
        json.dumps(
            {t["id"]: t["markierung"] for t in table if t["markierung"]}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    for grp, c in stats.items():
        print(grp, json.dumps(dict(sorted(c.items())), ensure_ascii=False))
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    """Write library.json, the file index and the move journal into _library/."""
    work, lib = Path(args.work), Path(args.root) / "_library"
    done: dict[str, dict] = {}
    with (work / "copied.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            j = json.loads(line)
            if j.get("ok"):
                done[j["id"]] = j
    marks_file = work / "quality_marks.json"
    quality = json.loads(marks_file.read_text(encoding="utf-8")) if marks_file.exists() else {}
    (lib / "index").mkdir(parents=True, exist_ok=True)
    (lib / "migration").mkdir(parents=True, exist_ok=True)
    n = 0
    with (
        (lib / "index" / "tracks.jsonl").open("w", encoding="utf-8") as idx,
        (lib / "migration" / f"journal-{time.strftime('%Y-%m-%d')}.jsonl").open(
            "w", encoding="utf-8"
        ) as jr,
    ):
        for e in read_plan(work):
            j = done.get(e["id"])
            if not j:
                continue
            n += 1
            rec = {"path": e["dst"], "size": j["size"], "sha256": j["sha256"], "mtime_ns": j["mtime_ns"],
                   "rekordbox_id": e["id"] if e["kind"] == "track" else None, "uuid": e.get("uuid"),
                   "artist": e["artist"], "title": e["title"], "marks": quality.get(e["id"], "")}  # fmt: skip
            idx.write(json.dumps(rec, ensure_ascii=False) + "\n")
            jr.write(
                json.dumps(
                    {"old": e["src"], "new": e["dst"], "sha256": j["sha256"]}, ensure_ascii=False
                )
                + "\n"
            )
    (lib / "library.json").write_text(
        json.dumps({"layout": 1, "created": time.strftime("%Y-%m-%d"), "files": n,
                    "folders": ["Tracks", "Copies", "Inbox", "Recordings", "Removed", "_library"]}, indent=2),
        encoding="utf-8",
    )  # fmt: skip
    for d in ("Copies", "Inbox/SoundCloud", "Recordings", "Removed", "_library/backups/app"):
        (Path(args.root) / d).mkdir(parents=True, exist_ok=True)
    print("indexed", n)
    return 0


def cmd_switch(args: argparse.Namespace) -> int:
    """Point Rekordbox rows at their NAS copy (FolderPath + FileNameL), journaled, undoable.

    Works on a copy only: the live master.db is written by the app under db_lock().
    """
    import sqlalchemy as sa
    from pyrekordbox import Rekordbox6Database

    db_path = Path(args.db).resolve()
    live = Path(os.environ.get("APPDATA", "")) / "Pioneer" / "rekordbox" / "master.db"
    if os.path.normcase(db_path) == os.path.normcase(live.resolve()):
        print("refused: this is the live master.db - switch works on a copy")
        return 2
    journal = db_path.with_name("switch.jsonl")
    db = Rekordbox6Database(path=str(db_path))
    if args.undo:
        with journal.open(encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        for j in rows:
            c = db.get_content(ID=j["id"])
            c.FolderPath, c.FileNameL = j["old_path"], j["old_name"]
        db.commit()
        db.close()
        print("restored", len(rows))
        return 0
    work, root = Path(args.work), Path(args.root)
    done: dict[str, dict] = {}
    with (work / "copied.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            j = json.loads(line)
            if j.get("ok"):
                done[j["id"]] = j
    cues = dict(
        db.session.execute(
            sa.text("select ContentID, count(*) from djmdCue group by ContentID")
        ).all()
    )
    todo = [e for e in read_plan(work) if e["kind"] == "track" and e["id"] in done]
    if args.ids:
        wanted = set(args.ids.split(","))
        todo = [e for e in todo if e["id"] in wanted]
    elif args.limit:  # trial: spread over the formats, tracks with the most cues first
        by_ext: dict[str, list[dict]] = collections.defaultdict(list)
        for e in sorted(todo, key=lambda e: -cues.get(e["id"], 0)):
            by_ext[Path(e["dst"]).suffix.lower()].append(e)
        todo = []
        while len(todo) < args.limit and any(by_ext.values()):
            for group in by_ext.values():
                if group and len(todo) < args.limit:
                    todo.append(group.pop(0))
    n = 0
    with journal.open("a", encoding="utf-8") as jr:
        for e in todo:
            target = root / e["dst"]
            c = db.get_content(ID=e["id"])
            if c is None or not target.is_file() or target.stat().st_size != done[e["id"]]["size"]:
                print("skipped", e["id"], e["dst"])
                continue
            new = PureWindowsPath(target).as_posix()
            if c.FolderPath == new:
                continue
            rec = {"id": e["id"], "old_path": c.FolderPath, "old_name": c.FileNameL,
                   "new_path": new, "new_name": target.name, "cues": cues.get(e["id"], 0)}  # fmt: skip
            jr.write(json.dumps(rec, ensure_ascii=False) + "\n")
            c.FolderPath, c.FileNameL = new, target.name
            n += 1
    db.commit()
    db.close()
    print("switched", n, "journal", journal)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["plan", "copy", "scan", "report", "index", "switch"])
    ap.add_argument("--work", required=True)
    ap.add_argument("--db")
    ap.add_argument("--music", default=str(Path.home() / "Music"))
    ap.add_argument("--root", default="N:\\Music\\DJ")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--kinds", default="track,extra,keep", help="plan kinds to handle")
    ap.add_argument("--ids", help="switch: comma-separated Rekordbox IDs")
    ap.add_argument("--undo", action="store_true", help="switch: restore the journaled paths")
    ap.add_argument("--limit", type=int, default=0, help="first N entries only (trial run)")
    args = ap.parse_args()
    return {
        "plan": cmd_plan,
        "copy": cmd_copy,
        "scan": cmd_scan,
        "report": cmd_report,
        "index": cmd_index,
        "switch": cmd_switch,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
