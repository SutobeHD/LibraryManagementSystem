"""XML Cleaner index: exact byte ranges, refused files, repaired characters."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from app.xml_cleaner import source
from app.xml_cleaner.source import XmlSourceError, element_end, open_source, read_index

HEAD = '<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<DJ_PLAYLISTS Version="1.0.0">\r\n'
# Wrapped tags, CRLF, a ">" and a "/>" inside values, multi-byte text: as Rekordbox writes it.
BODY = (
    '  <PRODUCT Name="rekordbox" Version="7.2.10" Company="AlphaTheta"/>\r\n'
    '  <COLLECTION Entries="3">\r\n'
    '    <TRACK TrackID="1" Name="Ümlaut > Ärger"\r\n'
    '           Artist="Ø" Comments="a /&gt; b" Location="file://localhost/C:/m/1.mp3">\r\n'
    '      <TEMPO Inizio="0.055" Bpm="154.00" Metro="4/4" Battito="1"/>\r\n'
    '      <POSITION_MARK Name="" Type="0" Start="63.591" Num="0" Red="80"/>\r\n'
    "    </TRACK>\r\n"
    '    <TRACK TrackID="2" Name="日本語" Location="file://localhost/C:/m/2.mp3"/>\r\n'
    '    <TRACK TrackID="3" Name="x" Comments=\'/>"\' Location="file://localhost/C:/m/3.mp3"/>\r\n'
    "  </COLLECTION>\r\n"
    "  <PLAYLISTS>\r\n"
    '    <NODE Type="0" Name="ROOT" Count="2"><NODE Name="Empty" Type="1" KeyType="0" Entries="0"/>'
    '<NODE Name="Set" Type="1" KeyType="0" Entries="2">\r\n'
    '        <TRACK Key="1"/><TRACK Key="2"></TRACK>\r\n'
    "      </NODE></NODE>\r\n"
    "  </PLAYLISTS>\r\n"
    "</DJ_PLAYLISTS>\r\n"
)


def _write(path: Path, text: str | bytes) -> Path:
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def test_every_range_is_the_element_it_names(tmp_path: Path) -> None:
    path = _write(tmp_path / "lib.xml", HEAD + BODY)
    raw = path.read_bytes()

    index = read_index(path)

    assert index.product == "rekordbox 7.2.10"
    assert index.sha256 == hashlib.sha256(raw).hexdigest()
    assert (index.collections[0].entries, index.collections[0].tracks) == ("3", 3)
    tracks = [raw[t.start : element_end(raw, t.start, t.raw_end)].decode() for t in index.tracks]
    assert [t[:19] for t in tracks] == [f'<TRACK TrackID="{i}" ' for i in (1, 2, 3)]
    assert tracks[0].endswith("</TRACK>") and "POSITION_MARK" in tracks[0]
    assert tracks[1].endswith('2.mp3"/>') and tracks[2].endswith('3.mp3"/>')
    assert index.tracks[0].attrs["Name"] == "Ümlaut > Ärger"
    assert index.tracks[0].tempos == 1
    [cue] = index.tracks[0].cues
    assert raw[cue.start : element_end(raw, cue.start, cue.raw_end)].endswith(b'Red="80"/>')

    root, empty, playlist = index.nodes
    assert root.children == [1, 2] and (empty.parent, playlist.parent) == (0, 0)
    # A self-closing node right before its parent's end tag must not swallow that tag.
    assert raw[empty.start : element_end(raw, empty.start, empty.raw_end)].endswith(b'="0"/>')
    assert raw[root.start : element_end(raw, root.start, root.raw_end)].endswith(b"</NODE></NODE>")
    entries = [raw[e.start : element_end(raw, e.start, e.raw_end)] for e in playlist.entries]
    assert entries == [b'<TRACK Key="1"/>', b'<TRACK Key="2"></TRACK>']


def test_utf8_bom_does_not_shift_offsets(tmp_path: Path) -> None:
    path = _write(tmp_path / "bom.xml", b"\xef\xbb\xbf" + (HEAD + BODY).encode())
    index = read_index(path)
    raw = path.read_bytes()
    assert all(raw[t.start : t.start + 6] == b"<TRACK" for t in index.tracks)


def test_numbers_no_reader_can_parse_are_marked(tmp_path: Path) -> None:
    body = (
        '<COLLECTION Entries="1"><TRACK TrackID="1">'
        '<TEMPO Inizio="" Bpm="128.00" Metro="4/4" Battito="1"/>'
        '<TEMPO Inizio="0.1" Bpm="128.00" Battito="2" Metro="4/4"/>'
        '<TEMPO Inizio="0.2" Bpm="abc" Battito="1" Metro="4/4"/>'
        '<TEMPO Inizio="0.3" Bpm="nan" Metro="4/4" Battito="1"/>'
        '<TEMPO Inizio="0.4" Bpm="-inf" Metro="4/4" Battito="1"/>'
        '<TEMPO Inizio="inf" Bpm="128.00" Battito="1" Metro="4/4"/>'
        '<POSITION_MARK Name="ok" Type="0" Start="1.5" Num="-1"/>'
        '<POSITION_MARK Name="x" Type="0" Start="1,5" Num="0"/>'
        '<POSITION_MARK Name="y" Type="0" Start="2" Num=""/>'
        "</TRACK></COLLECTION></DJ_PLAYLISTS>"
    )
    [track] = read_index(_write(tmp_path / "n.xml", HEAD + body)).tracks
    assert track.tempos == 6
    assert [c.pos for c in track.cues] == [1.5]
    assert [what for _, _, what in track.bad_children] == [
        'beat grid Inizio=""',
        'beat grid Bpm="abc"',
        'beat grid Bpm="nan"',
        'beat grid Bpm="-inf"',
        'beat grid Inizio="inf"',
        'cue point Start="1,5"',
        'cue point Num=""',
    ]


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"", "empty"),
        ((HEAD + BODY)[:700].encode(), "stops in the middle"),
        ((HEAD + BODY).split("  </COLLECTION>")[0].encode(), "stops in the middle"),
        (b"<html><body/></html>", "starts with <html>"),
        ((HEAD + "</DJ_PLAYLISTS>").encode(), "no COLLECTION"),
        ((HEAD + BODY + HEAD + BODY).encode(), "Two exports in one file"),
        (
            b'<!DOCTYPE x [<!ENTITY a "b">]><DJ_PLAYLISTS><COLLECTION/></DJ_PLAYLISTS>',
            "DOCTYPE",
        ),
        ((HEAD + "<COLLECTION><TRACK></COLLECTION></DJ_PLAYLISTS>").encode(), "mismatched tag"),
        (b'<?xml version="1.0" encoding="klingon"?><DJ_PLAYLISTS/>', "Unknown text encoding"),
    ],
    ids=["empty", "cut-tag", "cut-clean", "html", "no-coll", "two", "doctype", "tags", "enc"],
)
def test_unreadable_files_are_refused_with_a_reason(
    tmp_path: Path, data: bytes, reason: str
) -> None:
    path = _write(tmp_path / "bad.xml", data)
    with pytest.raises(XmlSourceError, match=reason):
        open_source(path, tmp_path / "work.xml")
    assert path.read_bytes() == data


def test_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(XmlSourceError, match="cannot be opened"):
        open_source(tmp_path / "nope.xml", tmp_path / "work.xml")


def test_clean_file_needs_no_work_file(tmp_path: Path) -> None:
    path = _write(tmp_path / "lib.xml", HEAD + BODY)
    src = open_source(path, tmp_path / "work.xml")
    assert src.repairs == source.Repairs() and src.index.path == path
    assert not (tmp_path / "work.xml").exists()


def test_illegal_characters_are_repaired_into_the_work_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control characters, bad references, a raw & and a Windows byte; across chunk borders."""
    monkeypatch.setattr(source, "CHUNK_BYTES", 7)
    bad = (
        (HEAD + BODY)
        .encode()
        .replace(b"a /&gt; b", b"R&B \x02x&#x1F;&#0; &amp; \xe9 &nbsp; &#233;")
    )
    path = _write(tmp_path / "bad.xml", bad)

    src = open_source(path, tmp_path / "work.xml")

    assert path.read_bytes() == bad
    assert src.index.path == tmp_path / "work.xml"
    assert src.original_sha256 == hashlib.sha256(bad).hexdigest()
    assert src.repairs == source.Repairs(control_chars=3, ampersands=2, bad_bytes=1)
    assert src.index.tracks[0].attrs["Comments"] == "R&B x & é &nbsp; é"
    assert src.index.tracks[1].attrs["Name"] == "日本語"


