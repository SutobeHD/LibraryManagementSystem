"""Lossy or lossless is decided by the codec in the file, and an encode never goes above
what the source (or the lossy file it was made from) holds.

The box stubs run everywhere; the ``real_*`` tests encode short noise files and need an
ffmpeg with the encoders. Bitrates are read from the MPEG frame headers of the output.
"""

from __future__ import annotations

import asyncio
import shutil
import struct
import subprocess
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app import ffmpeg_resolver, main
from app import library_format_swap as lfs
from app.quality_audit import origins, probe, store


def _box(name: bytes, body: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(body), name) + body


def _trak(handler: bytes, entry: bytes) -> bytes:
    hdlr = _box(b"hdlr", b"\0" * 8 + handler + b"\0" * 13)
    stsd = _box(b"stsd", b"\0" * 4 + struct.pack(">I", 1) + _box(entry, b"\0" * 28))
    return _box(b"trak", _box(b"mdia", hdlr + _box(b"minf", _box(b"stbl", stsd))))


def _mp4(path: Path, entry: bytes, *, cover_first: bool = False) -> Path:
    traks = (_trak(b"vide", b"jpeg") if cover_first else b"") + _trak(b"soun", entry)
    wide_mdat = struct.pack(">I4sQ", 1, b"mdat", 16 + 50) + b"\xff" * 50  # 64-bit size
    path.write_bytes(_box(b"ftyp", b"M4A \0\0\0\0") + wide_mdat + _box(b"moov", traks))
    return path


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality.db"))
    store.close()
    yield
    store.close()


@pytest.mark.parametrize("ext", [".m4a", ".mp4", ".MP4"])
def test_mp4_is_decided_by_its_codec(tmp_path, ext):
    assert probe.is_lossy_file(str(_mp4(tmp_path / f"aac{ext}", b"mp4a"))) is True
    assert probe.is_lossy_file(str(_mp4(tmp_path / f"alac{ext}", b"alac"))) is False
    cover = _mp4(tmp_path / f"cover{ext}", b"alac", cover_first=True)
    assert probe.mp4_audio_format(str(cover)) == "alac"


def test_unreadable_mp4_counts_as_lossy(tmp_path):
    whole = _mp4(tmp_path / "w.m4a", b"alac").read_bytes()
    for i, data in enumerate((b"", b"no boxes here", whole[:-40], b"\0" * 64)):
        f = tmp_path / f"{i}.m4a"
        f.write_bytes(data)
        assert probe.is_lossy_file(str(f)) is True
    assert probe.is_lossy_file(str(tmp_path / "gone.mp4")) is True


def _wav(path: Path, tag: int, *, extensible: bool = False, riff: bytes = b"RIFF") -> Path:
    fmt = struct.pack("<HHIIHH", 0xFFFE if extensible else tag, 2, 44100, 176400, 4, 16)
    if extensible:
        fmt += struct.pack("<HHIH", 22, 16, 3, tag) + b"\0" * 14
    chunks = [(b"JUNK", b"\0" * 27 + b"\0"), (b"fmt ", fmt), (b"data", b"\0" * 64)]
    body = b"".join(n + struct.pack("<I", len(b)) + b for n, b in chunks)
    path.write_bytes(riff + struct.pack("<I", 4 + len(body)) + b"WAVE" + body)
    return path


@pytest.mark.parametrize(
    ("tag", "lossy"), [(0x01, False), (0x03, False), (0x07, False), (0x55, True), (0x02, True)]
)
def test_wav_is_decided_by_its_format_tag(tmp_path, tag, lossy):
    assert probe.is_lossy_file(str(_wav(tmp_path / "a.wav", tag))) is lossy
    assert probe.is_lossy_file(str(_wav(tmp_path / "b.WAV", tag, extensible=True))) is lossy
    assert probe.is_lossy_file(str(_wav(tmp_path / "c.wav", tag, riff=b"RF64"))) is lossy


def test_mp3_named_wav_is_lossy_and_an_unreadable_wav_is_not(tmp_path):
    f = tmp_path / "a.wav"
    whole = _wav(tmp_path / "w.wav", 0x55).read_bytes()
    for data, lossy in (
        (b"ID3\x04\0\0\0\0\0\0", True),
        (b"\xff\xfb\x90\x00" * 9, True),
        (b"", False),
        (b"RIFF", False),
        (whole[:50], False),
        (b"\0" * 64, False),
    ):
        f.write_bytes(data)
        assert probe.is_lossy_file(str(f)) is lossy, data[:12]


