"""XML Cleaner: what the report finds, and what the clean copy holds."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from app.xml_cleaner import audio_twins, defects, files, source, writer
from app.xml_cleaner.defects import Report
from app.xml_cleaner.source import Source, XmlIndex, XmlSourceError, read_index
from app.xml_cleaner.writer import Choice, Choices
from app.xml_generator import location_for_path
from tests import xml_cleaner_fixture as fx

ALL = {kind: Choice() for kind in defects.SELECTABLE_KINDS}


def _scan(path: Path, *, audio: bool = True) -> tuple[Source, Report]:
    src = source.open_source(path, path.with_suffix(".work"))
    report = defects.analyse(src.index, src.repairs, files.Disk())
    if audio:
        audio_twins.find(
            report, cache_path=path.with_suffix(".db"), fingerprint_fn=fx.fake_fingerprint
        )
    return src, report


def _write(src: Source, report: Report, choices: Choices) -> tuple[Path, XmlIndex]:
    out = writer.decide(report, choices)
    copy = writer.write_copy(src, report, out, src.original.parent, src.original.stem)
    return copy, read_index(copy)


def _small(tmp_path: Path, tracks: str, nodes: str = "", entries: int | None = None) -> Path:
    n = tracks.count("<TRACK ") if entries is None else entries
    path = tmp_path / "small.xml"
    path.write_text(
        f'<DJ_PLAYLISTS Version="1.0.0"><COLLECTION Entries="{n}">\n{tracks}</COLLECTION>'
        f"<PLAYLISTS>{nodes}</PLAYLISTS></DJ_PLAYLISTS>",
        encoding="utf-8",
        newline="\n",
    )
    return path


@pytest.fixture
def audio_file(tmp_path: Path) -> Callable[[str], str]:
    def make(name: str) -> str:
        path = tmp_path / name
        path.write_bytes(name.encode())
        return location_for_path(str(path))

    return make


# ── report ────────────────────────────────────────────────────────────────────


def test_report_counts_every_defect(tmp_path: Path) -> None:
    _, report = _scan(fx.build(tmp_path))
    assert {k: report.count(k) for k in defects.KINDS} == fx.COUNTS
    assert report.fixable(defects.BLANK_TITLE) == 1  # the streaming track has no file name
    assert report.audio_note is None and report.audio_files == 2
    assert report.preselected == defects.SELECTABLE_KINDS - defects.OPTIONAL_KINDS
    dup = report.items[defects.DUPLICATE_ID][0]
    assert (dup.label, dup.before, dup.after) == ("B - Second & last", "5", "3")
    assert dup.note == 'ID 5 stays with "B - First" and its 1 playlist entries'
    twin = report.items[defects.TWIN_FILE][0]
    assert (twin.members, twin.keep) == ([0, 1], 1)  # two cue points beat nine plays


def test_missing_files_are_not_preselected_when_most_are_gone(tmp_path: Path) -> None:
    gone = "".join(
        f'<TRACK TrackID="{i}" Name="{i}" Location="{location_for_path(str(tmp_path / "x" / str(i)))}"/>\n'
        for i in range(1, 4)
    )
    _, report = _scan(_small(tmp_path, gone), audio=False)
    assert report.count(defects.MISSING_FILE) == 3
    assert defects.MISSING_FILE not in report.preselected


@pytest.mark.parametrize(
    ("name", "raw", "want"),
    [
        ("BitRate", "320", None),
        ("BitRate", "", None),
        ("BitRate", "320.0", "320"),
        ("BitRate", "320 kbps", "320"),
        ("TrackNumber", "3/12", "3"),
        ("Year", "2023-05-01", "2023"),
        ("Year", "unknown", "0"),
        ("Rating", "255", None),
        ("Rating", "5", "255"),
        ("Rating", "0", None),
        ("AverageBpm", "128,50", "128.50"),
        ("AverageBpm", "128.00", None),
        ("TotalTime", "3:45", "225"),
        ("TotalTime", "225.0", None),
    ],
)
def test_numbers(name: str, raw: str, want: str | None) -> None:
    assert defects.clean_number(name, raw) == want


@pytest.mark.parametrize(
    ("location", "state", "fixed"),
    [
        ("", files.NO_PATH, False),
        ("file://localhost/", files.NO_PATH, False),
        ("file://localhost/soundcloud:tracks:1", files.STREAM, False),
        ("{there}", files.OK, False),
        ("{raw}", files.OK, True),  # blanks and umlauts not encoded
        ("{bare}", files.OK, True),  # no file://localhost/ in front
        ("{percent}", files.OK, True),  # a "%" of the file name written as it is
    ],
)
def test_locations(
    tmp_path: Path,
    audio_file: Callable[[str], str],
    location: str,
    state: str,
    fixed: bool,
) -> None:
    there = audio_file("Ä b #1, (x).mp3")
    percent = audio_file("100%25 x.mp3")  # on disk really named "100%25 x.mp3"
    path = str(tmp_path / "Ä b #1, (x).mp3").replace("\\", "/")
    ref = files.look_up(
        location.format(
            there=there,
            raw=there.replace("%C3%84", "Ä").replace("%20", " "),
            bare=path,
            percent=percent.replace("%2525", "%25").replace("%20", " "),
        ),
        files.Disk(),
    )
    assert ref.state == state
    assert ref.fixed_location == ((percent if "percent" in location else there) if fixed else None)


def test_network_shares_are_never_contacted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Looking at ``//server/share`` would send the Windows login to that server."""
    disk = files.Disk()
    monkeypatch.setattr(files.os, "stat", lambda p: pytest.fail(f"stat {p}"))
    monkeypatch.setattr(files.os.path, "isdir", lambda p: pytest.fail(f"isdir {p}"))
    for location in ("file://localhost//nas/m/a b.mp3", "file://nas/m/a.mp3", "//nas/m/a.mp3"):
        ref = files.look_up(location, disk)
        assert (ref.state, ref.volume) == (files.OFFLINE, files.NETWORK)
    assert ref.fixed_location == "file://localhost//nas/m/a.mp3"


