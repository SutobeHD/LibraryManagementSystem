"""XML Cleaner: random libraries with random picks, compared file by file with the copy."""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from app.xml_cleaner import defects, files, source, writer
from app.xml_cleaner.defects import Report
from app.xml_cleaner.writer import Choice, Choices
from app.xml_generator import location_for_path

DEAD = "dead entry"
IDS = ("1", "1", "2", "3", "4", "abc", "02", "")
KEYS = (*(str(n) for n in range(1, 9)), "abc", "02", "")
NUMBERS = ("", "320", "320 kbps", "ca. 320", "1.000")


def _library(rng: random.Random, folder: Path) -> Path:
    there = [str(folder / f"f {n}.mp3") for n in range(4)]
    for path in there:
        Path(path).touch()
    good = [location_for_path(p) for p in [*there, str(folder / "gone.mp3")]]
    spelled = [*good, *(g.replace("%20", " ") for g in good), ""]
    rows, used = [], []
    for n in range(rng.randint(1, 7)):
        used.append(rng.choice(spelled))
        inner = "".join(
            f'<POSITION_MARK Name="" Type="0" Start="{rng.randint(1, 4)}" Num="{num}"/>'
            for num in rng.sample((-1, 0, 1), rng.randint(0, 2))
        )
        if rng.random() < 0.3:
            inner = f'<TEMPO Inizio="0" Bpm="{rng.choice(("128", "nan"))}" Battito="1"/>{inner}'
        rows.append(
            f'<TRACK TrackID="{rng.choice(IDS)}" Name="{rng.choice(("x", " y", ""))}"'
            f' Comments="row {n}" BitRate="{rng.choice(NUMBERS)}" Location="{used[-1]}">'
            f"{inner}</TRACK>\n"
        )
    lists = ""
    for n in range(rng.randint(1, 3)):
        kind = rng.choice("001")
        pool = KEYS if kind == "0" else (*used, good[-1], "file://localhost/nowhere")
        keys = [rng.choice(pool) for _ in range(rng.randint(0, 6))]
        entries = "".join(f'<TRACK Key="{k}"/>' for k in keys)
        lists += f'<NODE Type="1" Name="{n}" KeyType="{kind}" Entries="9">{entries}</NODE>'
    path = folder / "lib.xml"
    path.write_text(
        f'<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="1">{"".join(rows)}</COLLECTION>'
        f"<PLAYLISTS>{lists}</PLAYLISTS></DJ_PLAYLISTS>",
        encoding="utf-8",
    )
    return path


def _picks(rng: random.Random, report: Report) -> Choices:
    picks: Choices = {}
    for kind in sorted(defects.SELECTABLE_KINDS):
        if rng.random() < 0.6:
            rows = report.items[kind]
            picks[kind] = Choice(
                exclude={n for n in range(len(rows)) if rng.random() < 0.2},
                keep={n: rng.choice(i.members) for n, i in enumerate(rows) if i.members},
            )
    return picks


def _playlists(report: Report, same: dict[str, str]) -> dict[str, list[str]]:
    """Per playlist the file behind every entry (its row for a track without a file)."""

    def behind(node: source.Node, key: str) -> str:
        i = report.track_of(node, key)
        if i is None:
            return DEAD
        path = files.path_key(report.files[i].path)
        return same.get(path, path) or report.index.tracks[i].attrs["Comments"]

    return {n.attrs["Name"]: [behind(n, e.key) for e in n.entries] for n in report.index.nodes}


def check_random_library(seed: int, folder: Path) -> None:
    rng = random.Random(seed)
    src = source.open_source(_library(rng, folder), folder / "work.xml")
    disk = files.Disk()
    report = defects.analyse(src.index, src.repairs, disk)
    first = {files.path_key(f.path): i for i, f in enumerate(report.files) if f.state == files.OK}
    same: dict[str, str] = {}
    if len(first) > 1 and rng.random() < 0.5:
        a, b = rng.sample(sorted(first), 2)
        report.items[defects.TWIN_AUDIO].append(defects.twin_item(report, [first[a], first[b]], ""))
        same = {a: b}
    picks = _picks(rng, report)
    out = writer.decide(report, picks)
    copy = writer.write_copy(src, report, out, folder, "lib")
    again = defects.analyse(source.read_index(copy), source.Repairs(), disk)

    if defects.TWIN_AUDIO not in picks:
        same = {}
    before, after = _playlists(report, same), _playlists(again, same)
    dropped = {
        files.path_key(report.files[i].path) or report.index.tracks[i].attrs["Comments"]
        for i in out.missing
    }
    for name, was in before.items():
        if name not in after:  # an emptied playlist may go
            assert defects.EMPTY_PLAYLIST in picks
            assert defects.DEAD_ENTRY in picks or DEAD not in was
            assert set(was) <= dropped | {DEAD}
            continue
        now = after[name]
        rest = iter(was)
        assert all(entry in rest for entry in now), f"{name}: {was} -> {now}"
        if defects.DEAD_ENTRY not in picks:
            assert now.count(DEAD) == was.count(DEAD)
        assert set(was) - set(now) <= dropped | {DEAD}

    # The numbers the user reads are those of the copy.
    numbers = writer.summary(report, out)
    assert numbers["tracks_after"] == len(again.index.tracks)
    assert numbers["entries_after"] == sum(len(n.entries) for n in again.index.nodes)
    old = {t.attrs["Comments"]: t for t in report.index.tracks}
    pairs = [(old[t.attrs["Comments"]], t) for t in again.index.tracks]
    assert numbers["cues_taken_over"] == sum(len(new.cues) - len(was.cues) for was, new in pairs)
    assert numbers["grids_taken_over"] == sum(
        not was.tempos and new.tempos > 0 for was, new in pairs
    )


@pytest.mark.parametrize("seed", range(150))
def test_every_entry_keeps_its_file(tmp_path: Path, seed: int) -> None:
    check_random_library(seed, tmp_path)