@pytest.mark.parametrize("codec", ["utf-16", "utf-16-le", "utf-16-be", "latin-1"])
def test_other_encodings_are_read_as_utf8(tmp_path: Path, codec: str) -> None:
    text = (
        (HEAD + BODY)
        .replace("日本語", "é")
        .replace("UTF-8", codec.replace("latin-1", "ISO-8859-1"))
    )
    src = open_source(_write(tmp_path / "x.xml", text.encode(codec)), tmp_path / "work.xml")
    assert [t.attrs["Name"] for t in src.index.tracks] == ["Ümlaut > Ärger", "é", "x"]
    assert (
        (tmp_path / "work.xml").read_bytes().startswith(b'<?xml version="1.0" encoding="UTF-8"?>')
    )


def test_utf8_file_labelled_utf16_is_read(tmp_path: Path) -> None:
    path = _write(tmp_path / "x.xml", (HEAD + BODY).replace("UTF-8", "utf-16"))
    assert len(open_source(path, tmp_path / "work.xml").index.tracks) == 3


def test_cancel_and_progress(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(source, "CHUNK_BYTES", 100)
    path = _write(tmp_path / "lib.xml", HEAD + BODY)
    size = path.stat().st_size
    seen: list[tuple[int, int]] = []
    read_index(path, progress=lambda done, total: seen.append((done, total)))
    assert seen[-1] == (size, size) and len(seen) > 5
    with pytest.raises(source.Cancelled):
        read_index(path, cancelled=lambda: True)