# ── clean copy ────────────────────────────────────────────────────────────────


def test_all_fixes_leave_no_fixable_defect_and_the_original_untouched(tmp_path: Path) -> None:
    path = fx.build(tmp_path)
    before = path.read_bytes()
    src, report = _scan(path)

    copy, index = _write(src, report, ALL)

    assert path.read_bytes() == before
    assert copy == tmp_path / "lib-clean.xml"
    left = writer.remaining(report, ALL, copy, files.Disk())
    assert {k: v["after_fixable"] for k, v in left.items()} == dict.fromkeys(left, 0)
    assert left.keys() == defects.SELECTABLE_KINDS | {defects.ILLEGAL_CHAR}
    assert left[defects.BLANK_TITLE]["after"] == 1

    by_id = {t.attrs["TrackID"]: t.attrs for t in index.tracks}
    assert list(by_id) == ["2", "5", "3", "4", "6", "9", "10", "11", "13", "14", "15"]
    assert index.collections[0].entries == "11"
    assert by_id["2"]["PlayCount"] == "9"  # only the removed twin had plays
    assert by_id["2"]["Comments"] == " /* peak */"
    assert by_id["3"]["Name"] == "Second & last"
    wanted = {"TotalTime": "225", "Year": "2023", "BitRate": "320", "Rating": "204"}
    assert {k: by_id["6"][k] for k in wanted} == wanted
    assert by_id["9"]["Location"].endswith("%C3%9Cber%20Nacht.mp3")
    assert by_id["10"]["Name"] == "Real Title"
    assert (by_id["11"]["Name"], by_id["11"]["Artist"]) == ("Padded title", "G")
    assert by_id["11"]["Comments"] == " keep me"

    twin, numbers = index.tracks[0], index.tracks[4]
    assert [(c.num, c.pos) for c in twin.cues] == [("0", 10.001), ("1", 60.0)]
    assert (numbers.tempos, numbers.cues, numbers.bad_children) == (1, [], [])

    root, first, second = index.nodes
    assert root.attrs["Count"] == "2"
    assert (first.attrs["Name"], first.attrs["Entries"]) == ("Set one", "4")
    assert [e.key for e in first.entries] == ["2", "5", "4", "11"]
    assert [e.key for e in second.entries] == [
        by_id["2"]["Location"],
        by_id["9"]["Location"],
        by_id["13"]["Location"],
    ]


def test_summary_is_the_copy(tmp_path: Path) -> None:
    src, report = _scan(fx.build(tmp_path))
    numbers = writer.summary(report, writer.decide(report, ALL))
    _, index = _write(src, report, ALL)
    assert numbers["tracks_before"] == 15 and numbers["tracks_after"] == len(index.tracks) == 11
    assert (numbers["missing_removed"], numbers["twins_merged"]) == (2, 2)
    assert numbers["playlists_after"] == sum(n.attrs["Type"] == "1" for n in index.nodes) == 2
    assert numbers["entries_after"] == sum(len(n.entries) for n in index.nodes) == 7


def test_nothing_picked_keeps_every_byte(tmp_path: Path) -> None:
    path = fx.build(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"\x02", b""))
    src, report = _scan(path, audio=False)
    copy, _ = _write(src, report, {})
    assert copy.read_bytes() == path.read_bytes()


