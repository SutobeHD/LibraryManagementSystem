"""A Rekordbox XML with every defect the XML Cleaner knows, for its tests."""

from __future__ import annotations

import os
import string
from pathlib import Path

from app import audio_fingerprint as afp
from app.xml_cleaner import defects
from app.xml_generator import location_for_path
from tests.test_audio_fingerprint import make_fp, music_like


def offline_drive() -> str:
    """A Windows drive letter that is not connected (on Linux every one is)."""
    return next(f"{c}:" for c in reversed(string.ascii_uppercase) if not os.path.isdir(f"{c}:\\"))


def build(folder: Path) -> Path:
    """Write ``lib.xml`` + its audio files (dummies) below ``folder``."""
    music = folder / "music"
    music.mkdir(parents=True)

    def loc(name: str) -> str:
        path = music / name
        path.write_bytes(b"x" * (100 + len(list(music.iterdir()))))  # no two the same size
        return location_for_path(str(path))

    ok = [loc(f"ok{i}.mp3") for i in range(3)]
    twin, flac, mp3 = loc("twin.mp3"), loc("Deep Space.flac"), loc("Deep Space.mp3")
    untitled = loc("DJ X - Real Title.mp3")
    raw_path = loc("Über Nacht.mp3").replace("%C3%9C", "Ü").replace("%20", " ")
    gone = location_for_path(str(music / "gone.mp3"))
    rows = [
        # 0-1: the same file twice; the second one has more of everything but the title
        f'TrackID="1" Name="Twin" Artist="A" Genre="" PlayCount="9" Location="{twin}">'
        '\r\n      <POSITION_MARK Name="Drop" Type="0" Start="10.000" Num="0"/>\r\n    </TRACK>',
        f'TrackID="2" Name="Twin 2" Artist="A" Genre="Techno" Comments=" /* peak */"'
        f' Location="{twin}">'
        '\r\n      <TEMPO Inizio="0.025" Bpm="140.00" Metro="4/4" Battito="1"/>'
        '\r\n      <POSITION_MARK Name="" Type="0" Start="10.001" Num="0"/>'
        '\r\n      <POSITION_MARK Name="Break" Type="0" Start="60.000" Num="1"/>\r\n    </TRACK>',
        # 2-3: one TrackID for two tracks
        f'TrackID="5" Name="First" Artist="B" Location="{ok[0]}"/>',
        f'TrackID="5" Name="Second &amp; last" Artist="B" Location="{ok[1]}"/>',
        # 4: no usable TrackID
        f'TrackID="abc" Name="Letters" Artist="C" Location="{ok[2]}"/>',
        # 5: numbers no reader can parse
        f'TrackID="6" Name="Numbers" Artist="D" TotalTime="3:45" Year="2023-05-01" BitRate="320.0"'
        f' Rating="4" Location="{loc("numbers.mp3")}">'
        '\r\n      <TEMPO Inizio="0.1" Bpm="abc" Metro="4/4" Battito="1"/>'
        '\r\n      <TEMPO Inizio="0.2" Bpm="128.00" Metro="4/4" Battito="1"/>'
        '\r\n      <POSITION_MARK Name="" Type="0" Start="1,5" Num="-1"/>\r\n    </TRACK>',
        # 6-7: files that are gone
        f'TrackID="7" Name="Gone" Artist="E" Location="{gone}"/>',
        'TrackID="8" Name="No path" Artist="E"/>',
        # 8: a path Rekordbox cannot read, 9: blank title, 10: padded texts + illegal character
        f'TrackID="9" Name="Night" Artist="F" Location="{raw_path}"/>',
        f'TrackID="10" Name="   " Artist="DJ X" Location="{untitled}"/>',
        f'TrackID="11" Name=" Padded  title " Artist="G\xa0" Comments=" keep \x02me"'
        f' Location="{loc("padded.mp3")}"/>',
        # 11-12: the same recording as two files
        f'TrackID="12" Name="Deep Space" Artist="H" TotalTime="200" BitRate="320"'
        f' Location="{mp3}"/>',
        f'TrackID="13" Name="Deep Space" Artist="H" TotalTime="200" BitRate="0"'
        f' Location="{flac}"/>',
        # 13-14: nothing to check on disk
        'TrackID="14" Name="" Location="file://localhost/soundcloud:tracks:99"/>',
        f'TrackID="15" Name="On a stick" Location="file://localhost/{offline_drive()}/x.mp3"/>',
    ]
    tracks = "".join(f"    <TRACK {row}\r\n" for row in rows)

    def playlist(name: str, keys: list[str], count: int | None = None, kind: str = "0") -> str:
        entries = "".join(f'\r\n        <TRACK Key="{k}"/>' for k in keys)
        head = f'      <NODE Name="{name}" Type="1" KeyType="{kind}" Entries="{count or len(keys)}"'
        return f"{head}>{entries}\r\n      </NODE>\r\n" if keys else f"{head}/>\r\n"

    text = (
        '<?xml version="1.0" encoding="UTF-8"?>\r\n\r\n<DJ_PLAYLISTS Version="1.0.0">\r\n'
        '  <PRODUCT Name="rekordbox" Version="7.2.10" Company="AlphaTheta"/>\r\n'
        f'  <COLLECTION Entries="4000">\r\n{tracks}  </COLLECTION>\r\n'
        '  <PLAYLISTS>\r\n    <NODE Type="0" Name="ROOT" Count="9">\r\n'
        + playlist(" Set  one", ["1", "2", "5", "abc", "999", "7", "11", "11"])
        + playlist("Files", [twin, raw_path, gone, mp3], kind="1")
        + playlist("Only gone", ["7", "8"], 5)
        + playlist("Empty", [])
        + "    </NODE>\r\n  </PLAYLISTS>\r\n</DJ_PLAYLISTS>\r\n"
    )
    path = folder / "lib.xml"
    path.write_bytes(text.encode("utf-8"))
    return path


#: Findings per kind in ``build``'s file.
COUNTS = {
    defects.ILLEGAL_CHAR: 1,
    defects.DUPLICATE_ID: 1,
    defects.BAD_ID: 1,
    defects.TWIN_FILE: 1,
    defects.TWIN_AUDIO: 1,
    defects.MISSING_FILE: 2,
    defects.BAD_PATH: 1,
    defects.BAD_NUMBER: 6,
    defects.BLANK_TITLE: 2,
    defects.PADDED_TEXT: 3,
    defects.DEAD_ENTRY: 1,
    defects.REPEATED_ENTRY: 1,
    defects.EMPTY_PLAYLIST: 1,
    defects.WRONG_COUNT: 3,
    defects.NO_ARTIST: 1,
    defects.OFFLINE_FILE: 1,
}


def fake_fingerprint(path: str, tracker: object = None) -> afp.AudioFingerprint:
    """The two "Deep Space" files sound alike, everything else is unrelated."""
    return make_fp(music_like(40, sum(Path(path).stem.encode("utf-8"))), 200.0)