def test_ogg_is_decided_by_its_first_packet(tmp_path):
    def ogg(packet: bytes) -> str:
        f = tmp_path / "a.ogg"
        f.write_bytes(b"OggS" + b"\0" * 22 + b"\x02\x33\x00" + packet)
        return str(f)

    assert probe.is_lossy_file(ogg(b"\x7fFLAC\x01\0")) is False
    assert probe.is_lossy_file(ogg(b"\x01vorbis")) is True
    assert probe.is_lossy_file(ogg(b"OpusHead")) is True
    assert probe.is_lossy_file(ogg(b"")) is True
    assert probe.is_lossy_file(str(tmp_path / "gone.ogg")) is True


def test_other_extensions_need_no_file():
    assert [probe.is_lossy_file(f"/m/a{e}") for e in (".FLAC", ".aif", ".wav")] == [False] * 3
    assert [probe.is_lossy_file(f"/m/a{e}") for e in (".mp3", ".opus", ".wma")] == [True] * 3
    assert probe.is_lossy_file("/m/a.txt") is None


@pytest.fixture
def mixed(tmp_path) -> list[Path]:
    """AAC and ALAC in both MP4 extensions, a FLAC, an MP3 and a text file."""
    files = [
        _mp4(tmp_path / f"{codec}{ext}", entry)
        for ext in (".m4a", ".mp4")
        for codec, entry in (("aac", b"mp4a"), ("alac", b"alac"))
    ]
    for name in ("x.flac", "y.mp3", "z.txt"):
        (tmp_path / name).write_bytes(b"audio")
        files.append(tmp_path / name)
    return files


def test_library_subsets_go_by_the_codec(mixed):
    rows = [SimpleNamespace(id=str(i), folder_path=f.as_posix()) for i, f in enumerate(mixed)]
    live = SimpleNamespace(db=SimpleNamespace(get_contents=lambda: rows))
    engine = lfs.FormatSwapEngine(live, "aiff")

    def names(subset: str) -> set[str]:
        return {
            Path(c.folder_path).name for c in engine._enumerate_by_subset({"subset_kind": subset})
        }

    assert names("all_lossy") == {"aac.m4a", "aac.mp4", "y.mp3"}
    assert names("all_lossless") == {"alac.m4a", "alac.mp4", "x.flac"}


def test_quality_stats_go_by_the_codec(mixed, monkeypatch):
    tracks = [{"id": str(i), "path": str(f)} for i, f in enumerate(mixed)]
    monkeypatch.setattr(
        main,
        "db",
        SimpleNamespace(
            loaded=True, get_all_tracks=lambda: tracks, active_db=SimpleNamespace(list_mytags=list)
        ),
    )

    async def _go() -> httpx.Response:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            return await ac.get("/api/library/quality-stats")

    r = asyncio.run(_go())
    assert r.json() == {"lossless": 3, "lossy": 3, "total": 6, "missing": 0}


# ── real ffmpeg ───────────────────────────────────────────────────────────────

_MPEG1_L3_KBPS = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)


def _frame_kbps(path: Path) -> Counter[int]:
    """How many MPEG-1 Layer III frames of ``path`` have which bitrate."""
    data = path.read_bytes()
    pos = 0
    if data[:3] == b"ID3":
        a, b, c, d = data[6:10]
        pos = 10 + (a << 21 | b << 14 | c << 7 | d)
    seen: Counter[int] = Counter()
    while pos + 4 <= len(data) and data[pos : pos + 3] != b"TAG":
        head = struct.unpack(">I", data[pos : pos + 4])[0]
        assert head >> 21 == 0x7FF and (head >> 17) & 0xF == 0b1101, f"no MP3 frame at {pos}"
        kbps = _MPEG1_L3_KBPS[(head >> 12) & 0xF]
        rate = (44100, 48000, 32000)[(head >> 10) & 3]
        seen[kbps] += 1
        pos += 144_000 * kbps // rate + ((head >> 9) & 1)
    return seen


def _encoder_or_skip(codec: str) -> str:
    resolved = ffmpeg_resolver.resolve_for_encoder(codec)
    if not resolved.available or not resolved.binary:
        pytest.skip(f"no ffmpeg with {codec}")
    if not shutil.which(ffmpeg_resolver.resolve_ffprobe()):
        pytest.skip("no ffprobe")
    return resolved.binary