def test_one_fix_changes_one_value(tmp_path: Path) -> None:
    path = fx.build(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"\x02", b""))
    src, report = _scan(path, audio=False)
    copy, _ = _write(src, report, {defects.DUPLICATE_ID: Choice()})
    old = b'TrackID="5" Name="Second'
    assert copy.read_bytes() == path.read_bytes().replace(old, b'TrackID="3" Name="Second')


def test_excluded_rows_stay(tmp_path: Path) -> None:
    src, report = _scan(fx.build(tmp_path), audio=False)
    choices = {defects.MISSING_FILE: Choice({0}), defects.PADDED_TEXT: Choice({1, 2})}
    copy, index = _write(src, report, choices)
    assert [t.attrs["Name"] for t in index.tracks[6:8]] == ["Gone", "Night"]
    assert index.tracks[9].attrs["Name"] == "Padded title"
    assert index.tracks[9].attrs["Artist"] == "G\xa0"
    assert index.nodes[1].attrs["Name"] == " Set  one"
    left = writer.remaining(report, choices, copy, files.Disk())
    assert (left[defects.MISSING_FILE]["after"], left[defects.MISSING_FILE]["left_out"]) == (1, 1)


def test_user_decides_which_twin_stays(tmp_path: Path) -> None:
    src, report = _scan(fx.build(tmp_path))
    _, index = _write(
        src,
        report,
        {defects.TWIN_FILE: Choice(keep={0: 0}), defects.TWIN_AUDIO: Choice(keep={0: 11})},
    )
    first = index.tracks[0]
    assert (first.attrs["TrackID"], first.attrs["Genre"]) == ("1", "Techno")
    # Slot 0 is the same point, slot 1 was free, the beat grid comes along.
    assert [(c.num, c.pos) for c in first.cues] == [("0", 10.0), ("1", 60.0)]
    assert first.tempos == 1
    names = [t.attrs.get("Location", "").rsplit("/", 1)[-1] for t in index.tracks]
    assert "Deep%20Space.mp3" in names and "Deep%20Space.flac" not in names


def test_twin_cue_points_move_without_replacing_any(
    tmp_path: Path, audio_file: Callable[[str], str]
) -> None:
    loc = audio_file("a.mp3")

    def mark(num: int, pos: float) -> str:
        return f'<POSITION_MARK Name="{num}" Type="0" Start="{pos}" Num="{num}"/>'

    memory = "".join(mark(-1, 100 + i) for i in range(9))
    path = _small(
        tmp_path,
        f'<TRACK TrackID="1" Name="x" Location="{loc}">{mark(0, 1)}{memory}</TRACK>\n'
        f'<TRACK TrackID="2" Name="x" Location="{loc}">{mark(0, 2)}{mark(1, 3)}{mark(0, 1)}'
        f"{mark(-1, 100)}{mark(-1, 50)}</TRACK>\n",
    )
    src, report = _scan(path, audio=False)
    out = writer.decide(report, {defects.TWIN_FILE: Choice()})
    copy = writer.write_copy(src, report, out, tmp_path, "cues")
    cues = [(c.num, c.pos) for c in read_index(copy).tracks[0].cues]
    # Slot 0 is taken: second 2 becomes the tenth memory cue, second 50 finds no room.
    assert cues[0] == ("0", 1.0) and cues[-2:] == [("-1", 2.0), ("1", 3.0)]
    assert len(cues) == 12 and out.cues_left_out == 1


def test_self_closing_twin_is_opened_for_cues(
    tmp_path: Path, audio_file: Callable[[str], str]
) -> None:
    loc = audio_file("a.mp3")
    path = _small(
        tmp_path,
        f'  <TRACK TrackID="1" Name="x" Location="{loc}" />\n'
        f'  <TRACK TrackID="2" Name="y" Location="{loc}">\n'
        '    <TEMPO Inizio="0.1" Bpm="128.00" Metro="4/4" Battito="1"/>\n'
        '    <TEMPO Inizio="9.1" Bpm="129.00" Metro="4/4" Battito="1"/>\n'
        '    <POSITION_MARK Name="a" Type="0" Start="1.5" Num="-1"/>\n  </TRACK>\n',
    )
    src, report = _scan(path, audio=False)
    copy, _ = _write(src, report, {defects.TWIN_FILE: Choice(keep={0: 0})})
    assert (
        f'<COLLECTION Entries="1">\n  <TRACK TrackID="1" Name="x" Location="{loc}">\n'
        '    <TEMPO Inizio="0.1" Bpm="128.00" Metro="4/4" Battito="1"/>\n'
        '    <TEMPO Inizio="9.1" Bpm="129.00" Metro="4/4" Battito="1"/>\n'
        '    <POSITION_MARK Name="a" Type="0" Start="1.5" Num="-1"/>\n  </TRACK>\n</COLLECTION>'
    ) in copy.read_text(encoding="utf-8")


