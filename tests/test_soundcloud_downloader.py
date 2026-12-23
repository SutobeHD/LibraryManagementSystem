"""Download format (``sc_download_format``): the setting and the per-target encode.

T1-T5 of ``docs/research/implement/inprogress_download-format-setting.md``. The unit
tests fake ffmpeg; the round trips run a real encode and skip where no full ffmpeg
build and ffprobe are installed (CI).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app import audio_tags
from app import library_format_swap as converter
from app import soundcloud_downloader as dl
from app.ffmpeg_resolver import ResolvedFfmpeg, resolve_ffprobe, resolve_for_encoder
from app.quality_audit import origins, store
from app.services import SettingsManager

# ── Setting → target ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("aiff", "aiff"),
        ("alac", "alac"),
        ("flac", "flac"),
        ("wav", "wav"),
        ("mp3", "mp3"),
        ("original", "original"),
        ("auto", "original"),  # the old name of "original"
        (None, "original"),  # a settings POST without the key stores null
        ("ogg", "original"),
    ],
)
def test_the_setting_picks_the_target(monkeypatch, stored, expected) -> None:
    monkeypatch.setattr(
        SettingsManager, "load", classmethod(lambda cls: {"sc_download_format": stored})
    )
    assert dl._download_target() == expected


def test_a_settings_error_keeps_the_source_format(monkeypatch) -> None:
    def broken(cls):
        raise RuntimeError("boom")

    monkeypatch.setattr(SettingsManager, "load", classmethod(broken))
    assert dl._download_target() == "original"


def test_a_fresh_install_downloads_aiff(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(SettingsManager, "CONFIG", tmp_path / "settings.json")
    assert SettingsManager.load()["sc_download_format"] == "aiff"
    assert dl._download_target() == "aiff"


def test_an_existing_auto_setting_keeps_its_behaviour(monkeypatch, tmp_path) -> None:
    """No silent switch on upgrade: a stored "auto" still means the source format."""
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps({"sc_download_format": "auto"}), encoding="utf-8")
    monkeypatch.setattr(SettingsManager, "CONFIG", cfg)
    assert dl._download_target() == "original"


@pytest.mark.parametrize("value", ["aiff", "alac", "flac", "wav", "mp3", "original", "auto"])
def test_the_settings_post_accepts_every_target(value) -> None:
    pytest.importorskip("rbox", reason="app.main needs rbox")
    from app.main import SetReq

    assert SetReq(sc_download_format=value).sc_download_format == value


@pytest.mark.parametrize("value", ["ogg", "AIFF", "m4a", ""])
def test_the_settings_post_rejects_other_values(value) -> None:
    pytest.importorskip("rbox", reason="app.main needs rbox")
    from pydantic import ValidationError

    from app.main import SetReq

    with pytest.raises(ValidationError):
        SetReq(sc_download_format=value)


# ── Encode command per target (ffmpeg faked) ──────────────────────────────────


@pytest.fixture
def fake_ffmpeg(monkeypatch):
    """ffmpeg that writes a 2 KB output; probes, resolver and tag carry-over stubbed."""
    calls: list[list[str]] = []
    probe = {"depth": None, "bitrate": None}

    def run(cmd, **_kw):
        calls.append(cmd)
        Path(cmd[-1]).write_bytes(b"\0" * 2048)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(dl.subprocess, "run", run)
    monkeypatch.setattr(
        dl,
        "resolve_for_encoder",
        lambda enc: ResolvedFfmpeg(available=True, binary=f"ffmpeg[{enc}]", source="test"),
    )
    monkeypatch.setattr(converter, "_probe_bit_depth", lambda _p: probe["depth"])
    monkeypatch.setattr(converter, "_probe_bitrate_bps", lambda _p: probe["bitrate"])
    monkeypatch.setattr(dl, "_is_alac", lambda _p: False)
    monkeypatch.setattr(origins, "of_file", lambda _p: None)
    monkeypatch.setattr(audio_tags, "read_tags", lambda _p: {})
    monkeypatch.setattr(audio_tags, "read_artwork", lambda _p: None)
    return calls, probe


def _source(tmp_path: Path, name: str) -> Path:
    src = tmp_path / name
    src.write_bytes(b"\0" * 4096)
    return src


@pytest.mark.parametrize(
    ("source", "depth", "target", "codec_args", "ext"),
    [
        ("dl.m4a", None, "aiff", ["-c:a", "pcm_s16le"], ".aiff"),
        ("dl.wav", 24, "aiff", ["-c:a", "pcm_s24be"], ".aiff"),
        ("dl.m4a", None, "wav", ["-c:a", "pcm_s16le"], ".wav"),
        ("dl.flac", 24, "wav", ["-c:a", "pcm_s24le"], ".wav"),
        ("dl.m4a", None, "flac", ["-c:a", "flac", "-sample_fmt", "s16"], ".flac"),
        ("dl.wav", 24, "flac", ["-c:a", "flac", "-sample_fmt", "s32"], ".flac"),
        ("dl.mp3", None, "alac", ["-c:a", "alac", "-sample_fmt", "s16p"], ".m4a"),
        ("dl.wav", 24, "alac", ["-c:a", "alac", "-sample_fmt", "s32p"], ".m4a"),
        ("dl.wav", 16, "alac", ["-c:a", "alac", "-sample_fmt", "s16p"], ".m4a"),
    ],
)
def test_each_target_gets_its_codec_and_depth(
    fake_ffmpeg, tmp_path, source, depth, target, codec_args, ext
) -> None:
    calls, probe = fake_ffmpeg
    probe["depth"] = depth
    src = _source(tmp_path, source)

    out = dl._convert_to_target_format(src, target)

    cmd = calls[-1]
    assert cmd[0] == f"ffmpeg[{codec_args[1]}]"
    i = cmd.index("-vn")
    assert cmd[i + 1 : i + 1 + len(codec_args)] == codec_args
    assert cmd[cmd.index("-map_metadata") + 1] == "0"
    assert ("-write_id3v2" in cmd) == (target == "aiff")
    assert out == src.with_suffix(ext)
    assert out.is_file() and not src.exists()
    assert not list(tmp_path.glob("*.tmp*"))


@pytest.mark.parametrize(
    ("source", "bitrate", "kbps"),
    [
        ("dl.flac", None, "320k"),  # lossless: the MP3 ceiling
        ("dl.wav", None, "320k"),
        ("dl.m4a", 256_000, "256k"),  # lossy: its own rate, never inflated
        ("dl.m4a", 252_000, "256k"),  # a nominal 256k AAC probing a little under
        ("dl.m4a", 160_000, "160k"),
        ("dl.m4a", 128_000, "128k"),
    ],
)
def test_mp3_is_cbr_and_never_inflates_a_lossy_source(
    fake_ffmpeg, tmp_path, source, bitrate, kbps
) -> None:
    calls, probe = fake_ffmpeg
    probe["bitrate"] = bitrate

    out = dl._convert_to_target_format(_source(tmp_path, source), "mp3")

    cmd = calls[-1]
    assert cmd[0] == "ffmpeg[libmp3lame]"
    assert cmd[cmd.index("-b:a") + 1] == kbps
    assert out is not None and out.suffix == ".mp3"


def test_an_unprobeable_lossy_source_is_not_guessed_to_320k(fake_ffmpeg, tmp_path) -> None:
    calls, _probe = fake_ffmpeg
    src = _source(tmp_path, "dl.m4a")

    assert dl._convert_to_target_format(src, "mp3") is None
    assert calls == [] and src.exists()


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("dl.mp3", "mp3"),  # an MP3 never becomes a new MP3
        ("dl.aif", "aiff"),
        ("dl.aiff", "aiff"),
        ("dl.flac", "flac"),
        ("dl.wav", "wav"),
        ("dl.m4a", "original"),
        ("dl.mp3", "original"),
    ],
)
def test_nothing_is_encoded_twice(fake_ffmpeg, tmp_path, source, target) -> None:
    calls, _probe = fake_ffmpeg
    src = _source(tmp_path, source)

    assert dl._convert_to_target_format(src, target) == src
    assert calls == [] and src.exists()


def test_an_alac_file_stays_for_the_alac_target(fake_ffmpeg, monkeypatch, tmp_path) -> None:
    calls, _probe = fake_ffmpeg
    monkeypatch.setattr(dl, "_is_alac", lambda _p: True)
    src = _source(tmp_path, "dl.m4a")

    assert dl._convert_to_target_format(src, "alac") == src
    assert calls == []


def test_alac_from_aac_replaces_the_m4a_in_place(fake_ffmpeg, tmp_path) -> None:
    """Same extension: encoded into a work file first, then swapped in."""
    calls, _probe = fake_ffmpeg
    src = _source(tmp_path, "dl.m4a")

    out = dl._convert_to_target_format(src, "alac")

    assert calls[-1][-1].endswith("dl.tmp.m4a")
    assert out == src and out.stat().st_size == 2048


def test_a_failed_encode_keeps_the_source(monkeypatch, fake_ffmpeg, tmp_path) -> None:
    def failing(cmd, **_kw):
        Path(cmd[-1]).write_bytes(b"partial")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Invalid data")

    monkeypatch.setattr(dl.subprocess, "run", failing)
    src = _source(tmp_path, "dl.m4a")

    assert dl._convert_to_target_format(src, "aiff") is None
    assert src.exists() and not list(tmp_path.glob("*.tmp*"))


def test_no_ffmpeg_keeps_the_source(fake_ffmpeg, monkeypatch, tmp_path) -> None:
    calls, _probe = fake_ffmpeg
    monkeypatch.setattr(
        dl, "resolve_for_encoder", lambda enc: ResolvedFfmpeg(available=False, reason="none")
    )
    src = _source(tmp_path, "dl.m4a")

    assert dl._convert_to_target_format(src, "flac") is None
    assert calls == [] and src.exists()


def test_a_convert_never_overwrites_another_file(fake_ffmpeg, tmp_path) -> None:
    """The old AIFF step ran ``-y`` onto ``<title>.aiff``: another download of that name died."""
    other = tmp_path / "dl.aiff"
    other.write_bytes(b"another track")
    src = _source(tmp_path, "dl.m4a")

    out = dl._convert_to_target_format(src, "aiff")

    assert out == tmp_path / "dl (1).aiff"
    assert other.read_bytes() == b"another track"


def test_the_task_card_names_the_codec(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(dl, "_is_alac", lambda p: p.name == "lossless.m4a")
    assert dl._format_label(tmp_path / "x.aif") == "AIFF"
    assert dl._format_label(tmp_path / "x.mp3") == "MP3"
    assert dl._format_label(tmp_path / "stream.m4a") == "AAC"
    assert dl._format_label(tmp_path / "lossless.m4a") == "ALAC"


# ── Real round trips: codec, depth, bitrate, tags, cover (T1/T3) ───────────────

_ENCODERS = ("libmp3lame", "aac", "flac", "alac", "pcm_s16le", "pcm_s24le", "pcm_s24be")
_TAGS = {
    "Title": "Round Trip",
    "Artist": "Format Tester",
    "Genre": "Techno",
    "Comment": "https://soundcloud.com/x/round-trip",
    "BPM": "128",
    "Key": "8A",
}


def _ffprobe(path: Path) -> dict:
    out = subprocess.run(
        [
            resolve_ffprobe(),
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name,sample_fmt,sample_rate,bits_per_raw_sample,bits_per_sample,"
            "bit_rate:format=format_name,duration",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    data = json.loads(out.stdout)
    return {**data["streams"][0], **data["format"]}


@pytest.fixture(scope="module")
def sources(tmp_path_factory) -> dict[str, tuple[Path, bytes]]:
    """Three tagged sources with a cover: MP3 128k, AAC 160k (.m4a), 24-bit WAV."""
    binaries = {e: resolve_for_encoder(e) for e in _ENCODERS}
    if not all(r.available for r in binaries.values()) or not shutil.which(resolve_ffprobe()):
        pytest.skip("needs an ffmpeg with mp3/aac/flac/alac/pcm encoders and ffprobe")
    full = str(binaries["libmp3lame"].binary)
    root = tmp_path_factory.mktemp("format-sources")
    cover_path = root / "cover.jpg"
    base = [full, "-hide_banner", "-loglevel", "error", "-y"]
    subprocess.run(
        [*base, "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1", str(cover_path)],
        check=True,
        timeout=60,
    )
    cover = cover_path.read_bytes()
    sine = ["-f", "lavfi", "-i", "sine=frequency=440:duration=4:sample_rate=44100", "-ac", "2"]
    made: dict[str, tuple[Path, bytes]] = {}
    for name, codec in {
        "lossy.mp3": ["-c:a", "libmp3lame", "-b:a", "128k"],
        "lossy.m4a": ["-c:a", "aac", "-b:a", "160k"],
        "deep.wav": ["-c:a", "pcm_s24le"],
    }.items():
        path = root / name
        subprocess.run([*base, *sine, *codec, str(path)], check=True, timeout=60)
        assert audio_tags.write_tags(path, _TAGS, artwork=cover, backup=False)
        made[name] = (path, cover)
    return made


@pytest.mark.parametrize(
    ("source", "target", "codec", "depth", "bitrate"),
    [
        ("lossy.m4a", "aiff", "pcm_s16le", "16", None),
        ("lossy.mp3", "aiff", "pcm_s16le", "16", None),
        ("deep.wav", "aiff", "pcm_s24be", "24", None),
        ("lossy.m4a", "wav", "pcm_s16le", "16", None),
        ("lossy.m4a", "flac", "flac", "16", None),
        ("deep.wav", "flac", "flac", "24", None),
        ("lossy.m4a", "alac", "alac", "16", None),
        ("deep.wav", "alac", "alac", "24", None),
        ("lossy.m4a", "mp3", "mp3", None, 160_000),
        ("deep.wav", "mp3", "mp3", None, 320_000),
    ],
)
def test_real_encode_keeps_audio_tags_cover_and_origin(
    sources, tmp_path, monkeypatch, source, target, codec, depth, bitrate
) -> None:
    monkeypatch.setenv(store.ENV_DB_PATH, str(tmp_path / "quality.db"))
    store.close()
    original, cover = sources[source]
    src = tmp_path / original.name
    shutil.copy2(original, src)
    before = _ffprobe(src)
    # The fields the source carries; the app writes no key atom into an MP4 (AAC source,
    # ALAC target), so the key is only checked between ID3/Vorbis containers.
    expected = {k.lower(): v for k, v in _TAGS.items()}
    if src.suffix == ".m4a" or target == "alac":
        del expected["key"]
    fields = list(expected)
    source_tags = audio_tags.read_tags(src)
    assert {f: source_tags[f] for f in fields} == expected

    out = dl._convert_to_target_format(src, target)

    assert out is not None and out.is_file()
    if out.suffix != src.suffix:
        assert not src.exists()
    info = _ffprobe(out)
    assert info["codec_name"] == codec
    assert info["sample_rate"] == before["sample_rate"] == "44100"
    if depth is not None:
        raw = info.get("bits_per_raw_sample") or str(info.get("bits_per_sample"))
        assert raw == depth
    if bitrate is not None:
        assert int(info["bit_rate"]) == bitrate
    assert abs(float(info["duration"]) - float(before["duration"])) < 0.1
    # The source is gone: only the record says that the AIFF is no lossless file.
    known = store.get_origin(store.path_key(str(out)))
    store.close()
    want = {"lossy.mp3": ("mp3", 128), "lossy.m4a": ("aac", 160)}.get(source)
    if want is None:
        assert known is None
    else:
        assert known["codec"] == want[0] and abs(known["kbps"] - want[1]) <= 12
        assert known["digest"] == origins.audio_digest(str(out))
    tags = audio_tags.read_tags(out)
    assert {f: tags[f] for f in fields} == expected
    assert audio_tags.read_artwork(out) == cover