def _noise(path: Path, *codec_args: str, rate: int = 44100) -> Path:
    """4 s of stereo noise: an encoder spends its whole bitrate on it."""
    ff = _encoder_or_skip("libmp3lame")  # a full build, it has lavfi and the others too
    lavfi = f"anoisesrc=color=pink:duration=4:sample_rate={rate}:seed=1"
    head = [ff, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", lavfi, "-ac", "2"]
    subprocess.run([*head, *codec_args, "-y", str(path)], check=True, timeout=60)
    return path


def _to(src: Path, target: str, max_kbps: int | None = None) -> Path:
    """One convert the way the engine does it: origin asked first, recorded after."""
    ff = _encoder_or_skip("libmp3lame" if target == "mp3" else "pcm_s16be")
    dst = src.with_name(f"{src.stem}-from-{src.suffix[1:]}.{target}")
    origin = origins.of_file(str(src))
    lfs._run_ffmpeg_convert(src, dst, 44100, target, ff, max_kbps)
    origins.record(str(dst), "1", origin)
    return dst


def _only_kbps(path: Path) -> int:
    frames = _frame_kbps(path)
    assert len(frames) == 1 and frames.total() > 100, frames
    return next(iter(frames))


@pytest.mark.parametrize("ext", ["m4a", "mp4"])
def test_real_aac_keeps_its_rate_and_alac_gets_320(tmp_path, ext):
    # 48 kHz: older ffmpeg builds stop at ~221 kbps for 44.1 kHz AAC, whatever is asked.
    aac = _noise(tmp_path / f"aac.{ext}", "-c:a", "aac", "-b:a", "256k", rate=48000)
    alac = _noise(tmp_path / f"alac.{ext}", "-c:a", "alac")
    assert (probe.is_lossy_file(str(aac)), probe.is_lossy_file(str(alac))) == (True, False)
    assert _only_kbps(_to(aac, "mp3")) == 256
    assert _only_kbps(_to(alac, "mp3")) == 320


@pytest.mark.parametrize("between", ["aiff", "wav", "flac"])
def test_real_mp3_128_stays_128_through_a_lossless_file(tmp_path, between):
    mp3 = _noise(tmp_path / "a.mp3", "-c:a", "libmp3lame", "-b:a", "128k")
    middle = _to(mp3, between)
    assert _only_kbps(_to(middle, "mp3")) == 128


def test_real_wav_and_ogg_go_by_the_codec_inside(tmp_path):
    mp3 = _noise(tmp_path / "mp3.wav", "-c:a", "libmp3lame", "-b:a", "128k")
    flac = _noise(tmp_path / "flac.ogg", "-c:a", "flac")
    pcm24 = _noise(tmp_path / "pcm.wav", "-c:a", "pcm_s24le")
    vorbis = _noise(tmp_path / "vorbis.ogg", "-c:a", "libvorbis")
    files = (mp3, flac, pcm24, vorbis)
    assert [probe.is_lossy_file(str(f)) for f in files] == [True, False, False, True]
    assert _only_kbps(_to(mp3, "mp3")) == 128


def test_real_mp3_above_its_recorded_origin_is_capped_by_the_origin(tmp_path):
    # Made before the cap: an MP3 224 (tier C) from an AAC 192 (tier B).
    mp3 = _noise(tmp_path / "a.mp3", "-c:a", "libmp3lame", "-b:a", "224k")
    origins.record(str(mp3), "1", origins.Origin("aac", 192, "a.m4a"))
    assert origins.of_file(str(mp3)).codec == "mp3"  # the rating goes by the worst step
    assert _only_kbps(_to(mp3, "mp3")) == 192


def test_real_requested_rate_is_capped_by_the_origin_too(tmp_path):
    aiff = _to(_noise(tmp_path / "a.mp3", "-c:a", "libmp3lame", "-b:a", "192k"), "aiff")
    assert _only_kbps(_to(aiff, "mp3", 256)) == 192
    (tmp_path / "b").mkdir()
    lower = aiff.rename(tmp_path / "b" / aiff.name)
    origins.record(str(lower), "1", origins.Origin("mp3", 192))
    assert _only_kbps(_to(lower, "mp3", 128)) == 128


def test_real_export_copy_of_a_converted_file_is_capped(tmp_path):
    aiff = _to(_noise(tmp_path / "a.mp3", "-c:a", "libmp3lame", "-b:a", "128k"), "aiff")
    out = tmp_path / "copy.mp3"
    lfs._run_export_convert(aiff, out, 44100, "mp3", False, _encoder_or_skip("libmp3lame"))
    assert _only_kbps(out) == 128


def test_real_file_without_a_known_origin_gets_320(tmp_path):
    assert _only_kbps(_to(_noise(tmp_path / "a.wav", "-c:a", "pcm_s16le"), "mp3")) == 320
    unknown = _noise(tmp_path / "b.wav", "-c:a", "pcm_s16le")
    origins.record(str(unknown), "1", origins.Origin("mp3", None))
    assert _only_kbps(_to(unknown, "mp3")) == 320