def test_moved_entry_never_lands_on_another_track(
    tmp_path: Path, audio_file: Callable[[str], str]
) -> None:
    """The twin that stays shares its TrackID with a stranger: it gets its own."""
    a, b = audio_file("a.mp3"), audio_file("b.mp3")
    cue = '<POSITION_MARK Name="" Type="0" Start="1" Num="0"/>'
    path = _small(
        tmp_path,
        f'<TRACK TrackID="7" Name="stranger" Location="{b}"/>\n'
        f'<TRACK TrackID="7" Name="stays" Location="{a}">{cue}</TRACK>\n'
        f'<TRACK TrackID="8" Name="goes" Location="{a}"/>\n',
        '<NODE Type="1" Name="P" KeyType="0" Entries="2"><TRACK Key="8"/><TRACK Key="7"/></NODE>',
    )
    src, report = _scan(path, audio=False)
    _, index = _write(src, report, {defects.TWIN_FILE: Choice()})
    ids = {t.attrs["TrackID"]: t.attrs["Name"] for t in index.tracks}
    assert [ids[e.key] for e in index.nodes[0].entries] == ["stays", "stranger"]


def test_two_spellings_of_a_path_become_one_playlist_entry(
    tmp_path: Path, audio_file: Callable[[str], str]
) -> None:
    good = audio_file("a b.mp3")
    raw = good.replace("%20", " ")
    path = _small(
        tmp_path,
        f'<TRACK TrackID="1" Name="x" Location="{good}"/>\n'
        f'<TRACK TrackID="2" Name="x" Location="{raw}"/>\n',
        f'<NODE Type="1" Name="P" KeyType="1" Entries="2"><TRACK Key="{good}"/>'
        f'<TRACK Key="{raw}"/></NODE>',
    )
    src, report = _scan(path, audio=False)
    picks = {defects.BAD_PATH: Choice(), defects.REPEATED_ENTRY: Choice()}
    copy, index = _write(src, report, picks)
    assert [e.key for e in index.nodes[0].entries] == [good]
    left = writer.remaining(report, picks, copy, files.Disk())
    assert left[defects.REPEATED_ENTRY]["after"] == 0


# ── failures leave nothing behind ─────────────────────────────────────────────


def _leftovers(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in tmp_path.iterdir() if "-clean" in p.name)


def test_copy_never_replaces_a_file(tmp_path: Path) -> None:
    path = fx.build(tmp_path)
    (tmp_path / "lib-clean.xml").write_text("mine")
    src, report = _scan(path, audio=False)
    copy, _ = _write(src, report, {})
    assert copy.name == "lib-clean-2.xml"
    src, report = _scan(copy, audio=False)
    again, _ = _write(src, report, {})
    assert again.name == "lib-clean-3.xml"
    assert (tmp_path / "lib-clean.xml").read_text() == "mine"


@pytest.mark.parametrize("change", ["longer", "same size"])
def test_original_changed_since_the_scan(tmp_path: Path, change: str) -> None:
    path = fx.build(tmp_path)
    path.write_bytes(path.read_bytes().replace(b"\x02", b""))
    src, report = _scan(path, audio=False)
    data = path.read_bytes()
    path.write_bytes(data + b" " if change == "longer" else data.replace(b"First", b"Other"))
    with pytest.raises(XmlSourceError):
        _write(src, report, {defects.DUPLICATE_ID: Choice()})
    assert _leftovers(tmp_path) == []


def test_copy_that_reads_back_wrong_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, report = _scan(fx.build(tmp_path), audio=False)
    real = writer.rewrite_tag
    monkeypatch.setattr(
        writer, "rewrite_tag", lambda raw, old, new: real(raw, old, new).replace(b"225", b"226")
    )
    with pytest.raises(XmlSourceError, match="did not read back as planned"):
        _write(src, report, ALL)
    assert _leftovers(tmp_path) == []


def test_cancel_leaves_nothing(tmp_path: Path) -> None:
    src, report = _scan(fx.build(tmp_path), audio=False)
    with pytest.raises(source.Cancelled):
        writer.write_copy(
            src, report, writer.decide(report, {}), tmp_path, "lib", cancelled=lambda: True
        )
    assert _leftovers(tmp_path) == []


def test_audio_comparison_reports_a_missing_decoder(tmp_path: Path) -> None:
    def broken(path: str, tracker: object = None) -> None:
        raise OSError("no decoder")

    path = fx.build(tmp_path)
    src = source.open_source(path, path.with_suffix(".work"))
    report = defects.analyse(src.index, src.repairs, files.Disk())
    audio_twins.find(report, cache_path=tmp_path / "fp.db", fingerprint_fn=broken)
    assert report.items[defects.TWIN_AUDIO] == []
    assert report.audio_note == "2 of 2 files could not be decoded"
